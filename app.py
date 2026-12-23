import hashlib
import hmac
import json
import os
import base64
import smtplib
import sqlite3
import threading
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from openai import OpenAI
from pydantic import BaseModel, HttpUrl

load_dotenv()

ROOT = Path(__file__).parent
DB_PATH = ROOT / "meeting_notes.db"
app = FastAPI(title="Zoom Meeting Notes Bot")
db_lock = threading.Lock()


def db() -> sqlite3.Connection:
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def init_db() -> None:
    with db() as connection:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS meetings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bot_id TEXT UNIQUE,
                title TEXT NOT NULL,
                meeting_url TEXT NOT NULL,
                join_at TEXT,
                status TEXT NOT NULL,
                email_to TEXT NOT NULL,
                transcript TEXT DEFAULT '',
                summary TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                emailed_at TEXT
            )"""
        )


init_db()


class MeetingRequest(BaseModel):
    meeting_url: HttpUrl
    title: str = "Zoom meeting"
    email_to: str
    join_at: datetime | None = None


def config(name: str, required: bool = True) -> str:
    value = os.getenv(name, "").strip()
    if required and not value:
        raise HTTPException(500, f"Missing {name}. Add it to .env first.")
    return value


def recall_url(path: str = "") -> str:
    region = os.getenv("RECALL_REGION", "us-east-1")
    return f"https://{region}.recall.ai/api/v1/{path.lstrip('/')}"


def recall_headers() -> dict[str, str]:
    return {"Authorization": f"Token {config('RECALL_API_KEY')}", "Content-Type": "application/json"}


def create_recall_bot(meeting_url: str, title: str, join_at: datetime | None) -> dict[str, Any]:
    public_base = config("PUBLIC_BASE_URL").rstrip("/")
    body: dict[str, Any] = {
        "meeting_url": meeting_url,
        "bot_name": os.getenv("BOT_NAME", "AI Meeting Notes"),
        "metadata": {"title": title},
        "recording_config": {
            "transcript": {
                "provider": {"recallai_streaming": {"mode": "prioritize_accuracy", "language_code": "en"}},
                "diarization": {"use_separate_streams_when_available": True},
            },
            "realtime_endpoints": [{
                "type": "webhook",
                "url": f"{public_base}/webhooks/recall",
                "events": ["transcript.data"],
            }],
        },
    }
    if join_at:
        body["join_at"] = join_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    response = requests.post(recall_url("bot/"), headers=recall_headers(), json=body, timeout=30)
    if not response.ok:
        raise HTTPException(response.status_code, f"Recall.ai error: {response.text[:500]}")
    return response.json()


def transcript_text(payload: dict[str, Any]) -> tuple[str, str | None]:
    data = payload.get("data", {})
    nested = data.get("data", data)
    words = nested.get("words", []) if isinstance(nested, dict) else []
    text = " ".join(word.get("text", "") for word in words).strip()
    bot_id = ((nested.get("bot") or {}).get("id") if isinstance(nested, dict) else None) or payload.get("bot_id")
    if not text and isinstance(nested, dict):
        text = str(nested.get("text", "")).strip()
    return text, bot_id


def verify_recall_request(raw: bytes, request: Request, secret: str) -> None:
    """Verify current Recall/Svix webhook headers against the raw request body."""
    webhook_id = request.headers.get("webhook-id") or request.headers.get("svix-id")
    timestamp = request.headers.get("webhook-timestamp") or request.headers.get("svix-timestamp")
    signature_header = request.headers.get("webhook-signature") or request.headers.get("svix-signature")
    if not (webhook_id and timestamp and signature_header):
        raise HTTPException(401, "Missing Recall webhook verification headers")
    if not secret.startswith("whsec_"):
        raise HTTPException(500, "RECALL_WEBHOOK_SECRET must be a Recall workspace secret")
    try:
        key = base64.b64decode(secret.removeprefix("whsec_"))
        signed = f"{webhook_id}.{timestamp}.".encode() + raw
        expected = hmac.new(key, signed, hashlib.sha256).digest()
        for versioned in signature_header.split(" "):
            version, encoded = versioned.split(",", 1)
            if version == "v1" and hmac.compare_digest(expected, base64.b64decode(encoded)):
                return
    except (ValueError, TypeError):
        pass
    raise HTTPException(401, "Invalid Recall webhook signature")


def summarize_and_email(meeting_id: int) -> None:
    with db() as connection:
        row = connection.execute("SELECT * FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
    if not row or not row["transcript"].strip():
        return

    client = OpenAI(api_key=config("OPENAI_API_KEY"))
    prompt = f"""You are an expert meeting secretary. Turn this transcript into useful notes.
Return Markdown with exactly these sections:
## Summary
## Decisions
## Action items
## Open questions
Include owners and due dates only when the transcript states them. Do not invent facts.

Meeting title: {row['title']}
Transcript:
{row['transcript']}"""
    result = client.responses.create(model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"), input=prompt)
    summary = result.output_text.strip()

    message = EmailMessage()
    message["Subject"] = f"Meeting notes: {row['title']}"
    message["From"] = config("SMTP_FROM")
    message["To"] = row["email_to"] or config("EMAIL_TO")
    message.set_content(f"{summary}\n\n--- Transcript ---\n{row['transcript']}")
    with smtplib.SMTP(config("SMTP_HOST"), int(os.getenv("SMTP_PORT", "587"))) as smtp:
        smtp.starttls()
        smtp.login(config("SMTP_USERNAME"), config("SMTP_PASSWORD"))
        smtp.send_message(message)

    with db() as connection:
        connection.execute(
            "UPDATE meetings SET summary = ?, status = 'emailed', emailed_at = ? WHERE id = ?",
            (summary, datetime.now(timezone.utc).isoformat(), meeting_id),
        )


@app.get("/")
def home() -> FileResponse:
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/api/meetings")
def list_meetings() -> list[dict[str, Any]]:
    with db() as connection:
        return [dict(row) for row in connection.execute("SELECT * FROM meetings ORDER BY id DESC LIMIT 25")]


@app.post("/api/meetings")
def schedule_meeting(body: MeetingRequest) -> dict[str, Any]:
    bot = create_recall_bot(str(body.meeting_url), body.title.strip() or "Zoom meeting", body.join_at)
    created_at = datetime.now(timezone.utc).isoformat()
    with db() as connection:
        cursor = connection.execute(
            "INSERT INTO meetings (bot_id, title, meeting_url, join_at, status, email_to, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (bot["id"], body.title.strip() or "Zoom meeting", str(body.meeting_url), body.join_at.isoformat() if body.join_at else None, "scheduled", body.email_to.strip(), created_at),
        )
        meeting_id = cursor.lastrowid
    return {"id": meeting_id, "bot_id": bot["id"], "status": "scheduled"}


@app.post("/webhooks/recall")
async def recall_webhook(request: Request, background_tasks: BackgroundTasks) -> JSONResponse:
    raw = await request.body()
    secret = os.getenv("RECALL_WEBHOOK_SECRET", "").strip()
    if secret:
        verify_recall_request(raw, request, secret)
    payload = json.loads(raw or b"{}")
    event = payload.get("event", "")
    text, bot_id = transcript_text(payload)
    if event == "transcript.data" and bot_id and text:
        with db() as connection:
            connection.execute("UPDATE meetings SET transcript = COALESCE(transcript, '') || ? WHERE bot_id = ?", (f"{text}\n", bot_id))
    if event == "transcript.done" or payload.get("type") == "transcript.done":
        bot_id = bot_id or payload.get("data", {}).get("bot", {}).get("id")
        if bot_id:
            with db() as connection:
                row = connection.execute("SELECT id FROM meetings WHERE bot_id = ?", (bot_id,)).fetchone()
                if row:
                    connection.execute("UPDATE meetings SET status = 'processing' WHERE bot_id = ?", (bot_id,))
                    background_tasks.add_task(summarize_and_email, row["id"])
    return JSONResponse({"ok": True})

