# Telegram bot for Render + OpenRouter

The app receives Telegram updates through a webhook and requests answers from OpenRouter's free-model router. It needs these Render environment variables:

- `TELEGRAM_BOT_TOKEN`
- `OPENROUTER_API_KEY`

Render supplies `PORT` and `RENDER_EXTERNAL_URL` automatically. The free Render web service sleeps after 15 minutes without inbound traffic; a Telegram message wakes it, so replies after a long pause can be delayed.
