# Telegram Trading Bot (Pump_bot)

## Project Overview
A Telegram bot that scans crypto markets for PUMP/DUMP signals and sends alerts to a configured chat.

## Architecture
- `bot.py` — main bot logic, signal scanning, Telegram messaging
- `dashboard.py` — web dashboard for viewing signals
- `requirements.txt` — Python dependencies
- `Procfile` — process definitions for Railway/Render (worker + web)
- `railway.toml` — Railway deployment configuration

## Environment Variables Required
- `TELEGRAM_TOKEN` — Telegram bot token (from @BotFather)
- `TELEGRAM_CHAT_ID` — Telegram chat/channel ID to send signals to

## GitHub Repository
https://github.com/ryskeldipayazov-star/Pump_bot

## Deployment
Intended for Railway or Render deployment for 24/7 hosting.
- Start command: `python bot.py`
- Restart policy: always
