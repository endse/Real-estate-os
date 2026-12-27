# RealEstate AI OS: Phase 1 (MVP) plan

## Context

**Vision.** AI calls today sound fake, so real estate agents can't win leads with them. We are building a calling agent worth talking to: quick to respond, emotionally natural, able to qualify leads and book visits, with every call's full transcript and summary in the CRM.

**Starting point.** The v1.1 spec is a full platform design, and the repo has no code yet. The spec's P0 list is very large, and voice only starts at its third milestone (M2). The riskiest claim, "it feels real", would be proven late.

**Your decisions**
- Voice first, with enough CRM to show in a pilot.
- Calls: inbound, plus callbacks to people who submitted an enquiry.
- Our own CRM, with no external sync.
- Available: an Exotel account and a pilot builder/broker. **You did not select a registered business entity. Callbacks can't go live without one (see Risks).**

**Phase 1 is successful when** a real lead calls the pilot's number, has a natural Hindi/English conversation, gets matched to real properties and books a visit. Shortly after hang-up, the sales team sees the lead, transcript, summary and booking in the CRM.

## What the research changed

| Finding | Effect on the plan |
|---|---|
| The spec's voice shortlist is out of date. Google calls Gemini 3.8 Live "previous-generation" and recommends `gemini-live-1`. OpenAI now has GPT-Live, which can listen while it speaks. | Test `gpt-live-1.2` first against `gemini-live-1`. |
| In a Hindi benchmark, GPT Live (v1) replied in about 0.18 s and Gemini 3.8 in about 1.4 s. GPT Live handled caller pauses correctly only 62% of the time, against 100% for Gemini. | GPT-Live's main risk is **talking over people who pause**. Tune `speech_eagerness` to low and test for it. |
| That benchmark did not cover Hinglish, 8 kHz phone audio or naturalness. | Only our own phone tests can settle the choice. |
| Neither candidate has a documented emotion setting. Google's current Live models dropped "affective dialog". | Emotion comes from voice choice, persona and prompt, and is **scored by human listeners**. |
| GPT-Live has a Hindi voice (Nira) and accepts 8 kHz G.711 audio. | Phone audio needs a simple format conversion, with no resampling. |
| I found no GPT-Live event that signals an interruption. | Our gateway must detect caller speech and clear Exotel's playback itself. |
| AI outbound calls reportedly need advance declaration by the sender. Enquiry consent reportedly lasts 7 days, and promotional calls use the 140 series. This comes from vendor blogs, because the TRAI PDF was too large to open. | Callbacks are built but **switched off** until the operator confirms in writing. |

**Estimated running cost:** about ₹5–7 per connected minute. That is GPT-Live at $0.05 (about ₹4.50 at an assumed ₹90/$) plus Exotel at roughly ₹0.30–1.50, which is an unofficial figure. The model that runs tools and summaries is extra. One competitor lists ₹6/min plus telephony.

## Scope

**In**
- Voice agent: Hindi, English and Hinglish; interruption handling; AI disclosure; opt-out; request for a human
- Tools: get/update lead, search properties, property details, visit slots, book visit, create follow-up, request human
- CRM: leads, lead detail with timeline, calls with transcript and summary, properties with CSV import, visits, basic dashboard
- Tenant isolation from day one, with two roles: admin and sales
- Call eligibility check, do-not-contact list, outbound kill switch

**Deferred from the spec's P0:** the other five roles, branches, tower/floor unit inventory, compliance centre UI, configurable assignment rules, call recording.
**Deferred from the wider design:** LangGraph, Celery, Redis, WhatsApp, Agent Studio, billing, provider failover, multi-zone hosting.

The table design leaves room for these, so adding them should not need a rewrite.

## Architecture

```
Caller ⇄ Exotel AgentStream ⇄ voice gateway (FastAPI, WebSocket) ⇄ voice model
                                     │ typed tool calls
                                     ▼
Next.js CRM ⇄ API (FastAPI) → domain services → PostgreSQL (row-level security)
                                     ▲
                      worker: summaries, callbacks (Postgres job table)
```

```
apps/web/            Next.js + TypeScript + Tailwind + shadcn/ui
services/backend/    one Python package, three entry points: api, gateway, worker
  app/voice/         exotel.py, providers/{base,gpt_live,gemini_live}.py, session.py, playback.py
  app/tools/         schemas and gateway (auth, tenant, idempotency, audit)
  app/domain/        leads, properties, visits, calls, eligibility
  app/agent/         persona, conversation policy, prompts (versioned files)
  migrations/  tests/
evals/               call scripts, scoring sheet, results
docs/                spec copy, conventions.md, runbook.md
docker-compose.yml   Postgres, api, gateway, worker, web
```

**Key design choices**
- **Our own thin Exotel bridge, not Pipecat.** Its Exotel serializer docs don't cover playback marks, which we need to know what the caller actually heard.
- **Provider interface kept small:** connect, send audio, receive events, send tool result, close, capabilities.
- **Interruptions:** queue only a little audio ahead (about 200 ms). When the caller really speaks, send Exotel `clear`. Short sounds such as "haan" or "hmm" must not cut the agent off.
- **The backend decides, not the model.** Tenant comes from the dialled number. Prices, availability and slots come only from tools. A visit is "booked" only after the database commits, and a database constraint prevents double-booking.
- **Slow lookups are covered naturally** ("ek second, main check karti hoon") instead of silence.
- **Python 3.13 pinned.** The machine has 3.15, which some audio and database packages may not support yet.

**How we make it feel real**
- One consistent persona, with Hindi grammar matching the voice's gender
- Short turns, one question at a time, and natural acknowledgements
- Tone guidance per situation: excited first-time buyer, hesitant, annoyed, price-shocked, busy
- Real estate vocabulary: lakh/crore, BHK, carpet area, possession, local place names
- Numbers, dates and phone numbers repeated back
- It says at the start that it is an AI assistant and never claims to be human. The goal is a call people *want* to continue, not deception.

## Milestones

Each one ends in something you can try. The gate must pass before the next starts.

**M1: Prove the voice (make-or-break)**
- Repo setup, `docs/conventions.md`, Exotel bridge, both provider adapters, persona v1, latency logging, and a stub tool with sample properties.
- Run the same 20 scripted calls on both models over a real phone line. Include pauses, interruptions, language switches, noise and an angry caller.
- 5 or more native Hindi speakers score recordings blind. These are consenting test callers only.
- **Gate:** naturalness averages at least 4/5; reply delay is P50 ≤ 750 ms and P95 ≤ 1.8 s; playback stops within 400 ms (P95); the agent talks over a pause in fewer than 1 in 10 cases. Pick the winner.
- **If neither passes:** test a chained pipeline with an expressive Hindi voice (Cartesia Sonic is the first candidate) before building further.

**M2: Data foundation and business tools**
- Tables, row-level security, login, two roles and audit log.
- Leads with phone normalisation and duplicate detection, property CSV import, matching (hard filters, then ranking with reasons), visit slots and booking.
- Connect the real tools to the voice agent.
- **Gate:** a phone call qualifies a lead and books a visit; cross-tenant and concurrent-booking tests pass; the agent never invents a property.

**M3: Pilot CRM**
- After each call: full transcript by speaker with timestamps, summary, extracted requirements (unknown stays blank), interest level, objections and next step.
- Screens: dashboard, leads, lead detail, calls, properties, visits.
- **Gate:** summary appears within 60 s of hang-up; at least 90% of extracted fields are correct on the test calls; a salesperson can use it without help.

**M4: Enquiry callbacks and human handoff**
- Enquiry form/API creates a lead, runs the eligibility check, then queues a callback within 60 s.
- The check covers enquiry proof and age, do-not-contact, calling hours, retry limit and operator approval. Unknown means no call.
- Live transfer if Exotel supports it on this account; otherwise an urgent callback task. The agent never claims a transfer that didn't happen.
- **Gate:** no call is possible without a stored approval, and an opt-out cancels queued calls. Tested against your own team's numbers only.

**M5: Pilot**
- Deploy to one AWS Mumbai server with TLS, backups, alerts, kill switch and a short runbook.
- Load the pilot's real properties. Start with inbound calls, then add callbacks once approved.
- **Gate:** 30+ real phone calls across several carriers and 100 reviewed conversations, with no unauthorised calls and no cross-tenant access.
- **Report:** calls completed, leads qualified, visits booked, early hang-ups, cost per qualified lead.

**Timing.** My coding should take under an hour per milestone, including tests and fixes. The calendar will be set by Exotel setup, test callers, pilot data and operator approval, which I can't estimate.

**How the work runs.** Per `CLAUDE.md`: I settle designs and grade; one builder at a time writes the code; the runner handles full test suites. Voice tuning in M1 stays with me.

## What I need from you

| Needed | For |
|---|---|
| OpenAI and Google AI API keys with billing on, placed in `.env` (never in chat) | M1 |
| Exotel credentials, a number, and AgentStream confirmed as enabled | M1 |
| 5+ native Hindi speakers for test calls and scoring | M1 |
| Pilot's property list, visit hours and sales team contacts | M2 |
| Registered business (yours or the pilot's) as sender, plus written operator confirmation | M4 go-live |
| Legal check on AI calling, transcript notice and data sent to overseas model providers | M5 |

**Start the Exotel and operator conversations now.** They run alongside M1–M3.

## Main risks

- **The voice isn't good enough over a phone line.** M1 tests this before anything else is built.
- **No registered entity.** Callbacks stay off, and the pilot can still run on inbound calls. The pilot company may be able to act as the sender; the operator must confirm.
- **Network delay.** I found no India region information for GPT-Live. M1 measures delay end to end from India.
- **The agent hears its own echo on the line.** Tested in M1, with echo filtering added if needed.
- **Outdated property data.** Every price shows when it was last verified, and stale ones are spoken as unconfirmed.

## Verification

- **Automated:** `pytest` for eligibility, matching, booking conflicts, tenant isolation, webhook replay and tool validation; a simulated Exotel client that replays audio, interruptions and disconnects; Playwright for the main CRM flow.
- **Real calls:** the 20-script set is re-run after every model or prompt change, and scores are saved in `evals/`.
- **End-to-end check:** call the number, switch languages mid-sentence, interrupt, ask for a property that doesn't exist, book a visit and hang up. Then confirm the lead, transcript, summary and visit in the CRM.

## First step after approval

Create the repo skeleton, copy the spec into `docs/`, write `docs/conventions.md`, then build the M1 bridge against a simulated Exotel client. This part needs no credentials.

## Sources

- OpenAI: [GPT-Live 1.2](https://developers.openai.com/api/docs/models/gpt-live-1.2), [Realtime guide](https://developers.openai.com/api/docs/guides/realtime)
- Google: [Live capabilities](https://aistudio.google.com/docs/live-api/capabilities), [Gemini Live 1](https://aistudio.google.com/docs/models/gemini-live-1), [pricing](https://aistudio.google.com/docs/pricing)
- Benchmarks: [IndicFDB](https://arxiv.org/html/2609.31967v1) (preprint; some authors also built tested systems, though not GPT Live or Gemini), [hindi-voice-bench](https://github.com/Sanyam35/hindi-voice-bench)
- Telephony: [Exotel protocol](https://developer.exotel.com/docs/agentstream/websocket-protocol), [Pipecat Exotel serializer](https://docs.pipecat.ai/api-reference/server/services/serializers/exotel), [Exotel rates, unofficial](https://edesy.in/blog/exotel-ai-voice-agent-setup-guide-2026)
- TRAI rules, vendor blogs: [Mantis](https://mantisai.in/resources/trai-cold-calling-rules), [AutoInterviewAI](https://www.autointerviewai.com/blog/trai-ai-calls-a2p-rules-fully-in-force-december-2026)
- Competitor pricing: [Edesy](https://edesy.in/ai-voice-agent/use-cases/real-estate/in/hindi)
