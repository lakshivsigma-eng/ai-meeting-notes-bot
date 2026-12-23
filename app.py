import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from openai import OpenAI
from pydantic import BaseModel, HttpUrl

load_dotenv()
ROOT = Path(__file__).parent
DB_PATH = ROOT / "meeting_notes.db"
FIRSTCALL_API_BASE = os.getenv("FIRSTCALL_API_BASE", "https://api.firstcall.dev").rstrip("/")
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


def firstcall_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {config('FIRSTCALL_API_KEY')}", "Content-Type": "application/json"}


def firstcall_error(response: requests.Response) -> HTTPException:
    try:
        detail = response.json().get("error", response.text[:500])
    except ValueError:
        detail = response.text[:500]
    return HTTPException(response.status_code, f"FirstCall error: {detail}")


def create_firstcall_bot(meeting_url: str) -> str:
    payload = {
        "meet_url": meeting_url,
        "bot_name": os.getenv("BOT_NAME", "AI Meeting Notes"),
        "mode": "audio-ws",
        "transcription": True,
        "transcript_retention_hours": 168,
    }
    response = requests.post(f"{FIRSTCALL_API_BASE}/v1/bots", headers=firstcall_headers(), json=payload, timeout=30)
    if not response.ok:
        raise firstcall_error(response)
    bot_id = response.json().get("bot_id")
    if not bot_id:
        raise HTTPException(502, "FirstCall did not return a bot ID.")
    return str(bot_id)


def get_firstcall_bot(bot_id: str) -> dict[str, Any]:
    response = requests.get(f"{FIRSTCALL_API_BASE}/v1/bots/{bot_id}", headers=firstcall_headers(), timeout=30)
    if not response.ok:
        raise RuntimeError(f"FirstCall status error: {response.text[:500]}")
    return response.json()


def fetch_firstcall_transcript(bot_id: str) -> str:
    response = requests.get(f"{FIRSTCALL_API_BASE}/v1/bots/{bot_id}/transcript", headers=firstcall_headers(), timeout=30)
    if not response.ok:
        raise RuntimeError(f"FirstCall transcript error: {response.text[:500]}")
    payload = response.json()
    entries = payload.get("entries", [])
    return "\n".join(f"{entry.get('speaker') or 'Speaker'}: {entry.get('text', '').strip()}" for entry in entries if entry.get("text", "").strip()).strip()


def summarize_meeting(meeting_id: int) -> None:
    with db() as connection:
        row = connection.execute("SELECT * FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
    if not row:
        return
    try:
        transcript = fetch_firstcall_transcript(row["bot_id"])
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
    except Exception as exc:
        with db() as connection:
            connection.execute("UPDATE meetings SET status = ? WHERE id = ?", (f"failed: {str(exc)[:180]}", meeting_id))


def monitor_firstcall_bot(meeting_id: int, bot_id: str) -> None:
    deadline = time.time() + 60 * 60 * 12
    while time.time() < deadline:
        try:
            details = get_firstcall_bot(bot_id)
            status = str(details.get("status", "")).lower()
            if status in {"ended", "error"}:
                with db() as connection:
                    connection.execute("UPDATE meetings SET status = ? WHERE id = ?", ("processing" if status == "ended" else "failed", meeting_id))
                if status == "ended":
                    summarize_meeting(meeting_id)
                return
            with db() as connection:
                connection.execute("UPDATE meetings SET status = ? WHERE id = ?", (status or "scheduled", meeting_id))
        except Exception:
            pass
        time.sleep(30)


@app.get("/")
def home() -> FileResponse:
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/api/meetings")
def list_meetings() -> list[dict[str, Any]]:
    with db() as connection:
        return [dict(row) for row in connection.execute("SELECT * FROM meetings ORDER BY id DESC LIMIT 25")]


@app.post("/api/meetings")
def schedule_meeting(body: MeetingRequest) -> dict[str, Any]:
    bot_id = create_firstcall_bot(str(body.meeting_url))
    created_at = datetime.now(timezone.utc).isoformat()
    with db() as connection:
        cursor = connection.execute("INSERT INTO meetings (bot_id, title, meeting_url, join_at, status, created_at) VALUES (?, ?, ?, ?, ?, ?)", (bot_id, body.title.strip() or "Zoom meeting", str(body.meeting_url), body.join_at.isoformat() if body.join_at else None, "scheduled", created_at))
        meeting_id = cursor.lastrowid
    threading.Thread(target=monitor_firstcall_bot, args=(meeting_id, bot_id), daemon=True).start()
    return {"id": meeting_id, "bot_id": bot_id, "status": "scheduled"}

