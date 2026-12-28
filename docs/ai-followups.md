# AI follow-up calls

A follow-up is something the team owes a lead. Each one is handled by a **person** (the default) or by the **AI**, which rings the customer when it falls due and knows why it is calling. Everything in `docs/callbacks.md` still holds: **anything unknown means no call.**

## Rules
1. The AI may handle a follow-up only if its kind is `callback` and agreement to the call is stored on it: `consent_basis` is `caller_request` (they asked, on a call) or `staff_confirmed` (a named user ticked that the customer agreed), with `consent_at` and, for staff, `consent_by`. The database enforces this with a CHECK.
2. Nothing is queued before `due_at`. Until then the team can change the time, hand it to a person, or complete it, and no call is made.
3. When due, the worker makes a callback from the follow-up. It goes through the same `decide()` and the same `start_attempt` as an enquiry callback: mode, organisation switch, approval, opt-out, test list, Indian number, hours, attempts, concurrency. While a call with the customer is in progress it waits a minute and looks again.
   With `OUTBOUND_MODE=off` the worker makes no callback: each due AI follow-up goes to a person, as when blocked (rule 7).
4. `consented_at` for the check is the follow-up's `consent_at`. So `consent_expired` counts from it, and `already_spoken` means a completed conversation that **started** after it. The call in which they asked started before it and does not count.
5. A due time later than `consent_at` + `consent_days` is refused when it is set (`due_too_late`), as it could never be called.
6. The limit of attempts per customer in 7 days applies in `live` mode only. In `test` and `dev` the numbers are the owner's own, and rehearsing must not use up the demo. The limit per callback applies in every mode. This holds for enquiry callbacks too.
7. One follow-up, one place to look. Whatever happens, the same follow-up carries the result; no second one is made:
   - they spoke: follow-up `done`
   - blocked or unreached: it stays open, `handler` becomes `person`, due now, with a short note of why added to the reason (`_WHY`). The note is removed whenever the follow-up is given to the AI again
   - the team cancels the AI call: it stays open with a person, keeping its time
   - opted out: the existing suppression applies
8. A customer with another active callback: the follow-up waits and is looked at again a minute later. If an enquiry form arrives while a follow-up's callback is queued, the enquiry takes that callback over (`followup_id` cleared, `enquiry_id` set).
9. Completing a follow-up, or handing it to a person, cancels its queued callback. While the call is ringing or in progress it is refused with 409 `call_under_way`.
10. The AI is promised on a call only for a number we did not merely hear: the lead found by caller ID, given by a signed-in user for a browser call, or that we rang. Once the caller gives a different number, callbacks from that call go to a person, including any already arranged in it.
11. Outside a call, a new follow-up reuses an open one only if it has the same handler. Nobody's AI follow-up is taken over by a form or by another request.
12. Asking for a person (`request_human`) and the automatic "asked about a visit but did not book" follow-up always go to a person.

## Database (migration 0007)
- `followups`: `handler` text NOT NULL DEFAULT 'person' (`person`, `ai`), `consent_basis`, `consent_at`, `consent_by` (same-organisation user), `ai_claimed_until`. CHECK: `handler = 'ai'` needs kind `callback`, a basis and a time, and `consent_by` when the basis is `staff_confirmed`.
- `callbacks`: `enquiry_id` becomes nullable; new `followup_id` with an (org_id, id) foreign key, not unique. CHECK: exactly one of the two is set.
- `claim_ai_followup(p_now, p_lease_seconds, p_calls_off)` returns (org_id, followup_id): SECURITY DEFINER, `FOR UPDATE SKIP LOCKED`, fixed search_path, no PUBLIC execute, as for `claim_callback`. It takes open `ai` follow-ups that are due, not leased and without an active callback of their own (with calls off, a callback that is only queued does not count).
- Row-level security and column grants for `app_user`, no wider than needed. Lock order stays customer, lead, callback; a follow-up is locked after its lead.

## API
`Followup` gains:
- `handler`: `"person" | "ai"`
- `ai_call`: null, or `{"callback_id", "status", "reason", "next_attempt_at", "attempts", "call_id"}` for its newest callback (`attempts` is how many have been made) (`status` as in callbacks). An `ai` follow-up that is not due yet has null.

Routes, for any signed-in user:
- `POST /api/followups` also takes `handler` (default `person`) and `customer_agreed` (default false).
- `PATCH /api/followups/{id}` with any of `handler`, `customer_agreed`, `reason`, `due_at` → Followup. Open follow-ups only. Turning `ai` on needs `customer_agreed: true` each time, which renews `consent_at`. Audited.
- `POST /api/followups/{id}/complete` as before, plus rule 9.

Errors: 422 `agreement_needed`; 422 `due_too_late`; 422 `invalid_kind`; 409 `do_not_contact`; 409 `ai_calls_off` (server mode off, or the organisation's switch off or no caller ID); 409 `call_under_way`; 409 `not_open`.

`GET /api/callback-settings` stays admin only, so `GET /api/auth/me` gains `ai_calls: boolean`: whether AI calls can be chosen now.

`Callback` (on a lead) gains `followup_id` and `purpose` (the follow-up's reason), both null for an enquiry. `enquired_at` becomes null for a follow-up.

## On the call
- `CallContext` gains `purpose` (the reason) and `visits` (the lead's booked, upcoming visits: property, spoken time, reference). Both are passed as data, never as instructions.
- New prompts `greeting_followup_v2.md` and `followup_v2.md`, used in place of the two outbound ones when the callback has a follow-up. The agent says who it is, that it is an AI assistant and that the call is recorded, and asks whether it is speaking to the customer by first name (if known) and whether now is a good time. **It gives the purpose only after they confirm who they are.** Someone else may have picked up.
- It then says the purpose in its own words, once, and helps. If a home is no longer available: say so plainly, be sorry once, never offer that home again, look for similar ones with the search tool, and offer a new visit. It cannot cancel or move an existing visit: it says the team will, and records a `confirm_details` follow-up.
- Wrong person, bad time, not interested, voicemail: as in `outbound_v2.md`.
- The tool `create_follow_up` gains `caller_asked_for_call` (true only when the caller themselves asked for or agreed to a call at that time). With kind `callback`, AI calls on, a number as in rule 10 and a due time that is allowed, the follow-up is the AI's, basis `caller_request`. Otherwise it goes to a person, and the call carries on either way. The result says who will call (`"who": "ai" | "team"`), so the agent never promises the wrong thing.

## Screens
- Adding or changing a follow-up: "Who calls?" with **A person** and **The AI agent**. Choosing the AI shows "What should the agent tell them?" (the reason), the time, and a required tick: "The customer agreed to get this call." Without `ai_calls`, the AI choice is disabled with one line saying why.
- Each follow-up says in words who handles it and where it stands: "AI calls at 5:00 pm", "AI calling now", "On the call now", "Trying again at 6:10 pm", or "With your team", with a link to the call once there is one. An open one can be switched between AI and person.
- The dashboard's day line shows AI follow-ups as "AI calls", without the phone button.
- The lead page's callback card is titled "AI calls" and shows the purpose for follow-ups, "Enquired …" for enquiries.
