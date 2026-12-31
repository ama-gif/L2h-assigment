import ipaddress
import logging
import re
import socket
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import feedparser
import httpx
from playwright.sync_api import Browser, Error as PlaywrightError, sync_playwright

from app.models import SignalResult
from app.repository import Company
from app.urls import validate_public_url

logger = logging.getLogger(__name__)
BOT_NAME = "CompanyIntelligenceBot"
TIMEOUT = 12
MAX_RETRIES = 3


def _http_get(url: str, headers: dict[str, str] | None = None) -> httpx.Response:
    current = validate_public_url(url)
    with httpx.Client(timeout=TIMEOUT, follow_redirects=False, trust_env=False) as client:
        for attempt in range(MAX_RETRIES):
            response = client.get(current, headers=headers)
            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("location")
                if not location:
                    raise ValueError("Redirect has no destination")
                current = validate_public_url(urljoin(current, location))
                continue
            if response.status_code == 429 or response.status_code >= 500:
                if attempt < MAX_RETRIES - 1:
                    delay = min(2**attempt, 8)
                    time.sleep(delay)
                    continue
            response.raise_for_status()
            return response
    raise httpx.HTTPStatusError("Request retry limit reached", request=response.request, response=response)


def _robots_allows(url: str) -> bool:
    parsed = urlsplit(validate_public_url(url))
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    try:
        response = _http_get(robots_url, {"User-Agent": BOT_NAME})
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            return True
        logger.info("Robots rules unavailable for %s: %s", parsed.netloc, exc)
        return False
    except (httpx.HTTPError, ValueError) as exc:
        logger.info("Could not check robots.txt for %s: %s", parsed.netloc, exc)
        return False

    parser = RobotFileParser()
    parser.parse(response.text.splitlines())
    return parser.can_fetch(BOT_NAME, url)


def _empty_signal(company_id: int, run_id: int, signal_id: str, error: str) -> SignalResult:
    return SignalResult(
        company_id=company_id,
        run_id=run_id,
        signal_id=signal_id,
        fetched_at=datetime.now(UTC),
        ok=False,
        error=error[:1000],
    )


def _text_signal(
    company_id: int, run_id: int, signal_id: str, source_url: str, text: str
) -> SignalResult:
    clean = re.sub(r"\s+", " ", text).strip()[:12000]
    return SignalResult(
        company_id=company_id,
        run_id=run_id,
        signal_id=signal_id,
        source_url=source_url,
        fetched_at=datetime.now(UTC),
        text=clean or None,
        ok=bool(clean),
        error=None if clean else "No readable public text found",
    )


def _page_text(browser: Browser, url: str) -> tuple[str, list[tuple[str, str]]]:
    destination = validate_public_url(url)
    if not _robots_allows(destination):
        raise PermissionError("robots.txt disallows this page or its rules could not be checked")

    page = browser.new_page()

    def guard_request(route: object) -> None:
        request_url = route.request.url  # type: ignore[attr-defined]
        try:
            validate_public_url(request_url)
            if _robots_allows(request_url):
                route.continue_()  # type: ignore[attr-defined]
            else:
                route.abort()  # type: ignore[attr-defined]
        except (ValueError, OSError):
            route.abort()  # type: ignore[attr-defined]

    page.route("**/*", guard_request)
    try:
        response = page.goto(destination, wait_until="domcontentloaded", timeout=20000)
        if response is None or response.status >= 400:
            raise RuntimeError(f"Page request failed ({response.status if response else 'no response'})")
        page.locator("body").wait_for(timeout=5000)
        text = page.locator("body").inner_text(timeout=5000)
        links = [
            (anchor.get_attribute("href") or "", anchor.inner_text(timeout=1000))
            for anchor in page.locator("a").all()[:80]
        ]
        return text[:12000], links
    finally:
        page.close()


def _choose_link(base_url: str, links: list[tuple[str, str]], keywords: tuple[str, ...]) -> str | None:
    for href, label in links:
        candidate = (href + " " + label).lower()
        if any(keyword in candidate for keyword in keywords):
            try:
                return validate_public_url(urljoin(base_url, href))
            except ValueError:
                continue
    return None


def _browser_signals(company: Company, run_id: int, browser: Browser) -> list[SignalResult]:
    homepage = company.website
    page_text, links = _page_text(browser, homepage)
    about_url = _choose_link(homepage, links, ("about", "product", "solution", "service"))
    if about_url:
        about_text, _ = _page_text(browser, about_url)
        page_text = f"{page_text}\n{about_text}"
    else:
        page_text += "\nNo about or product page link found."

    website = _text_signal(company.id, run_id, "website", homepage, page_text)
    try:
        careers_url = _choose_link(homepage, links, ("career", "jobs", "open positions"))
        if careers_url is None:
            origin = urlsplit(homepage)
            careers_url = f"{origin.scheme}://{origin.netloc}/careers"
            try:
                validate_public_url(careers_url)
            except ValueError:
                careers_url = homepage
        if careers_url == homepage:
            raise RuntimeError("No public careers page candidate was found")
        career_text, _ = _page_text(browser, careers_url)
        careers = _text_signal(company.id, run_id, "careers", careers_url, career_text)
    except Exception as exc:
        careers = _empty_signal(company.id, run_id, "careers", str(exc))
    return [website, careers]


def _news_signal(company: Company, run_id: int) -> SignalResult:
    url = "https://news.google.com/rss/search?q=" + httpx.QueryParams(
        {"q": f'"{company.company_name}" OR "{company.domain}" when:14d'}
    ).get("q", "")
    try:
        if not _robots_allows(url):
            raise PermissionError("robots.txt disallows the RSS feed")
        response = _http_get(url, {"User-Agent": BOT_NAME})
        feed = feedparser.parse(response.content)
        cutoff = datetime.now(UTC) - timedelta(days=14)
        items: list[str] = []
        for entry in feed.entries[:20]:
            published = entry.get("published_parsed")
            if published:
                published_at = datetime(*published[:6], tzinfo=UTC)
                if published_at < cutoff:
                    continue
            title = entry.get("title", "")
            summary = re.sub(r"<[^>]+>", " ", entry.get("summary", ""))
            if title or summary:
                items.append(f"{title}. {summary}".strip())
        return _text_signal(
            company.id,
            run_id,
            "news",
            url,
            "\n".join(items) if items else "No recent matching news items.",
        )
    except Exception as exc:
        return _empty_signal(company.id, run_id, "news", str(exc))


def _github_signal(company: Company, run_id: int, browser: Browser) -> SignalResult:
    try:
        _, links = _page_text(browser, company.website)
        github_url = _choose_link(company.website, links, ("github.com/",))
        if not github_url:
            raise RuntimeError("No public GitHub organisation link found")
        parts = [part for part in urlsplit(github_url).path.split("/") if part]
        if not parts or parts[0].lower() in {"features", "topics", "settings"}:
            raise RuntimeError("GitHub link does not identify an organisation")
        login = parts[0]
        profile_url = f"https://api.github.com/orgs/{login}"
        if not _robots_allows(profile_url):
            raise PermissionError("robots.txt disallows the GitHub API")
        profile_response = _http_get(
            profile_url,
            {"Accept": "application/vnd.github+json", "User-Agent": BOT_NAME},
        )
        profile = profile_response.json()
        blog = profile.get("blog", "")
        if not blog:
            raise RuntimeError("GitHub organisation has no website to confirm the match")
        blog_host = urlsplit(blog if "://" in blog else f"https://{blog}").hostname
        if not blog_host or blog_host.lower().removeprefix("www.") != company.domain:
            raise RuntimeError("GitHub organisation website does not match the company domain")
        events_url = f"https://api.github.com/orgs/{login}/events/public?per_page=20"
        events_response = _http_get(
            events_url,
            {"Accept": "application/vnd.github+json", "User-Agent": BOT_NAME},
        )
        events = events_response.json()
        summary = [
            f"{event.get('type', 'Public activity')} in "
            f"{event.get('repo', {}).get('name', 'unknown repository')}"
            for event in events[:20]
        ]
        return _text_signal(
            company.id,
            run_id,
            "github",
            events_url,
            "\n".join(summary) if summary else "No recent public organisation activity.",
        )
    except Exception as exc:
        return _empty_signal(company.id, run_id, "github", str(exc))


def collect_signals(company: Company, run_id: int, browser: Browser | None) -> list[SignalResult]:
    if browser is None:
        browser_signals = [
            _empty_signal(company.id, run_id, "website", "Browser is unavailable"),
            _empty_signal(company.id, run_id, "careers", "Browser is unavailable"),
        ]
        github = _empty_signal(company.id, run_id, "github", "Browser is unavailable")
    else:
        try:
            browser_signals = _browser_signals(company, run_id, browser)
        except (PlaywrightError, Exception) as exc:
            browser_signals = [
                _empty_signal(company.id, run_id, "website", str(exc)),
                _empty_signal(company.id, run_id, "careers", str(exc)),
            ]
        github = _github_signal(company, run_id, browser)
    news = _news_signal(company, run_id)
    return [*browser_signals, news, github]


def launch_browser() -> tuple[object, Browser]:
    playwright = sync_playwright().start()
    browser = playwright.chromium.launch(
        headless=True,
        args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
    )
    return playwright, browser
