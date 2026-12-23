import hashlib
import hmac
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from openai import OpenAI
from pydantic import BaseModel, HttpUrl

load_dotenv()
ROOT = Path(__file__).parent
DB_PATH = ROOT / "meeting_notes.db"
VEXA_API_BASE = os.getenv("VEXA_API_BASE", "https://api.cloud.vexa.ai").rstrip("/")
app = FastAPI(title="Zoom Meeting Notes Bot")

def db() -> sqlite3.Connection:
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection

def init_db() -> None:
    with db() as connection:
        connection.execute("""CREATE TABLE IF NOT EXISTS meetings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bot_id TEXT UNIQUE,
            title TEXT NOT NULL,
            meeting_url TEXT NOT NULL,
            join_at TEXT,
            status TEXT NOT NULL,
            email_to TEXT NOT NULL DEFAULT '',
            transcript TEXT DEFAULT '',
            summary TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            emailed_at TEXT
        )""")

init_db()

class MeetingRequest(BaseModel):
    meeting_url: HttpUrl
    title: str = "Zoom meeting"
    join_at: datetime | None = None

def config(name: str, required: bool = True) -> str:
    value = os.getenv(name, "").strip()
    if required and not value:
        raise HTTPException(500, f"Missing {name}. Add it in Render Environment first.")
    return value

def vexa_headers() -> dict[str, str]:
    return {"X-API-Key": config("VEXA_API_KEY"), "Content-Type": "application/json"}

def zoom_meeting_id(meeting_url: str) -> str:
    match = re.search(r"/j/(\d+)", urlparse(meeting_url).path)
    if not match:
        raise HTTPException(422, "Use a Zoom link containing /j/meeting-number.")
    return match.group(1)

def configure_vexa_webhook() -> None:
    public_base = config("PUBLIC_BASE_URL").rstrip("/")
    response = requests.put(
        f"{VEXA_API_BASE}/user/webhook",
        headers=vexa_headers(),
        json={"webhook_url": f"{public_base}/webhooks/vexa", "webhook_secret": config("VEXA_WEBHOOK_SECRET"), "webhook_events": {"meeting.completed": True, "bot.failed": True}},
        timeout=30,
    )
    if not response.ok:
        raise HTTPException(response.status_code, f"Vexa webhook setup error: {response.text[:500]}")

def create_vexa_bot(meeting_url: str, join_at: datetime | None) -> str:
    payload: dict[str, Any] = {"platform": "zoom", "meeting_url": meeting_url, "bot_name": os.getenv("BOT_NAME", "AI Meeting Notes"), "language": "en", "task": "transcribe"}
    if join_at:
        payload["start_time"] = int(join_at.timestamp())
    response = requests.post(f"{VEXA_API_BASE}/bots", headers=vexa_headers(), json=payload, timeout=30)
    if not response.ok:
        raise HTTPException(response.status_code, f"Vexa bot error: {response.text[:500]}")
    return zoom_meeting_id(meeting_url)

def fetch_vexa_transcript(meeting_id: str) -> str:
    response = requests.get(f"{VEXA_API_BASE}/transcripts/zoom/{meeting_id}", headers=vexa_headers(), timeout=30)
    if not response.ok:
        raise RuntimeError(f"Vexa transcript error: {response.text[:500]}")
    segments = response.json().get("segments", [])
    return "\n".join(f"{s.get('speaker') or 'Speaker'}: {s.get('text', '').strip()}" for s in segments if s.get("text", "").strip() and s.get("completed", True)).strip()

def summarize_meeting(meeting_id: int) -> None:
    with db() as connection:
        row = connection.execute("SELECT * FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
    if not row:
        return
    transcript = fetch_vexa_transcript(row["bot_id"])
    if not transcript:
        with db() as connection:
            connection.execute("UPDATE meetings SET status = 'completed_no_transcript' WHERE id = ?", (meeting_id,))
        return
    client = OpenAI(api_key=config("OPENAI_API_KEY"))
    prompt = f"""Create concise meeting notes from this transcript.
Return Markdown with exactly these sections:
## Summary
## Decisions
## Action items
## Open questions
Do not invent owners or due dates.

Meeting: {row['title']}
Transcript:
{transcript}"""
    result = client.responses.create(model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"), input=prompt)
    with db() as connection:
        connection.execute("UPDATE meetings SET transcript = ?, summary = ?, status = 'completed' WHERE id = ?", (transcript, result.output_text.strip(), meeting_id))

def verify_vexa_webhook(raw: bytes, request: Request) -> None:
    timestamp = request.headers.get("x-webhook-timestamp", "")
    signature = request.headers.get("x-webhook-signature", "")
    expected = "sha256=" + hmac.new(config("VEXA_WEBHOOK_SECRET").encode(), f"{timestamp}.".encode() + raw, hashlib.sha256).hexdigest()
    if not timestamp or not hmac.compare_digest(expected, signature):
        raise HTTPException(401, "Invalid Vexa webhook signature")

@app.get("/")
def home() -> FileResponse:
    return FileResponse(ROOT / "static" / "index.html")

@app.get("/api/meetings")
def list_meetings() -> list[dict[str, Any]]:
    with db() as connection:
        return [dict(row) for row in connection.execute("SELECT * FROM meetings ORDER BY id DESC LIMIT 25")]

@app.post("/api/meetings")
def schedule_meeting(body: MeetingRequest) -> dict[str, Any]:
    configure_vexa_webhook()
    meeting_url = str(body.meeting_url)
    native_id = create_vexa_bot(meeting_url, body.join_at)
    created_at = datetime.now(timezone.utc).isoformat()
    with db() as connection:
        cursor = connection.execute("INSERT INTO meetings (bot_id, title, meeting_url, join_at, status, created_at) VALUES (?, ?, ?, ?, ?, ?)", (native_id, body.title.strip() or "Zoom meeting", meeting_url, body.join_at.isoformat() if body.join_at else None, "scheduled", created_at))
        meeting_id = cursor.lastrowid
    return {"id": meeting_id, "bot_id": native_id, "status": "scheduled"}

@app.post("/webhooks/vexa")
async def vexa_webhook(request: Request, background_tasks: BackgroundTasks) -> JSONResponse:
    raw = await request.body()
    verify_vexa_webhook(raw, request)
    payload = json.loads(raw or b"{}")
    event = payload.get("event_type") or payload.get("event") or payload.get("type")
    meeting = (payload.get("data") or {}).get("meeting") or payload.get("meeting") or {}
    native_id = str(meeting.get("native_meeting_id") or meeting.get("native_id") or meeting.get("meeting_id") or "")
    if event == "meeting.completed" and native_id:
        with db() as connection:
            row = connection.execute("SELECT id FROM meetings WHERE bot_id = ?", (native_id,)).fetchone()
            if row:
                connection.execute("UPDATE meetings SET status = 'processing' WHERE id = ?", (row["id"],))
                background_tasks.add_task(summarize_meeting, row["id"])
    elif event == "bot.failed" and native_id:
        with db() as connection:
            connection.execute("UPDATE meetings SET status = 'failed' WHERE bot_id = ?", (native_id,))
    return JSONResponse({"ok": True})

