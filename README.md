<div align="center">

# Dovaria AI

![Dovaria AI live, free routes](https://img.shields.io/badge/Dovaria%20AI-Live%20%C2%B7%20free%20routes-e2703a?style=flat-square&labelColor=0d1117)

**A standalone live agent on free routes only.**

Chat first · Search · Per-person memory · Tasks · Tools · Voice

[**Live**](https://dovaria-ai.onrender.com) · [Health check](https://dovaria-ai.onrender.com/health)

</div>

> **Honest status:** this is actively being built. The free host sleeps, so
> the first load can take a while. Chat, search, memory, accounts, tasks,
> documents, weather, places, and code execution are live. Video, music, and
> image editing routes exist but need provider credit to generate. Browser
> control, payments, calls/texts, and health/home integrations are not built
> yet. The full, current list is in the Abilities view and `/api/capabilities`
> in the app itself, not just claimed here.

---

A live agent with its own face: clean chat first, side navigation
(Search, Chat, Feed, Ideas, Goals, Memory, Abilities), voice in and
spoken replies, per-person memory, tasks and reminders underneath,
and hard gates on send, submit, pay, account, and deploy. Free routes
only. It stands alone: no platform banner, no third-party branding.

## Tools (build all7, Dec 23, 2026)

Structured tool routing runs before the model:

- Image generation: "draw ..." / "generate an image of ..." via the
  Pollinations Classic free route (keyless, one image per 45 seconds
  per network, 768x768 area cap, small logo on free images; the prompt
  is sent to Pollinations). Shown in chat with a download link.
- Web search: "search for ...". When `TAVILY_API_KEY` is set, Tavily
  runs first at basic depth (1 credit; advanced is never used, no
  answer, raw content, or images). When `EXA_API_KEY` is set, Exa
  runs at lite type with highlights only, and only if Tavily left
  the list short, so one question does not spend both free
  allowances; results are capped at 10. The query is sent to
  whichever keyed provider answers. Keyless Brave and DuckDuckGo
  Lite then fill gaps, merged in parallel with en-US/US locale
  parameters; Bing HTML and Marginalia public JSON fill further
  when routes are rate-limited or return too little. Every candidate is
  relevance-scored on title, snippet, and URL against the query
  terms, duplicates across routes are merged, and clearly irrelevant
  results are dropped. Fewer than two relevant results triggers one
  exact quoted-phrase retry on the keyless routes that answered
  (keyed routes are never retried, to conserve credits). If only
  low-relevance pages come back, it says so instead of presenting
  junk as matches. Results carry source links and the routes
  that found them. "read <link>" fetches a public
  page through an SSRF guard (public addresses only, redirects
  re-validated, size and time capped) and summarizes with the source.
- File upload (attach button, 4 MB max): images go to vision via
  Groq `qwen/qwen3.8-27b` when `GROQ_API_KEY` is set (env
  `GROQ_VISION_MODEL` overrides), then one OpenRouter `:free` vision
  model when `OPENROUTER_API_KEY` is set, then Pollinations Classic
  keyless vision. The image is sent to the provider that answers.
  Provider error code/message is logged and shown safely, with no
  key or image data. txt/md/csv/json/code files are
  read, CSVs summarized locally. Other types are refused plainly.
- Documents: "make a pdf called Notes: ..." creates downloadable
  txt, md, CSV, HTML (escaped), or PDF. Links expire in about an hour.
- Calculator and data: "calculate 17+25" (safe AST arithmetic, no code
  execution), "stats: 10, 20, 30", word count, JSON check, SHA-256.
- Tasks and goals: "add task:", "add goal:", "complete task N: proof",
  "kill task N: reason", Goals view. Reminders surface in app and
  chat when due; Web Push when VAPID keys are set (below).
- Memory controls: Memory view, "what do you remember", "forget N",
  export JSON (`/api/memory/export`). Per person, isolated.
- Abilities view and `/api/capabilities`: live now vs needs the
  person's account or a decision vs not built. Extension interfaces
  for connectors, background jobs, and push exist in
  `dovaria_ai/capabilities.py`; empty means not connected, never faked.
- Streaming: `POST /talk/stream` delivers server-sent events (status,
  reply chunks, done). Free model routes do not token-stream, so
  chunks carry the finished reply.
- Accounts: email/password (PBKDF2 hashed), session cookie, guest
  memory/tasks/rooms merge into the account on sign-in.
- Durable storage: set `DATABASE_URL` to a free Postgres and memory,
  tasks, accounts, rooms, vault, jobs move there (psycopg). Neon
  pooled URLs work as pasted: channel_binding/options params that
  libpq/PgBouncer reject are stripped on retry, sslmode=require is
  ensured, prepared statements are off for PgBouncer, and a failed
  connect reports a sanitized `storage_error` in `/api/me` instead
  of silently falling back. Without `DATABASE_URL`, SQLite on the
  ephemeral free disk; the app says so.
- Push: Web Push, service worker at /sw.js, enable in Account panel.
  `VAPID_PUBLIC_KEY`/`VAPID_PRIVATE_KEY` env vars win when set;
  otherwise the server generates a keypair once and persists it in
  its database, so push configures itself. Same for
  `CONNECTOR_ENCRYPTION_KEY`. Generated secrets are never exposed
  through any API; `/api/me` reports only their source (env/database).
- Background: in-process scheduler (30s tick) runs reminder,
  scheduled-check, and consolidation jobs while the process is awake.
  Free host sleep pauses it; that limit is stated in chat.
- Feed, ideas, tracking, group rooms (invite codes), approvals queue,
  per-person encrypted vault (passphrase never stored), parallel
  workers ("parallel: <topic>"), memory consolidation.
- Weather/places/maps: Open-Meteo (wttr.in fallback) + OpenStreetMap Nominatim, free.
  Shopping/travel/restaurant/ticket: search with links, never books.
- Office: create/read xlsx, docx, pptx; PDF text extraction; OCR via
  vision on page images; downloadable HTML app/page generator.
- Audio: Groq Whisper transcription and Orpheus voice notes/podcast
  audio when `GROQ_API_KEY` is set (free plan limits apply).
- Code: Python/JavaScript in a free external sandbox (Paiza.IO guest,
  then Judge0 CE, then Wandbox; code is sent there). No local shell.
- Video/music/image editing: Pollinations gen routes need the key
  plus pollen credit (video/music paid-only, edit costs pollen);
  at 0 pollen they honestly refuse.
- Connectors: per-user Google/Microsoft OAuth flow (email, calendar,
  contacts, read-only scopes). Needs owner OAuth client id/secret and
  `CONNECTOR_ENCRYPTION_KEY`; tokens stored encrypted, each person
  connects only their own account. Nobody's access is duplicated.
- Safety: write endpoints rate limited per IP, body and message size
  capped, artifact downloads tokened, security headers set.

## How it thinks

- Brain: charter system prompt, draft, critic check, one rewrite if the
  critic finds material problems. Self-check notes never reach the user.
- Route: OpenRouter free models only, under a zero-pay allowlist, and
  conserved: one OpenRouter attempt per request, because free variants
  cap at 20/min and 50/day without credits and failed attempts count.
  A 429 stops OpenRouter for that request. Optional Gemini free
  Flash-Lite if `GEMINI_API_KEY` is set, optional Groq free tier if
  `GROQ_API_KEY` is set, then two keyless fallbacks (verified live
  Dec 22, 2026): Kilo AI Gateway free models (no key sent, up to
  about 100 requests/hour/IP) and OVHcloud AI Endpoints anonymous
  (no key sent, about 2 requests/minute/IP/model, model rotated per
  request), then Pollinations Classic (`openai-fast`, keyless) last.
  Total attempts per answer: at most 5 inside a 40 second deadline,
  each fallback capped at 12 seconds.
- Privacy: prompts normally go to OpenRouter only. When it cannot
  answer, the same prompt goes to the next fallback in line: Groq
  (only if its key is configured), Kilo, OVHcloud, then Pollinations.
  Nothing is sent to a fallback when an earlier route answers. Kilo's
  free models are flagged by Kilo as possibly training on prompts, so
  treat the Kilo fallback as not private; OVHcloud anonymous and
  Pollinations are third-party services with their own policies. Do
  not send secrets or sensitive personal data to Dovaria AI.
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
python3 -m pytest tests -q
```

## Deploy on Render (free)

1. Push this folder to a GitHub repo (public or private).
2. On render.com: New, then Blueprint, connect the repo. Render reads
   `render.yaml` and creates the free web service `dovaria-ai`.
   Or: New, then Web Service, runtime Python, build command `pip install -r requirements.txt`,
   start command `python3 app.py`, plan Free.
3. In the service, open Environment and add:
   `OPENROUTER_API_KEY` with the Dovaria AI key from
   openrouter.ai, Settings, Keys. Optional free search keys:
   `TAVILY_API_KEY` and `EXA_API_KEY`, each from that provider's own
   dashboard; search works keyless without them. Keys are entered
   by the owner only and never go in code or chat.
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
