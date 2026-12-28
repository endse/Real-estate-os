# Demo company and guide

One command makes a clean demo company that a reviewer can sign in to. It is safe to hand over: it holds no real person's details, and its sample leads cannot be rung.

## The command
`uv run python -m app.cli prepare-demo [--line +91…]` (owner role, like the other commands)

- Makes a **new** company each time, and deletes nothing. Slug `demo-YYYYMMDD-HHMMSS` (Indian time), name "Daydream Homes", agent "Nira", `is_demo` true. One transaction: a failed run leaves nothing half made. Pictures follow the rules of `add-demo-properties`.
- Adds the demo listings with pictures, prices confirmed today, visit hours, an admin and a salesperson who takes visits, one enquiry form ("Website"), and the samples below.
- `--line` gives the company a phone line. If another company has it, the line moves, and the output says from which. Without `--line` no line is touched.
- Writes the logins to `reviewer-logins.txt` in `DATA_DIR` (`var` by default, ignored by git), replacing the file, and prints **where they are, never the passwords**. The file holds the address (the first of `WEB_ORIGINS`), both logins and the company's slug. Emails are unique for each run and end in `@demo.example`.
- Callbacks stay off and no approval is made. The output ends with the exact `record-approval` command to run next, for a person to fill in truthfully.

## Samples
- Six leads at different stages, with Indian names, one of them written in Hindi. Phone numbers are `+91 00000 000NN`: no such number exists, so neither a person nor the AI can ring a stranger. The callback check must refuse them in every mode.
- Six finished calls over the last six days, at least two of them today, incoming and outgoing. Each has a believable transcript (Hindi, Hinglish and English), a finished summary with hot, warm or cold, and no recording. One outgoing call is a follow-up: the booked home is no longer available, and the agent offers similar ones.
- Two upcoming visits, one past visit that was attended, and two follow-ups for a person, one of them overdue. **No open follow-up belongs to the AI**, so nothing dials by itself.
- Homes, prices and times in the transcripts and summaries match the listings and visits exactly. The agent says it is an AI and that the call is recorded, as it does in real calls.
- Every time is relative to the moment of the run, and none that should be past is in the future. No summary is left pending, so no model is paid to read samples.
- Sample calls have `telephony_provider = 'sample'`, `voice_provider = 'sample'` and `voice_model = 'sample'`. They claim no measurements: `metrics` and `usage` are null.

## Database (migration 0008)
`organizations.is_demo boolean NOT NULL DEFAULT false`. The app's role can read it and cannot change it.

## API
- `GET /api/auth/me` and the login response gain `demo: boolean`.
- Every call object (list, detail, a lead's calls, dashboard) gains `sample: boolean`.
- `GET /api/demo-guide`, any signed-in user: `{"enquiry_key": string | null, "call_id": string | null}`. `call_id` is the sample call with the most to show. 404 `not_found` if the company is not a demo.

## Screens
- **Demo guide** at `/guide`, only when `me.demo`. It is a link beside the account button on a computer, and in the account menu on every size. Without `demo` the page shows the normal "not found" message.
- It says in one line what the product does, then gives five steps, each with one button:
  1. **Talk to the agent.** Opens the browser call. Needs a microphone. "Ask for a 2 BHK in Noida under ₹90 lakh. Interrupt it. Book a visit."
  2. **See what it wrote down.** The newest real call once there is one, otherwise the sample call.
  3. **Get a call on your phone.** Opens the public form in a new tab. Without `ai_calls`, the step says phone calls are switched off on this system and has no button. With it: "It rings only phones the host has added to the test list."
  4. **Ask it to call back.** Goes to the lead of the newest real call, to add a follow-up for the AI agent. Same condition as step 3. Without a real call it says to do step 1 or 3 first, because sample numbers cannot be rung.
  5. **Look at the team's side.** The dashboard, visits and properties.
- It ends with "What is real here": the homes, sample leads and sample calls are made up; calls you make yourself are real, recorded, and seen by everyone with a login to this company.
- A sample call carries the badge **Sample** wherever calls are listed and on its own page. Its page says "Sample conversation, written for this demo. There is no recording." in place of the player.
- In a demo company, the dashboard has one line under its heading: "Demo company with sample data", with a link to the guide.
