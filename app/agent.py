from __future__ import annotations

import json
import os
import re
import sqlite3
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from apscheduler.schedulers.background import BackgroundScheduler

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("JOBPILOT_DATA_DIR", BASE_DIR / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "jobpilot.sqlite3"
router = APIRouter(prefix="/api/agent", tags=["Autonomous agent"])
_scheduler: BackgroundScheduler | None = None

DEFAULT_TERMS = [
    "python developer", "full stack developer", "react developer", "frontend developer",
    "backend developer", "software developer", "machine learning intern", "ai intern",
    "data science intern", "devops intern", "cloud engineer", "flutter developer",
    "ui ux designer", "cybersecurity intern"
]
EXCLUDED = ["marketing", "sales", "business development", "telecalling", "cold calling"]
SOURCES = [
    {"id": "arbeitnow", "name": "Arbeitnow", "kind": "public_api",
     "url": "https://www.arbeitnow.com/api/job-board-api"},
    {"id": "remotive", "name": "Remotive", "kind": "public_api",
     "url": "https://remotive.com/api/remote-jobs"}
]

def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn

def init_agent_db():
    with closing(db()) as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS agent_opportunities(
          id INTEGER PRIMARY KEY AUTOINCREMENT, external_id TEXT UNIQUE, title TEXT NOT NULL,
          company TEXT DEFAULT '', source TEXT DEFAULT '', location TEXT DEFAULT '',
          job_type TEXT DEFAULT 'job', stipend REAL, salary TEXT DEFAULT '', url TEXT DEFAULT '',
          description TEXT DEFAULT '', posted_at TEXT DEFAULT '', match_score INTEGER DEFAULT 0,
          match_reasons TEXT DEFAULT '[]', state TEXT DEFAULT 'new', discovered_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS agent_assignments(
          id INTEGER PRIMARY KEY AUTOINCREMENT, opportunity_id INTEGER,
          company TEXT NOT NULL, role TEXT NOT NULL, title TEXT DEFAULT 'Application assignment',
          instructions TEXT DEFAULT '', assignment_url TEXT DEFAULT '', submission_url TEXT DEFAULT '',
          deadline TEXT DEFAULT '', mandatory INTEGER DEFAULT 1, status TEXT DEFAULT 'pending',
          notes TEXT DEFAULT '', created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(opportunity_id) REFERENCES agent_opportunities(id) ON DELETE SET NULL
        );
        CREATE TABLE IF NOT EXISTS agent_runs(
          id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT, found INTEGER DEFAULT 0,
          added INTEGER DEFAULT 0, errors TEXT DEFAULT '', created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        """)
        c.commit()

def profile():
    with closing(db()) as c:
        row = c.execute("SELECT * FROM candidate_profile WHERE id=1").fetchone()
    if not row:
        return {"skills": [], "target_roles": DEFAULT_TERMS, "preferred_location": "Hyderabad",
                "paid_internships_only": True, "exclude_terms": EXCLUDED}
    return {"skills": json.loads(row["skills_json"]), "target_roles": json.loads(row["target_roles_json"]),
            "preferred_location": row["preferred_location"], "paid_internships_only": bool(row["paid_internships_only"]),
            "exclude_terms": json.loads(row["exclude_terms_json"])}

def score(item: dict[str, Any]) -> tuple[int, list[str]]:
    p = profile()
    text = " ".join(str(item.get(k) or "") for k in ("title", "description", "company")).lower()
    loc = str(item.get("location") or "").lower()
    if any(x.lower() in text for x in p.get("exclude_terms", EXCLUDED)):
        return 0, ["Excluded role"]
    skills = [s for s in p.get("skills", []) if s.lower() in text]
    roles = [r for r in p.get("target_roles", DEFAULT_TERMS) if r.lower() in text]
    reasons = []
    value = min(65, len(skills) * 13) + min(25, len(roles) * 12)
    if skills: reasons.append("Skills: " + ", ".join(skills[:5]))
    if roles: reasons.append("Role: " + ", ".join(roles[:3]))
    preferred = p.get("preferred_location", "Hyderabad").lower()
    if preferred and (preferred in loc or "remote" in loc):
        value += 10
        reasons.append("Location preference")
    if item.get("job_type") == "internship" and p.get("paid_internships_only") and not (item.get("stipend") or 0):
        return 0, ["Unpaid or undisclosed internship stipend"]
    return min(value, 100), reasons

def normalize(raw: dict[str, Any], source: str) -> dict[str, Any] | None:
    title = str(raw.get("title") or raw.get("position") or "").strip()
    company = str(raw.get("company") or raw.get("company_name") or raw.get("organization") or "").strip()
    url = str(raw.get("url") or raw.get("job_url") or raw.get("candidate_required_location") or "").strip()
    if not title or not url.startswith(("https://", "http://")):
        return None
    desc = re.sub(r"<[^>]+>", " ", str(raw.get("description") or raw.get("jobDescription") or ""))
    location = str(raw.get("location") or raw.get("candidate_required_location") or raw.get("locations") or "Remote").strip()
    kind_text = (title + " " + desc).lower()
    kind = "internship" if "intern" in kind_text or "internship" in kind_text else "job"
    stipend = raw.get("stipend")
    try: stipend = float(stipend) if stipend not in (None, "") else None
    except (TypeError, ValueError): stipend = None
    identity = str(raw.get("id") or raw.get("slug") or (source + "|" + title + "|" + company + "|" + url))
    return {"external_id": source + ":" + identity, "title": title, "company": company,
            "source": source, "location": location, "job_type": kind, "stipend": stipend,
            "salary": str(raw.get("salary") or raw.get("salaryRange") or ""),
            "url": url, "description": desc[:12000],
            "posted_at": str(raw.get("created_at") or raw.get("publication_date") or raw.get("date") or "")}

def fetch_json(url: str) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "AutoApplyAI/1.0 (+personal job discovery)", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=18) as response:
        return json.loads(response.read(5_000_000).decode("utf-8"))

def fetch_source(source: dict[str, str]) -> list[dict[str, Any]]:
    data = fetch_json(source["url"])
    if source["id"] == "arbeitnow":
        return data.get("data", []) if isinstance(data, dict) else []
    if source["id"] == "remotive":
        return data.get("jobs", []) if isinstance(data, dict) else []
    return []

def save_opportunity(item: dict[str, Any]) -> bool:
    match_score, reasons = score(item)
    item["match_score"], item["match_reasons"] = match_score, json.dumps(reasons)
    with closing(db()) as c:
        cur = c.execute("""INSERT OR IGNORE INTO agent_opportunities
          (external_id,title,company,source,location,job_type,stipend,salary,url,description,posted_at,match_score,match_reasons)
          VALUES (:external_id,:title,:company,:source,:location,:job_type,:stipend,:salary,:url,:description,:posted_at,:match_score,:match_reasons)""", item)
        c.commit()
        return cur.rowcount > 0

class AssignmentCreate(BaseModel):
    opportunity_id: int | None = None
    company: str = Field(min_length=1, max_length=160)
    role: str = Field(min_length=1, max_length=180)
    title: str = "Application assignment"
    instructions: str = ""
    assignment_url: str = ""
    submission_url: str = ""
    deadline: str = ""
    mandatory: bool = True
    notes: str = ""

class AssignmentUpdate(BaseModel):
    status: str | None = None
    title: str | None = None
    instructions: str | None = None
    assignment_url: str | None = None
    submission_url: str | None = None
    deadline: str | None = None
    mandatory: bool | None = None
    notes: str | None = None

@router.post("/scan")
def scan():
    init_agent_db()
    summary, errors, total_added = [], [], 0
    for source in SOURCES:
        try:
            rows = fetch_source(source)
            added = 0
            for raw in rows:
                item = normalize(raw, source["id"])
                if item and save_opportunity(item):
                    added += 1
            total_added += added
            summary.append({"source": source["name"], "found": len(rows), "added": added, "status": "ok"})
            with closing(db()) as c:
                c.execute("INSERT INTO agent_runs(source,found,added,created_at) VALUES(?,?,?,?)",
                          (source["id"], len(rows), added, now())); c.commit()
        except Exception as exc:
            errors.append(source["name"] + ": " + str(exc)[:240])
            summary.append({"source": source["name"], "found": 0, "added": 0, "status": "error"})
            with closing(db()) as c:
                c.execute("INSERT INTO agent_runs(source,errors,created_at) VALUES(?,?,?)",
                          (source["id"], str(exc)[:500], now())); c.commit()
    return {"sources": summary, "added": total_added, "errors": errors, "scanned_at": now(),
            "note": "Public discovery feeds only. Add approved provider APIs for additional platforms."}

@router.get("/opportunities")
def opportunities(q: str = "", minimum_score: int = 0, state: str = "all"):
    init_agent_db()
    with closing(db()) as c:
        rows = c.execute("SELECT * FROM agent_opportunities ORDER BY match_score DESC, discovered_at DESC").fetchall()
    result = []
    for row in rows:
        item = dict(row)
        text = (item["title"] + " " + item["company"] + " " + item["description"]).lower()
        if q and q.lower() not in text: continue
        if item["match_score"] < minimum_score: continue
        if state != "all" and item["state"] != state: continue
        item["match_reasons"] = json.loads(item["match_reasons"])
        result.append(item)
    return result

@router.post("/opportunities/{opportunity_id}/save")
def save_for_application(opportunity_id: int):
    init_agent_db()
    with closing(db()) as c:
        row = c.execute("SELECT * FROM agent_opportunities WHERE id=?", (opportunity_id,)).fetchone()
        if not row: raise HTTPException(404, "Opportunity not found")
        c.execute("UPDATE agent_opportunities SET state='saved' WHERE id=?", (opportunity_id,))
        existing = c.execute("SELECT id FROM applications WHERE company=? AND role=? AND url=?",
                             (row["company"], row["title"], row["url"])).fetchone()
        if not existing:
            c.execute("""INSERT INTO applications(company,role,platform,status,url,location,applied_on,notes)
                         VALUES(?,?,?,'Saved',?,?,?,'Saved from AutoApply AI discovery')""",
                      (row["company"] or "Company not listed", row["title"], row["source"],
                       row["url"], row["location"], datetime.now().date().isoformat()))
        c.commit()
    return {"status": "saved", "opportunity_id": opportunity_id,
            "message": "Opportunity added to the existing application tracker as Saved. It has not been submitted to the provider."}

@router.get("/assignments")
def assignments():
    init_agent_db()
    with closing(db()) as c:
        return [dict(r) for r in c.execute("SELECT * FROM agent_assignments ORDER BY CASE WHEN deadline='' THEN 1 ELSE 0 END, deadline ASC").fetchall()]

@router.post("/assignments")
def create_assignment(payload: AssignmentCreate):
    init_agent_db()
    with closing(db()) as c:
        cur = c.execute("""INSERT INTO agent_assignments
          (opportunity_id,company,role,title,instructions,assignment_url,submission_url,deadline,mandatory,status,notes)
          VALUES(?,?,?,?,?,?,?,?,?,'pending',?)""",
          (payload.opportunity_id,payload.company,payload.role,payload.title,payload.instructions,
           payload.assignment_url,payload.submission_url,payload.deadline,int(payload.mandatory),payload.notes))
        c.commit()
        return dict(c.execute("SELECT * FROM agent_assignments WHERE id=?", (cur.lastrowid,)).fetchone())

@router.patch("/assignments/{assignment_id}")
def update_assignment(assignment_id: int, payload: AssignmentUpdate):
    values = payload.model_dump(exclude_unset=True)
    allowed = {"pending", "in_progress", "submitted", "completed", "overdue"}
    if "status" in values and values["status"] not in allowed:
        raise HTTPException(422, "Invalid assignment status")
    with closing(db()) as c:
        if not c.execute("SELECT id FROM agent_assignments WHERE id=?", (assignment_id,)).fetchone():
            raise HTTPException(404, "Assignment not found")
        if values:
            sql = ", ".join(k + "=?" for k in values)
            c.execute("UPDATE agent_assignments SET " + sql + " WHERE id=?", (*[int(v) if isinstance(v, bool) else v for v in values.values()], assignment_id))
        c.commit()
        return dict(c.execute("SELECT * FROM agent_assignments WHERE id=?", (assignment_id,)).fetchone())

@router.get("/runs")
def runs():
    init_agent_db()
    with closing(db()) as c:
        return [dict(r) for r in c.execute("SELECT * FROM agent_runs ORDER BY id DESC LIMIT 30").fetchall()]

@router.get("/status")
def agent_status():
    init_agent_db()
    with closing(db()) as c:
        counts = c.execute("SELECT COUNT(*) total, SUM(CASE WHEN state='saved' THEN 1 ELSE 0 END) saved FROM agent_opportunities").fetchone()
        tasks = c.execute("SELECT COUNT(*) total, SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END) pending FROM agent_assignments").fetchone()
        last = c.execute("SELECT created_at FROM agent_runs ORDER BY id DESC LIMIT 1").fetchone()
    return {"opportunities": counts["total"] or 0, "saved": counts["saved"] or 0,
            "assignments": tasks["total"] or 0, "pending_assignments": tasks["pending"] or 0,
            "last_scan": last["created_at"] if last else None,
            "automatic_submission": "disabled_until_official_provider_api_configured",
            "execution_note": "The agent can discover, score, prepare and track applications. It does not bypass CAPTCHA/OTP or submit fabricated answers. Provider-specific submission adapters must be enabled only where officially supported."}


def start_scheduler():
    """Run discovery automatically every six hours in the single web worker."""
    global _scheduler
    init_agent_db()
    if _scheduler and _scheduler.running:
        return
    _scheduler = BackgroundScheduler(timezone="UTC")
    _scheduler.add_job(scan, "interval", hours=6, id="autoapply_discovery",
                       replace_existing=True, max_instances=1, coalesce=True)
    _scheduler.start()

def stop_scheduler():
    global _scheduler
    if _scheduler and _scheduler.running:
        _scheduler.shutdown(wait=False)
    _scheduler = None
