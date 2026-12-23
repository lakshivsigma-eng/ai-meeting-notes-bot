# Zoom Meeting Notes Bot

A small, self-hosted service that sends a Vexa meeting bot to a Zoom call, collects the transcript, summarizes it with OpenAI, and shows the notes in the dashboard after the meeting.

## What it does

1. Paste a Zoom meeting URL and optional start time into the dashboard.
2. The service creates a Vexa bot. Scheduled bots should be created at least 10 minutes before the meeting.
3. Vexa joins the call and posts the finished status to `/webhooks/vexa`.
4. OpenAI creates a concise summary with decisions, action items, and follow-ups.
5. The summary appears in the dashboard.

Everyone in the meeting should be told that an AI notetaker is present. Recording and transcription may require consent depending on where you are.

## Deploy as a website (no install for you)

This repository includes a `Dockerfile` and `render.yaml` for a one-click Render deployment. Connect the repository to Render, choose **New Web Service**, and Render will build the site. Add the environment variables shown in `.env.example` in Render's Environment page.

After deployment, set `PUBLIC_BASE_URL` to the Render URL. The app configures the Vexa webhook automatically when you schedule the first meeting.

## Run locally

Requirements: Python 3.11+

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
uvicorn app:app --reload
```

Open http://127.0.0.1:8000.

For Vexa to deliver webhooks during local development, expose the app with a stable tunnel such as ngrok and set `PUBLIC_BASE_URL` to that HTTPS URL. The app configures the Vexa webhook endpoint automatically.

The Vexa webhook endpoint is `https://your-public-host/webhooks/vexa`.

## Configuration

Copy `.env.example` to `.env` and fill in:

- `VEXA_API_KEY`: Vexa API key.
- `VEXA_WEBHOOK_SECRET`: any long random secret, used to verify Vexa webhooks.
- `OPENAI_API_KEY`: OpenAI API key.
- `PUBLIC_BASE_URL`: public HTTPS URL, required for Vexa webhooks.

The service uses Vexaâ€™s hosted API by default. Set `VEXA_API_BASE` only when self-hosting Vexa.

## Production notes

- Put the service behind HTTPS and a real database before sharing it with other people.
- Add login/authentication before exposing the dashboard publicly.
- For â€œevery meetingâ€ automation, connect a calendar provider and call the same `POST /api/meetings` endpoint for each calendar event containing a Zoom link. The endpoint already accepts `join_at`, so calendar sync can be added without changing the summarization or email pipeline.
- The bot is single-use per meeting. Recurring calendar events should create one bot for each occurrence.

