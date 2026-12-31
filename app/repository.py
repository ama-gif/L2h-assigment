from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Company


def normalize_domain(website: str) -> str:
    parsed = urlsplit(website.strip())
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError("website must be an absolute HTTP or HTTPS URL")

    domain = parsed.hostname.rstrip(".").lower()
    return domain.removeprefix("www.")


def upsert_company(session: Session, company_name: str, website: str) -> Company:
    domain = normalize_domain(website)
    company = session.scalar(select(Company).where(Company.domain == domain))
    if company is None:
        company = Company(domain=domain, company_name=company_name.strip(), website=website.strip())
        session.add(company)
    else:
        company.company_name = company_name.strip()
        company.website = website.strip()

    session.flush()
    return company
