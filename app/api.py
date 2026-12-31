import logging
import threading
import time
from datetime import datetime

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, text

from app.config import Settings
from app.coordinator import RunCoordinator
from app.database import create_schema, make_engine, make_session_factory
from app.models import Company, PipelineRun
from app.pipeline import recover_stuck_companies, run_pipeline

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

settings = Settings.from_env()
engine = make_engine(settings.database_url)
session_factory = make_session_factory(engine)
coordinator = RunCoordinator(engine)
rate_limit_lock = threading.Lock()
public_run_times: dict[str, list[float]] = {}

app = FastAPI(title="Company Intelligence Agent")


class RunRequest(BaseModel):
    force: bool = False


class CompanyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    domain: str
    company_name: str
    website: str
    status: str
    fit: str | None
    confidence: float | None
    evidence: list[dict[str, str]] | None
    reasoning: str | None
    follow_up_question: str | None
    last_run_at: datetime | None
    error: str | None


class RunResponse(BaseModel):
    id: int
    started_at: datetime
    completed_at: datetime | None
    status: str
    error: str | None


@app.on_event("startup")
def on_startup() -> None:
    create_schema(engine)
    recovered = recover_stuck_companies(session_factory)
    if recovered:
        logger.warning("Recovered %s company rows left processing", recovered)


def _public_rate_limit(ip_address: str) -> bool:
    now = time.monotonic()
    with rate_limit_lock:
        recent = [stamp for stamp in public_run_times.get(ip_address, []) if now - stamp < 300]
        if len(recent) >= 2:
            public_run_times[ip_address] = recent
            return False
        recent.append(now)
        public_run_times[ip_address] = recent
        return True


def _run_in_background(force: bool) -> None:
    lock = coordinator.acquire()
    if lock is False:
        raise HTTPException(status_code=409, detail="A pipeline run is already in progress")

    def worker() -> None:
        try:
            run_pipeline(session_factory, settings, force)
        except Exception:
            logger.exception("Background pipeline failed")
        finally:
            coordinator.release(lock)

    try:
        threading.Thread(target=worker, name="company-pipeline", daemon=True).start()
    except Exception:
        coordinator.release(lock)
        raise


@app.post("/run", status_code=202)
def start_run(
    body: RunRequest,
    request: Request,
    authorization: str | None = Header(default=None),
    x_run_token: str | None = Header(default=None),
) -> dict[str, str]:
    token = x_run_token or (authorization.removeprefix("Bearer ") if authorization else "")
    if settings.run_token and token == settings.run_token:
        pass
    elif settings.public_run_enabled:
        ip_address = request.client.host if request.client else "unknown"
        if not _public_rate_limit(ip_address):
            raise HTTPException(status_code=429, detail="Public run limit reached; try again later")
    else:
        raise HTTPException(status_code=401, detail="A valid run token is required")

    _run_in_background(body.force)
    return {"status": "accepted"}


@app.get("/companies", response_model=list[CompanyResponse])
def get_companies(limit: int = 100, offset: int = 0) -> list[Company]:
    if limit < 1 or limit > 500 or offset < 0:
        raise HTTPException(status_code=422, detail="Invalid pagination values")
    with session_factory() as session:
        return list(
            session.scalars(
                select(Company).order_by(Company.company_name).offset(offset).limit(limit)
            )
        )


@app.get("/companies/{domain}", response_model=CompanyResponse)
def get_company(domain: str) -> Company:
    normalized = domain.strip().lower().removeprefix("www.")
    with session_factory() as session:
        company = session.scalar(select(Company).where(Company.domain == normalized))
        if company is None:
            raise HTTPException(status_code=404, detail="Company not found")
        return company


@app.get("/runs", response_model=list[RunResponse])
def get_runs(limit: int = 50) -> list[PipelineRun]:
    if limit < 1 or limit > 200:
        raise HTTPException(status_code=422, detail="Invalid limit")
    with session_factory() as session:
        return list(
            session.scalars(select(PipelineRun).order_by(PipelineRun.started_at.desc()).limit(limit))
        )


@app.get("/health")
def health() -> dict[str, str]:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return {"status": "ok", "database": "ok"}
    except Exception as exc:
        logger.exception("Database health check failed")
        raise HTTPException(status_code=503, detail="Database unavailable") from exc


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return f"""<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Company Intelligence</title>
<style>
body{{font:16px system-ui;max-width:1100px;margin:2rem auto;padding:0 1rem;color:#17202a}}
button{{padding:.65rem 1rem}} table{{width:100%;border-collapse:collapse;margin-top:1rem}}
th,td{{padding:.6rem;text-align:left;border-bottom:1px solid #ddd;vertical-align:top}}
td{{max-width:28rem;overflow-wrap:anywhere}} #message{{min-height:1.5rem}}
</style>
<h1>Company Intelligence</h1>
<p>Grounded company assessments from public sources.</p>
<button id="run">Run now</button><span id="message" role="status"></span>
<table><thead><tr><th>Company</th><th>Status</th><th>Fit</th><th>Confidence</th>
<th>Evidence</th><th>Last run</th><th>Error</th></tr></thead><tbody id="rows"></tbody></table>
<script>
const message=document.querySelector('#message');
document.querySelector('#run').addEventListener('click',async()=>{{
  message.textContent='Starting…';
  const response=await fetch('/run',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:'{{}}'}});
  const result=await response.json(); message.textContent=response.ok?'Run accepted':(result.detail||'Run failed');
}});
async function refresh(){{
  const response=await fetch('/companies'); if(!response.ok){{message.textContent='Could not load results';return;}}
  const companies=await response.json(), body=document.querySelector('#rows'); body.replaceChildren();
  for(const company of companies){{
    const row=document.createElement('tr');
    const cells=[company.company_name+' ('+company.domain+')',company.status,company.fit||'',
      company.confidence??'',(company.evidence||[]).map(item=>item.short_quote).join(' · '),
      company.last_run_at||'',company.error||''];
    for(const value of cells){{const cell=document.createElement('td');cell.textContent=value;row.append(cell);}}
    body.append(row);
  }}
}}
refresh(); setInterval(refresh,30000);
</script></html>"""


