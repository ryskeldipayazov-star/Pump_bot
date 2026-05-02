# Telegram Trading Bot (Pump_bot)

## Project Overview
A Telegram bot that scans crypto markets for PUMP/DUMP signals and sends alerts to a configured chat.

## Architecture
- `bot.py` — main bot logic, signal scanning, Telegram messaging
- `dashboard.py` — web dashboard for viewing signals (port via $PORT env var, default 5000)
- `requirements.txt` — Python dependencies
- `Procfile` — process definitions for Railway/Heroku (worker + web)
- `railway.toml` — Railway deployment configuration (restart policy: always, max retries: 10)
- `render.yaml` — Render deployment configuration (worker + web service)
- `runtime.txt` — Python version pin (3.12.11)

## Environment Variables Required
- `TELEGRAM_TOKEN` — Telegram bot token (from @BotFather)
- `TELEGRAM_CHAT_ID` — Telegram chat/channel ID to send signals to

## GitHub Repository
https://github.com/ryskeldipayazov-star/Pump_bot

## Deployment

### Railway
1. Connect GitHub repo at https://railway.app
2. Add Variables: `TELEGRAM_TOKEN` and `TELEGRAM_CHAT_ID`
3. Railway uses `railway.toml` — starts `python bot.py`, restarts automatically on crash

### Render
1. Connect GitHub repo at https://render.com
2. Render uses `render.yaml` — creates a Background Worker for the bot
3. Set `TELEGRAM_TOKEN` and `TELEGRAM_CHAT_ID` in Render environment settings

Both platforms restart the bot automatically if it crashes.
