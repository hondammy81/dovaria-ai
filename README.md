# Dovaria AI

A live agent with its own face: clean chat first, side navigation
(Search, Chat, Feed, Ideas, Goals), voice in and spoken replies,
per-person memory, tasks and reminders underneath, and hard gates on
send, submit, pay, account, and deploy. Free routes only. It stands
alone: no platform banner, no third-party branding.

## How it thinks

- Brain: charter system prompt, draft, critic check, one rewrite if the
  critic finds material problems. Self-check notes never reach the user.
- Route: OpenRouter free models only, under a zero-pay allowlist, and
  conserved: one OpenRouter attempt per ordinary request (max two for
  high-stakes prompts), because free variants cap at 20/min and 50/day
  without credits and failed attempts count. A 429 stops OpenRouter
  for that request. Optional Gemini free Flash-Lite if
  `GEMINI_API_KEY` is set, optional Groq free tier if `GROQ_API_KEY`
  is set, then Pollinations Classic (`openai-fast`, keyless, about
  1 request per 30 seconds per IP) as last fallback.
- Privacy: prompts normally go to OpenRouter only. On fallback they go
  to Groq (only if its key is configured) or to Pollinations. Nothing
  is sent to Pollinations when OpenRouter answers.
- Key: read from the environment only (`OPENROUTER_API_KEY`). No secret
  is in this repo. With no key, the agent says so plainly (offline mode)
  and still handles remember, remind, and what's-open locally.
- Memory and tasks: SQLite per person, isolated rows. One person's
  memory is never read into another person's conversation.

## Run locally

```bash
cd dovaria-ai-app
OPENROUTER_API_KEY=your-key-here python3 app.py
# open http://127.0.0.1:8791
```

Without the key it still runs; live answers wait for the key.

Tests (no key needed, fake transport):

```bash
python3 -c "import tests.test_brain, tests.test_agent"  # or pytest if installed
```

## Deploy on Render (free)

1. Push this folder to a GitHub repo (public or private).
2. On render.com: New, then Blueprint, connect the repo. Render reads
   `render.yaml` and creates the free web service `dovaria-ai`.
   Or: New, then Web Service, runtime Python, build command `true`,
   start command `python3 app.py`, plan Free.
3. In the service, open Environment and add:
   `OPENROUTER_API_KEY` with the Dovaria AI key from
   openrouter.ai, Settings, Keys. This is the one step only the owner
   does; the key never goes in code or chat.
4. Deploy. Open the service URL, check `/health` says
   `"brain": "live"`, then talk to it. On a phone, use Install app /
   Add to Home Screen to keep it as an app.

Notes on the free tier: the service sleeps when idle and wakes on the
first visit, and its disk is ephemeral, so memory and tasks reset on
redeploy or restart. That is fine for the first public face; a paid
disk or external database is a later, owner-approved step. Free model
routes are rate limited (about 50 requests a day on a no-credit
OpenRouter account), so answers can be slow or briefly unavailable;
the agent says so instead of faking one.
