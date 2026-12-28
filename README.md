# RealEstate OS

An AI agent that answers and makes real estate calls in natural Hindi and English, books site visits, and writes everything into a CRM built for it.

**The problem:** builders and brokers lose buyers because enquiries are called back late, and automated calls sound fake. **What this does:** a buyer calls or fills in a form, and the agent talks to them like a person would, offers homes from the real list, books a visit and hands the sales team a lead with the recording, transcript and summary.

## What works today
| | |
|---|---|
| **Calls** | Buyers ring in, the agent rings back enquiries, or you talk to it from the browser |
| **Conversation** | Hindi, English or a mix. It stops when interrupted, says it is an AI, and says the call is recorded |
| **Facts** | Prices, homes and visit times come from the database, never from the model |
| **Visits** | Reads the booking back and waits for a yes before saving it |
| **Follow-up calls** | "Call me at five" becomes an AI call at five. Staff can also ask the agent to ring with a message |
| **CRM** | Live calls, leads, recordings, transcripts, summaries, visits, properties with pictures, staff and settings |
| **Safeguards** | Calling hours, do-not-contact, proof of consent, limited attempts, a test list and an off switch |

This is an MVP. [What is not done yet](docs/pitch-guide.md#what-is-not-done-yet) is listed plainly.

## Show it to someone
Follow **[docs/pitch-guide.md](docs/pitch-guide.md)**: a ten-minute script, a checklist for the day, and what to do if something fails.

## Run it on Windows
You need [Docker Desktop](https://www.docker.com/products/docker-desktop/), [uv](https://docs.astral.sh/uv/), [Node.js](https://nodejs.org/) and [pnpm](https://pnpm.io/), plus a Gemini key (the voice) and an OpenAI key (the summaries).

First time, from the repository folder, with Docker running:

```powershell
Copy-Item services\backend\.env.example services\backend\.env   # then fill in GEMINI_API_KEY and OPENAI_API_KEY
cd services\backend; uv sync; cd ..\..\apps\web; pnpm install; cd ..\..
```

Every time:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start.ps1
```

It starts the database and all four services, then prints the address: http://localhost:3100. Ctrl+C stops them.

Create a clean demo company with sample leads, and logins for a reviewer:

```powershell
cd services\backend
uv run python -m app.cli prepare-demo
```

The logins are saved in `services\backend\var\reviewer-logins.txt`. Sign in with the admin login and open the **Demo guide**. Talking to the agent from the browser needs a microphone but no phone line. For real phone calls, see [Phone calls](docs/pitch-guide.md#phone-calls).

## How it fits together
```
 Phone ── Exotel ──┐
                   ├── Voice gateway ── Gemini Live (speech to speech)
 Browser ──────────┘        │
                            │ tools: search homes, find times, book, follow up
                            ▼
 CRM (Next.js) ── API ── PostgreSQL ── Worker: summaries, callbacks, follow-up calls
```

| Folder | What is in it |
|---|---|
| `services/backend/app/voice` | Phone and browser audio, voice providers, recording |
| `services/backend/app/agent` | What the agent is told |
| `services/backend/app/tools` | What the agent may do, checked before anything is saved |
| `services/backend/app/domain` | The business rules, shared by the agent and the CRM |
| `apps/web` | The CRM and the public enquiry form |
| `deploy`, `render.yaml` | One container for hosting |
| `evals` | Scripts and a score sheet for judging calls |

Each company's data is kept apart by the database itself (row-level security), not only by the code.

## Documents
- [Pitch guide](docs/pitch-guide.md)
- [Hosting](docs/hosting.md) on Render and Neon
- [Conventions and commands](docs/conventions.md), for developers
- [Enquiry callbacks](docs/callbacks.md) and [AI follow-up calls](docs/ai-followups.md): who may be called, and when
- [CRM](docs/crm-completion.md) and [design](docs/design.md)
- [Demo company and guide](docs/demo-pack.md)
- [Voice provider formats](docs/voice-protocols.md)
- [Phase 1 plan](docs/phase-1-plan.md)
