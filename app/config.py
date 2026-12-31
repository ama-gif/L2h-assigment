import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str
    google_sheet_id: str
    google_service_account_json: str
    gemini_api_key: str
    gemini_model: str
    run_token: str
    public_run_enabled: bool

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_url=os.getenv("DATABASE_URL", "sqlite:///./company_intelligence.db"),
            google_sheet_id=os.getenv("GOOGLE_SHEET_ID", ""),
            google_service_account_json=os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", ""),
            gemini_api_key=os.getenv("GEMINI_API_KEY", ""),
            gemini_model=os.getenv("GEMINI_MODEL", ""),
            run_token=os.getenv("RUN_TOKEN", ""),
            public_run_enabled=os.getenv("PUBLIC_RUN_ENABLED", "true").lower() == "true",
        )
