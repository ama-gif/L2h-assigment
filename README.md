# Company Intelligence Agent

FastAPI application for collecting public company signals and producing grounded Gemini verdicts.

## Render deployment

1. Push this repository to GitHub.
2. In Render, choose **New > Blueprint** and connect the repository.
3. Render will create the web service and PostgreSQL database from `render.yaml`.
4. Enter the required secret values when prompted:
   - `GOOGLE_SHEET_ID`
   - `GOOGLE_SERVICE_ACCOUNT_JSON` (the complete service-account JSON)
   - `GEMINI_API_KEY`
   - `GEMINI_MODEL`
5. Deploy the blueprint.

The service runs migrations/schema creation at startup and exposes `/health` for health checks.
Pipeline runs are disabled for public callers by default; use the generated `RUN_TOKEN` with
`Authorization: Bearer <token>` or `X-Run-Token: <token>`.
