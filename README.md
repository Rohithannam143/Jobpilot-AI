# AutoApply AI

AutoApply AI is a personal job and internship discovery command center built on the existing JobPilot AI FastAPI + SQLite application. It combines candidate profile matching, an application tracker, scheduled opportunity discovery, and assignment/deadline tracking.

## Open the dashboards

- Main tracker: `/`
- Autonomous discovery dashboard: `/agent`
- API documentation: `/docs`
- Health check: `/health`

## Features

- Candidate profile and resume parsing (PDF, DOCX and TXT).
- Application tracker with statuses: Saved, In Progress, Applied, Interview, Selected and Rejected.
- Opportunity matching using candidate skills, target roles, location and exclusion preferences.
- Public-feed discovery adapters for Arbeitnow and Remotive.
- Manual discovery scan from the dashboard and automatic scans every six hours.
- Deduplication of discovered opportunities and scan history.
- Save matching opportunities directly into the existing application tracker as Saved.
- Assignment tracker with mandatory/optional flag, instructions, assignment URL, submission URL, deadline and status.
- Render deployment blueprint with persistent SQLite disk.

## Discovery sources and limitations

The currently implemented live scanner calls the public Arbeitnow and Remotive job APIs. Coverage is therefore limited to listings returned by those sources; this is not yet a universal scanner for LinkedIn, Internshala, Naukri, Indeed, Foundit, Glassdoor or Freshersworld. Add official APIs, licensed feeds or permitted integrations for additional providers. Do not scrape behind login walls or violate provider terms.

The selected automatic mode means scheduled discovery and automatic matching. A discovered opportunity is saved to the existing tracker as **Saved**, not falsely marked as submitted. Actual external application submission is not enabled because these providers do not expose an approved application-submission API in this project. Provider-specific submission adapters must be added only when the provider officially supports them and the candidate has authorized the integration. CAPTCHA, OTP, consent declarations and identity checks are never bypassed; the agent must not fabricate answers or claim an application was submitted without provider confirmation.

## Local setup

```bash
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Open http://127.0.0.1:8000 and http://127.0.0.1:8000/agent.

## Render deployment

This repository includes `render.yaml`. In Render, create a new Blueprint deployment from this repository and confirm the service and persistent disk configuration. The blueprint mounts persistent storage at `/data` and sets `JOBPILOT_DATA_DIR=/data`.

Run a single web instance while using the in-process six-hour scheduler. Multiple workers or replicas can run duplicate scans; for horizontal scaling, move scheduled scans to a dedicated worker/cron service with a distributed lock.

## API

Existing endpoints remain available, including `/api/profile`, `/api/resume`, `/api/listings`, `/api/import`, `/api/applications`, `/api/stats` and `/api/memory`.

New AutoApply endpoints:

- `POST /api/agent/scan` — run a discovery scan now.
- `GET /api/agent/opportunities` — list and filter discovered opportunities.
- `POST /api/agent/opportunities/{id}/save` — save to the application tracker.
- `GET /api/agent/assignments` — list assignment tasks.
- `POST /api/agent/assignments` — create an assignment.
- `PATCH /api/agent/assignments/{id}` — update task status or details.
- `GET /api/agent/runs` — recent scan history.
- `GET /api/agent/status` — agent health and counters.

## Security and production checklist

- Configure authentication and per-user data isolation before public multi-user use; the current project is a single-user personal dashboard.
- Use HTTPS, restrict CORS, secure secrets, and back up the persistent database.
- Do not store portal passwords, session cookies, OTPs or API secrets in source control.
- Review provider terms, API quotas and privacy requirements before enabling new integrations.
- Review application answers and eligibility declarations. Never auto-submit guessed or inaccurate personal information.
