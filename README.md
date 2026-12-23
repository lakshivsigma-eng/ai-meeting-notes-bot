# Zoom Meeting Notes Bot

A small, self-hosted service that sends a meeting bot to a Zoom call, collects the transcript, summarizes it with OpenAI, and emails the notes to you after the meeting.

## What it does

1. Paste a Zoom meeting URL and optional start time into the dashboard.
2. The service creates a Recall.ai bot. Scheduled bots should be created at least 10 minutes before the meeting.
3. Recall.ai joins the call and posts the finished transcript to `/webhooks/recall`.
4. OpenAI creates a concise summary with decisions, action items, and follow-ups.
5. The notes are emailed to `EMAIL_TO`.

Everyone in the meeting should be told that an AI notetaker is present. Recording and transcription may require consent depending on where you are.

## Deploy as a website (no install for you)

This repository includes a `Dockerfile` and `render.yaml` for a one-click Render deployment. Connect the repository to Render, choose **New Web Service**, and Render will build the site. Add the environment variables shown in `.env.example` in Render's Environment page. The deployed site accepts the Zoom link and destination email in the browser.

After deployment, set `PUBLIC_BASE_URL` to the Render URL and configure the Recall.ai webhook at `https://your-render-url.onrender.com/webhooks/recall`.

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

For Recall.ai to deliver webhooks during local development, expose the app with a stable tunnel such as ngrok and set `PUBLIC_BASE_URL` to that HTTPS URL. Then configure a Recall webhook endpoint at:

`https://your-public-host/webhooks/recall`

Subscribe it to `transcript.done` and `transcript.failed`. Put the Recall workspace verification secret in `RECALL_WEBHOOK_SECRET`.

## Configuration

Copy `.env.example` to `.env` and fill in:

- `RECALL_API_KEY`: Recall.ai API key.
- `OPENAI_API_KEY`: OpenAI API key.
- `EMAIL_TO`: destination address.
- `SMTP_*`: your SMTP provider settings. Gmail requires an app password.
- `PUBLIC_BASE_URL`: public HTTPS URL, required for Recall webhooks.

The service uses `RECALL_REGION=us-east-1` by default. Change it if your Recall workspace uses another region.

## Production notes

- Put the service behind HTTPS and a real database before sharing it with other people.
- Add login/authentication before exposing the dashboard publicly.
- For â€œevery meetingâ€ automation, connect a calendar provider and call the same `POST /api/meetings` endpoint for each calendar event containing a Zoom link. The endpoint already accepts `join_at`, so calendar sync can be added without changing the summarization or email pipeline.
- The bot is single-use per meeting. Recurring calendar events should create one bot for each occurrence.

