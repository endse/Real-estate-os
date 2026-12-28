# Completing the CRM and connecting the agent

The contract between backend and web for this stage. Look and layout: `docs/design.md`. Code rules: `docs/conventions.md`.
All routes are under `/api`, need a login, and use the existing error shape. "Admin" routes return 403 to sales users.

## 1. Property images
Object `PropertyImage`: `{id, kind: "photo"|"floor_plan", caption: string|null, is_drawing: bool, width, height}`.
Every property (list, single, and a lead's matching properties) gains `images: PropertyImage[]` in display order, and `is_demo: bool`.

| Route | Who | Body and result |
|---|---|---|
| `GET /property-images/{id}?size=thumb\|full` | signed in | the image. `Cache-Control: private, max-age=86400`, `nosniff`, `Content-Disposition: inline` |
| `POST /properties/{id}/images` | admin | multipart: `file`, `kind`, optional `caption` (max 120). 201 with the `PropertyImage` |
| `PATCH /properties/{id}/images` | admin | `{order: [ids]}`, exactly the current ids. Returns the list |
| `DELETE /property-images/{id}` | admin | 204 |

- JPEG, PNG or WebP by content, not name. At most 8 MB and 40 megapixels; at most 10 per property, also under simultaneous uploads.
- Never store the uploaded bytes. Decode, apply orientation, convert to RGB on white, and write new WebP files: `full` (longest side 1600) and `thumb` (longest side 480). No metadata survives. Decode off the event loop, with few at a time.
- Files: `DATA_DIR/property_images/{org}/{property}/{image}-{full|thumb}.webp`. Paths come from ids, never from input. Files are written before the row commits and removed if it fails; on delete, removed after the commit.
- Errors: `too_large` 413, `invalid_image` 422, `too_many_images` 409, unknown id or another organisation's 404.

## 2. Property details
- `POST /properties` (admin): `external_ref`, `name`, `city`, `locality`, `property_type`, `price_inr`, and optional `bhk`, `carpet_area_sqft`, `possession`, `amenities[]`, `purposes[]`. Starts unpublished, available, price unverified. A used reference is 409 `conflict`.
- `PATCH /properties/{id}/details` (admin): the same fields without `external_ref`; only those sent change, null clears optional ones. A different price clears `price_verified_at`; the same price keeps it.
- Same limits as the CSV import, sharing its rules. Both write an audit row.

## 3. Demo properties
- `properties.is_demo boolean NOT NULL DEFAULT false`. The API never sets it.
- `python -m app.cli add-demo-properties --org SLUG` reads `app/demo/properties.json` and `app/demo/images/{external_ref}-{front|plan}.webp`. Adds or refreshes only listings that are demo already, are missing, or are the original sample listings (same reference and same name). Any other listing using a reference is left alone and reported. Never deletes. Published, price verified today. Images are stored through the same code as uploads, with `is_drawing` true; running again does not duplicate them.
- `--unpublish` unpublishes every demo listing instead.
- The JSON uses the CSV field names, with `price_inr`, and lists for `amenities` and `purposes`.

## 4. Staff and passwords
Existing: `GET /users`, `POST /users`, `PATCH /users/{id}` `{active}`.
- `POST /users/{id}/password` (admin) `{password}`: 204. Ends all that user's sessions. Not for yourself (`invalid`).
- `POST /auth/password` (anyone signed in) `{current_password, new_password}`: 204. Wrong current password is 422 `wrong_password`, never 401, and is throttled. Ends the user's other sessions and keeps this one.
- Same password rules as creating a user. Both are audited, without the password.

## 5. Agent settings
- `GET /org-settings` (admin): `{agent_name, visit_minutes, price_fresh_days, lines: [string], browser_calls: bool}`.
- `PATCH /org-settings` (admin): any of `agent_name` (1 to 40 characters, letters, spaces and `.'-` in any script, because it is spoken and goes into the prompt), `visit_minutes` (15 to 240), `price_fresh_days` (1 to 90). Audited. Applies from the next call.

## 6. Calls in progress
- `GET /calls/live` (signed in): `{items: [{id, lead_id, lead_name, direction, is_test, started_at}]}`, oldest first, at most 20, only calls younger than the longest a call may last.
- Every call (list and single) gains `is_test`: true for `telephony_provider` `dev` and `browser`.
- A call left `in_progress` longer than `MAX_CALL_SECONDS` plus 5 minutes lost its gateway. The worker closes it through `finish_call` as `failed`, `end_reason` `lost`. It needs no `OUTBOUND_MODE`, and must never close a call that finished meanwhile.

## 7. Talk to the agent from the CRM
Lets an admin call the agent with the computer's microphone. The call is stored like any other: lead, transcript, summary, recording, visit.
- `POST /browser-calls` (admin) `{phone?: string}`: 201 `{url, token, expires_at}`. `url` is the setting `BROWSER_CALL_URL` (for example `ws://localhost:8090/ws/browser`). Unset: 409 `unavailable`, and `browser_calls` is false. At most 50 per organisation per day in its timezone: 429 `rate_limited`.
- The token is random, stored only as a hash, valid 60 seconds, usable once, and tied to the organisation, user and phone.
- The browser opens `url` with no query, then speaks the same messages as `static/dev_talk.html`, with `start.custom_parameters.bc` = token. The token is never in a URL or a log.
- Gateway `/ws/browser` exists only when `BROWSER_CALL_URL` is set. It requires `Origin` to be in `WEB_ORIGINS` (default `http://localhost:3100`), and a database. Bad, used or expired token: close 1008 `call refused`, always the same reason.
- Organisation comes from the token, never the dialled number. With a phone, the call uses that person's lead as an inbound call would. Without one, it is a call with a hidden number: no lead until the caller gives a number. Never invent a number.
- `telephony_provider` is `browser`, direction inbound, 5 minutes at most.
- When a call ends the web shows a link to it. `GET /browser-calls/{token_id}` is not needed: the first message from the gateway after `start` is `{"event":"call","call_id":"..."}`.

## 8. One command to start everything
`scripts/start.ps1` (Windows PowerShell 5.1): checks Docker, starts Postgres and waits, migrates, then runs API 8100, gateway 8090, worker and web 3100, with logs in `services/backend/var/logs/`. If a port is taken it says which and stops, without touching that program. Ctrl+C stops only what it started, including child processes. It prints the CRM address, never a secret.

## 9. Screens
- **Dashboard and Calls:** a "On a call now" strip while `GET /calls/live` has items: initials, name or "Unknown caller", running time, link. Checked every 5 seconds while the page is visible. When a call leaves the list, calls, dashboard, leads, visits and follow-ups refresh by themselves.
- **Properties:** cards with the front image, price, facts, state badges. A property page `/properties/{id}` with gallery, floor plan, details and, for admins, edit, publish, sold out, verify price, and image upload, order and delete. "Add property" beside "Import CSV". Badge "Demo" and the caption "Drawing" where they apply. No image: a neutral drawn placeholder.
- **Lead page:** matching properties show the small image and link to the property.
- **Talk to the agent:** button on Calls for admins when `browser_calls` is true. A dialog with optional phone, microphone level, running time, Hang up, then "Open this call". Closing the dialog hangs up. Test calls carry a "Test" badge everywhere.
- **Settings:** sections Agent, Callbacks, Enquiry forms, Staff. **Account menu:** Change password.
- Leads, Calls, call page, Visits, Login and the public form are laid out to `docs/design.md`.
