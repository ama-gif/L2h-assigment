import logging
from datetime import UTC, datetime, timedelta

from playwright.sync_api import Browser
from sqlalchemy import select, update
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.models import Company, PipelineRun
from app.repository import normalize_domain, upsert_company
from app.sheets import CompanySheet
from app.signals.collectors import collect_signals, launch_browser
from app.urls import validate_public_url
from app.verdict import create_verdict

logger = logging.getLogger(__name__)
STUCK_AFTER = timedelta(minutes=45)


def recover_stuck_companies(session_factory: sessionmaker) -> int:
    cutoff = datetime.now(UTC) - STUCK_AFTER
    with session_factory.begin() as session:
        result = session.execute(
            update(Company)
            .where(Company.status == "processing", Company.updated_at < cutoff)
            .values(status="pending", error="Recovered after an interrupted run")
        )
    return result.rowcount or 0


def _write_sheet(sheet: CompanySheet, row_number: int, company: Company) -> None:
    try:
        sheet.write_result(row_number, company)
    except Exception:
        logger.exception("Could not write sheet row %s for %s", row_number, company.domain)


def run_pipeline(session_factory: sessionmaker, settings: Settings, force: bool = False) -> None:
    with session_factory() as session:
        run = PipelineRun(status="running")
        session.add(run)
        session.commit()
        run_id = run.id

    try:
        sheet = CompanySheet(settings)
    except Exception as exc:
        logger.exception("Could not read the Google Sheet")
        with session_factory.begin() as session:
            run = session.get(PipelineRun, run_id)
            run.status = "failed"
            run.error = str(exc)[:2000]
            run.completed_at = datetime.now(UTC)
        return

    playwright = None
    browser: Browser | None = None
    try:
        try:
            playwright, browser = launch_browser()
        except Exception:
            logger.exception("Could not start Chromium; browser signals will be unavailable")

        failed_companies = 0
        for sheet_company in sheet.companies():
            domain: str | None = None
            company: Company | None = None
            try:
                website = validate_public_url(sheet_company.website)
                domain = normalize_domain(website)
                with session_factory() as session:
                    existing = session.scalar(select(Company).where(Company.domain == domain))
                    if (
                        existing
                        and not force
                        and existing.status == "finished"
                        and existing.website == website
                    ):
                        _write_sheet(sheet, sheet_company.row_number, existing)
                        continue

                    company = upsert_company(session, sheet_company.company_name, website)
                    company.status = "processing"
                    company.error = None
                    company.last_run_at = datetime.now(UTC)
                    session.commit()
                    company_id = company.id

                with session_factory() as session:
                    company = session.get(Company, company_id)
                    signal_results = collect_signals(company, run_id, browser)
                    session.add_all(signal_results)
                    session.flush()
                    verdict = create_verdict(
                        signal_results,
                        settings.gemini_api_key,
                        settings.gemini_model,
                    )
                    company.status = "finished"
                    company.fit = verdict.fit
                    company.confidence = verdict.confidence
                    company.evidence = [item.model_dump() for item in verdict.evidence]
                    company.reasoning = verdict.reasoning
                    company.follow_up_question = verdict.follow_up_question
                    company.last_run_at = datetime.now(UTC)
                    company.error = None
                    session.commit()
                    _write_sheet(sheet, sheet_company.row_number, company)
            except Exception as exc:
                failed_companies += 1
                logger.exception("Company row %s failed", sheet_company.row_number)
                with session_factory() as session:
                    if company is None and domain:
                        company = session.scalar(select(Company).where(Company.domain == domain))
                    if company:
                        company = session.get(Company, company.id)
                        company.status = "failed"
                        company.error = str(exc)[:2000]
                        company.last_run_at = datetime.now(UTC)
                        session.commit()
                        _write_sheet(sheet, sheet_company.row_number, company)

        with session_factory.begin() as session:
            run = session.get(PipelineRun, run_id)
            run.status = "completed_with_errors" if failed_companies else "completed"
            run.completed_at = datetime.now(UTC)
    except Exception as exc:
        logger.exception("Pipeline run %s failed", run_id)
        with session_factory.begin() as session:
            run = session.get(PipelineRun, run_id)
            run.status = "failed"
            run.error = str(exc)[:2000]
            run.completed_at = datetime.now(UTC)
    finally:
        if browser:
            browser.close()
        if playwright:
            playwright.stop()
