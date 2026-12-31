import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import gspread

from app.config import Settings
from app.repository import normalize_domain

OUTPUT_HEADERS = (
    "status",
    "fit",
    "confidence",
    "evidence",
    "follow_up_question",
    "last_run_at",
    "error",
)


@dataclass(frozen=True)
class SheetCompany:
    row_number: int
    company_name: str
    website: str


def _column_name(index: int) -> str:
    result = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        result = chr(65 + remainder) + result
    return result


class CompanySheet:
    def __init__(self, settings: Settings) -> None:
        if not settings.google_sheet_id or not settings.google_service_account_json:
            raise RuntimeError("GOOGLE_SHEET_ID and GOOGLE_SERVICE_ACCOUNT_JSON are required")
        credentials: dict[str, Any] = json.loads(settings.google_service_account_json)
        client = gspread.service_account_from_dict(credentials)
        self.worksheet = client.open_by_key(settings.google_sheet_id).sheet1
        values = self.worksheet.get_all_values()
        self.rows = values
        if not values:
            raise ValueError("The Google Sheet must contain a header row")
        self.headers = {header.strip().lower(): index for index, header in enumerate(values[0])}
        for required in ("company_name", "website"):
            if required not in self.headers:
                raise ValueError(f"Google Sheet is missing required header: {required}")
        for header in OUTPUT_HEADERS:
            if header not in self.headers:
                self.headers[header] = len(self.headers)
                self.worksheet.update(
                    range_name=f"{_column_name(self.headers[header] + 1)}1",
                    values=[[header]],
                    value_input_option="RAW",
                )

    def companies(self) -> list[SheetCompany]:
        result: list[SheetCompany] = []
        seen: set[str] = set()
        for index, row in enumerate(self.rows[1:], start=2):
            name = row[self.headers["company_name"]].strip() if len(row) > self.headers["company_name"] else ""
            website = row[self.headers["website"]].strip() if len(row) > self.headers["website"] else ""
            if not name or not website:
                continue
            try:
                key = normalize_domain(website)
            except ValueError:
                key = f"invalid-row-{index}"
            if key in seen:
                continue
            seen.add(key)
            result.append(SheetCompany(index, name, website))
        return result

    def write_result(self, row_number: int, company: object) -> None:
        fields = {
            "status": getattr(company, "status"),
            "fit": getattr(company, "fit") or "",
            "confidence": getattr(company, "confidence") if getattr(company, "confidence") is not None else "",
            "evidence": json.dumps(getattr(company, "evidence") or [], ensure_ascii=True),
            "follow_up_question": getattr(company, "follow_up_question") or "",
            "last_run_at": (
                getattr(company, "last_run_at").isoformat()
                if getattr(company, "last_run_at")
                else ""
            ),
            "error": getattr(company, "error") or "",
        }
        updates = [
            {
                "range": f"{_column_name(self.headers[key] + 1)}{row_number}",
                "values": [[value]],
            }
            for key, value in fields.items()
        ]
        self.worksheet.batch_update(updates, value_input_option="RAW")
