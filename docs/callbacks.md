# Enquiry callbacks (M4)

A person sends an enquiry form and asks to be called. The AI agent calls them back. **Anything unknown means no call.**

A callback can also come from a follow-up given to the AI (`docs/ai-followups.md`). Everything here applies to both; that file says what differs.

## The guarantees
1. No call without a stored, unexpired, unrevoked approval for that caller ID. `callback_attempts.approval_id` is NOT NULL, and only the owner role (command line) can insert approvals.
2. Off by default, twice: `OUTBOUND_MODE=off` for the server and `callback_settings.enabled = false` per organisation.
3. An opt-out cancels everything queued for that customer, in the same transaction.
4. The full check runs when the enquiry arrives **and** again in the transaction that creates each attempt.
5. One attempt is dialled at most once. If we cannot tell whether a dial worked, it counts as used and is never repeated straight away.
6. A lead is never lost: when the AI will not call, a person gets a `callback` follow-up (unless the customer opted out). For a callback made from a follow-up, that same follow-up goes back to a person; no second one is made.

## Modes (`OUTBOUND_MODE`)
| Mode | Effect |
|---|---|
| `off` (default) | No calls. Enquiries are saved and become follow-ups. A due AI follow-up goes back to a person. |
| `dev` | No phone network. The attempt "rings" until it is answered from the dev phone page. |
| `test` | Real calls, only to numbers in `OUTBOUND_TEST_NUMBERS` (comma separated). An empty list means no calls. |
| `live` | Real calls to anyone the check allows. |

Other settings: `EXOTEL_ACCOUNT_SID`, `EXOTEL_API_KEY`, `EXOTEL_API_TOKEN`, `EXOTEL_API_HOST` (default `api.in.exotel.com`), `EXOTEL_STREAM_URL` (the public `wss://` address of `/ws/telephony/exotel`, without credentials). In `test` and `live`, a missing one stops the worker at start with a clear message naming it.

## Tables (migration 0004, row-level security on all)
- **enquiry_forms**: `key` (random, public, unique), `org_id`, `name`, `consent_text`, `active`. The consent text cannot be changed after creation; make a new form instead.
- **enquiries**: org, form, lead, `consent_text` (copied, as shown), `page_url`, `message`, `submitted_at`. Append-only: this is the proof.
- **callback_settings** (one per org): `enabled` false, `caller_id` null, `opens` 10:00, `closes` 19:00 (database check: within 09:00 to 21:00), `weekdays` `{0,1,2,3,4,5}` (0 is Monday), `consent_days` 7 (1 to 7), `max_attempts` 3 (1 to 3), `max_concurrent` 2 (1 to 10).
- **callback_approvals**: org, `caller_id`, `kind` (`operator` or `dev`), `reference`, `approved_by`, `valid_from`, `valid_until`, `revoked_at`. The app role may read, and may set `revoked_at` only.
- **callbacks**: org, lead, customer, enquiry (unique) or follow-up (migration 0007; exactly one of the two), `status`, `reason`, `next_attempt_at`, timestamps. At most one active (`queued`, `dialing`, `in_call`) per customer, by a partial unique index.
- **callback_attempts**: org, callback, approval, `token_hash` (unique), `token_expires_at`, `token_used_at`, `status`, `provider_call_id`, `call_id`, timestamps.

Callback `status`: `queued`, `dialing`, `in_call`, `done`, `blocked`, `cancelled`, `unreached`. The last four are final.
Attempt `status`: `dialing`, `answered`, `completed`, `busy`, `no_answer`, `failed`, `unknown`.

## The check (`app/domain/callbacks.py`)
Pure decision over loaded facts: `call`, `wait until T`, or `block with reason`. In this order:

| Reason | When |
|---|---|
| `mode_off` | mode is `off` |
| `not_enabled` | organisation switch is off, or no caller ID |
| `no_approval` | no approval for this caller ID that is valid now; `dev` approvals count only in `dev` mode, and `operator` ones never count there |
| `no_consent` | no enquiry record with consent, or no agreement stored on the follow-up |
| `do_not_contact` | customer opted out |
| `not_test_number` | mode `test` and the number is not listed |
| `foreign_number` | the number is not an Indian (+91) mobile or landline |
| `consent_expired` | the enquiry, or the follow-up's agreement, is older than `consent_days` |
| `lead_closed` | lead is converted, lost or do-not-contact |
| `already_spoken` | a completed call with this customer since the enquiry in which they spoke; for a follow-up, one that started after they agreed |
| `attempts_used` | `max_attempts` reached for this callback (every mode), or, in `live` mode only, for this customer in the last 7 days across callbacks |
| wait | outside calling hours: until they open. If that is after consent ends: `consent_expired` |
| wait | a call with this customer is in progress: 1 minute. A call whose gateway died is closed by the worker, so the wait ends |
| wait | `max_concurrent` attempts already active for the organisation: 15 s |

Hours are in the organisation's timezone. Blocking is final: approval arriving later does not start old calls.

## Flow
1. `POST /api/public/enquiries/{key}` saves the enquiry, opens the lead (source `web`), and creates the callback as `queued` or `blocked`.
2. The worker claims due callbacks (every 2 s, `FOR UPDATE SKIP LOCKED`), locks the customer row, runs the check, inserts the attempt and commits. Only then does it dial.
3. The dialler (`app/voice/dialler.py`) posts to `https://{host}/v1/Accounts/{sid}/Calls/connect.json`, HTTP Basic (API key, token), form fields `From` = customer, `CallerId`, `StreamUrl`, `StreamType=bidirectional`, `TimeLimit`. The stream URL carries the one-time token: `...?cb=<token>`, plus Basic credentials from `EXOTEL_WS_USER`/`EXOTEL_WS_PASSWORD` in the URL. Exotel allows 3 parameters, 256 characters of query and 600 characters in all. The call id is `Call.Sid`.
   - A clear refusal (4xx): attempt `failed`. A timeout, 5xx or unreadable answer: `unknown`. Never retried within the attempt.
4. The gateway sees `cb` in `start.custom_parameters`, redeems it once (hash lookup, unexpired, unused, customer not opted out), and opens the call with `direction = outbound`, the callback's organisation and lead. It never uses the from/to numbers for this: Exotel does not document what they hold on outbound calls. A bad token closes the socket. It is never treated as an inbound call.
5. When the call is saved with caller words, the callback is `done`. If they opted out in the call, `cancelled`.
6. The worker asks Exotel for the result of attempts still open (`GET /v1/Accounts/{sid}/Calls/{callSid}.json`, every 15 s). We do not accept status callbacks: Exotel documents no signature for them. An attempt with no answer after its token expires (3 minutes) is closed as `no_answer`.
7. `busy`, `no_answer`, `failed`, `unknown`, or answered without a word: try again after 1 hour, then 4 hours. When attempts run out: `unreached`, and a person gets a follow-up.

When an AI follow-up falls due, the worker makes its callback (`claim_ai_followup`, migration 0007) and step 2 takes it from there. If the customer already has an active callback, it waits a minute. An enquiry that arrives while a follow-up's callback is queued takes that callback over. The follow-up is then marked as in `docs/ai-followups.md`, rule 7.

Never log the token, the stream URL, credentials or full numbers.

## Voice
Outbound calls use `greeting_outbound_v2.md`, and `live_v2.md` with a short outbound section (follow-up calls use the `followup` prompts instead). The agent says who it is, that it is an AI assistant, that the call is recorded and that it is calling about an enquiry, then asks if this is a good time. The number was typed into a form and may be wrong, so it does not repeat any stored detail until the person confirms they enquired. Wrong number or "I never enquired": apologise, call `stop_contact`, end. Bad time: offer a time, `create_follow_up`, end.

## API contract
Errors are `{"error": {"code", "message"}}`. Every non-GET needs `X-Requested-With: realestate-os`.

**Public, no login.** Same answer whether or not the number is known or opted out.
- `GET /api/public/enquiry-forms/{key}` → `{"org_name", "consent_text"}`; 404 if unknown or inactive.
- `POST /api/public/enquiries/{key}` with `{"name", "phone", "message"?, "city"?, "bhk"?, "budget_max_inr"?, "consent": true, "page_url"?, "website"?}` → 202 `{"received": true}`. `consent` must be true (422). `website` is a hidden trap field: when filled, answer 202 and save nothing. Limits per process: 5 per 10 minutes per address, 60 per hour per form → 429 `rate_limited`.

**Signed in**
- `GET /api/leads/{id}/callbacks` → `{"items": [Callback]}`, newest first. Callback: `{"id", "status", "reason", "enquired_at", "next_attempt_at", "attempts": [{"status", "started_at", "call_id"}], "followup_id", "purpose"}`. For a follow-up, `enquired_at` is null and `purpose` is its reason; for an enquiry, `followup_id` and `purpose` are null.
- `POST /api/callbacks/{id}/cancel` → Callback. Only while `queued`; otherwise 409 `not_open`.

**Admin only**
- `GET /api/callback-settings` → `{"mode", "enabled", "caller_id", "opens": "10:00", "closes": "19:00", "weekdays", "consent_days", "max_attempts", "max_concurrent", "approval": null | {"kind", "reference", "approved_by", "valid_from", "valid_until"}, "forms": [{"key", "name", "consent_text", "active"}]}`. `approval` is the one valid now for this caller ID and mode.
- `PATCH /api/callback-settings` with any of `enabled`, `opens`, `closes`, `weekdays`, `max_attempts`. Turning `enabled` off cancels nothing by itself, but every queued callback is then blocked at its check. Audited.
- `POST /api/enquiry-forms` with `{"name", "consent_text"}` → form. `PATCH /api/enquiry-forms/{key}` with `{"active"}`. Audited.

**Command line (owner role)**
- `uv run python -m app.cli record-approval --org SLUG --caller-id NUMBER --reference TEXT --approved-by TEXT --valid-until DATE [--kind operator|dev]`: stores the approval and sets the organisation's caller ID.

## Handing a call to a person
`request_human` stays an urgent follow-up, due now, and the agent says the team will call. It never claims a transfer. Live transfer waits for Exotel to confirm, for this account, how its Connect applet asks us for the number to dial. Their public pages do not say.

## Still open before live use
- Written operator approval, a registered sender, and a legal check of the consent wording, calling hours and 7-day limit. These defaults are cautious guesses from unofficial sources, not legal advice.
- Anyone can type someone else's number into a form. The limits above reduce the harm. Confirming the number by OTP is the real fix, and needs an SMS sender.
