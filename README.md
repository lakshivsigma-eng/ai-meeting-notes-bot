# AI Meeting Notes Bot

A no-install web app that sends a FirstCall bot to a Zoom meeting, collects the transcript, summarizes it with OpenAI, and shows the notes in the dashboard.

## Flow

1. Paste a Zoom meeting link into the website.
2. FirstCall joins as a visible meeting participant and transcribes the call.
3. The app polls the bot until the meeting ends, downloads the transcript, and creates structured notes.
4. The summary appears in the dashboard.

Everyone in the meeting should be told that an AI notetaker is present. Recording and transcription may require consent depending on where you are.

## Environment variables

- `FIRSTCALL_API_KEY`: API key from the FirstCall dashboard.
- `FIRSTCALL_API_BASE`: defaults to `https://api.firstcall.dev`.
- `OPENAI_API_KEY`: key used to summarize the transcript.
- `OPENAI_MODEL`: defaults to `gpt-4o-mini`.
- `BOT_NAME`: name displayed in the meeting.

FirstCall currently advertises 6 free hours with no credit card. The bot is visible in Zoom, and the host can admit or remove it.

## Run locally

```bash
python -m venv .venv
.venv\\Scripts\\activate
pip install -r requirements.txt
copy .env.example .env
uvicorn app:app --reload
```

