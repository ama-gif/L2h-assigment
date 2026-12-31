from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.database import Base
from app.models import Company, Verdict
from app.repository import upsert_company


def test_upsert_uses_normalized_domain_and_updates_existing_company() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        first = upsert_company(session, "Example", "https://www.Example.com/")
        first_id = first.id
        session.commit()

        second = upsert_company(session, "Example Inc.", "http://example.com/about")
        session.commit()

        assert second.id == first_id
        assert second.domain == "example.com"
        assert second.company_name == "Example Inc."
        assert second.website == "http://example.com/about"
        assert session.scalar(select(func.count()).select_from(Company)) == 1


def test_verdict_rejects_invalid_fit_and_confidence() -> None:
    valid = {
        "fit": "yes",
        "confidence": 0.75,
        "evidence": [{"claim": "Hiring operations staff", "signal_id": "careers", "short_quote": "Ops"}],
        "reasoning": "Hiring suggests manual work.",
        "follow_up_question": "Which process takes the most time?",
    }

    assert Verdict.model_validate(valid).fit == "yes"

    for invalid in ({"fit": "maybe", "confidence": 0.5}, {"fit": "yes", "confidence": 1.1}):
        try:
            Verdict.model_validate({**valid, **invalid})
        except ValueError:
            continue
        raise AssertionError("Invalid verdict data must be rejected")
