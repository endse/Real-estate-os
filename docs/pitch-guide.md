# Pitch guide

A ten-minute demo: the agent talks to a buyer, and the CRM fills itself in.

## Before the day
- [ ] Exotel: identity check (KYC) done, AgentStream on, credit in the account, and every phone you will ring added as a test number
- [ ] Each person whose phone will ring has agreed to it
- [ ] Gemini and OpenAI accounts have credit
- [ ] One full rehearsal on the same laptop, network and phone

## One hour before
1. Start Docker Desktop, then the tunnel and the app (see [Phone calls](#phone-calls)).
2. Make a clean company and allow its phone calls (see [A clean company](#a-clean-company)).
3. Sign in with the admin login, open the **Demo guide** in the menu, and make one browser call and one phone call.
4. Turn off notifications and sleep mode. Keep the laptop plugged in.
5. Real calls work only inside the calling hours in **Settings → Callbacks** (10:00 to 19:00, Monday to Saturday, unless you change them).

## The ten minutes
| Minutes | Show | Say |
|---|---|---|
| 0–1 | The dashboard | "A buyer enquires at 9 pm and is called at noon the next day. By then they have spoken to three other builders." |
| 1–2 | The enquiry form on a phone. Fill it in with a phone in the room | "They ask for a call and give their consent." |
| 2–5 | The phone rings. Put it on speaker. Ask for a 2 BHK in Noida under ₹90 lakh, interrupt once, book a visit | Nothing. Let them listen. Point at the live call on the dashboard |
| 5–7 | Open the call: recording, transcript, summary. Then the lead and the visit | "Nobody typed any of this." |
| 7–9 | On the lead, add a follow-up: **The AI agent**, two minutes from now, "The home they booked is no longer available. Offer similar ones." | "It rings back, knows why, and suggests other homes." |
| 9–10 | Settings: calling hours, staff, off switch | "It never calls anyone who has not agreed, and one switch stops it." |

Mark the booked home as sold out before the follow-up call, so that it is not offered again.

**A call takes about two minutes.** If time is short, skip the follow-up call and show a finished one.

## Questions you will get
- **Does it say it is an AI?** Yes, in its first sentence, and that the call is recorded.
- **Can it make up a price?** Prices, homes and times come from the database. A visit is saved only after the buyer hears it read back and says yes.
- **How fast does it answer?** About 1.3 seconds in our first real phone call. The target is 0.75.
- **Are these real homes?** No. They are made up, and marked "Demo" and "Drawing" everywhere.
- **What if the buyer wants a person?** The agent sends the team an urgent request and says someone will call. It does not transfer live yet.

## If something goes wrong
| Problem | Do this |
|---|---|
| The phone does not ring | Open the lead. **AI calls** says why: outside hours, no approval, not a test number. Otherwise use **Calls → Talk to the agent** |
| The internet is weak | Use a phone hotspot. Without any internet there are no calls: show a finished one and play its recording |
| "Too many failed logins" | Restart the app, or wait 15 minutes |
| The microphone does not work | Click the icon beside the address bar and allow it. The address must be `localhost` or `https` |
| The agent misheard | Say so and correct it. It is a good moment to show that it reads bookings back |

## A clean company
From `services\backend`, with the app running:

```powershell
uv run python -m app.cli prepare-demo --line <your Exotel number, as +91…>
```

- It makes a new company with made-up homes, leads and calls, and deletes nothing. Run it again whenever you want a fresh one.
- The logins are saved in `services\backend\var\reviewer-logins.txt`. Give the reviewer the **admin** login: only admins can talk to the agent from the browser. The file is replaced each time.
- `--line` moves your phone number to the new company, so people who ring in reach it. Leave it out if nobody will ring in.
- The sample leads have numbers that do not exist, so nobody can be rung by accident.

**To allow phone calls,** record who allowed them, and until when. The command above prints this line with the company's name filled in:

```powershell
uv run python -m app.cli record-approval --org demo-… --caller-id <your Exotel number> --reference "<what was approved>" --approved-by "<name>" --valid-until YYYY-MM-DD
```

Write what is true. For a demo to people in the room, say that it is a demo and that no operator approval exists. Then sign in and turn callbacks on in **Settings → Callbacks**. Each new company needs both steps.

## Phone calls
Exotel must be able to reach the voice server. Until the app is hosted, a temporary tunnel does that. **It makes the voice server reachable from the internet, so close it after the demo.**

1. In one PowerShell window, and leave it open:
   ```powershell
   & "C:\Program Files (x86)\cloudflared\cloudflared.exe" tunnel --url http://127.0.0.1:8090
   ```
2. In another, with the address it printed and the phones that may ring:
   ```powershell
   cd <the repository folder>
   $env:DEV_CLIENT='false'
   $env:OUTBOUND_MODE='test'
   $env:OUTBOUND_TEST_NUMBERS='+91XXXXXXXXXX,+91YYYYYYYYYY'
   $env:EXOTEL_STREAM_URL='wss://<address>.trycloudflare.com/ws/telephony/exotel'
   powershell -ExecutionPolicy Bypass -File scripts\start.ps1
   ```
   In `test` mode only the numbers in that list can be called.
3. Allow the calls for the company you will show: [A clean company](#a-clean-company).

**For people to ring in:** in Exotel's App Bazaar, make a flow with the **Voicebot** applet, then **Hangup**, and give it to your number. The applet's address is `wss://<EXOTEL_WS_USER>:<EXOTEL_WS_PASSWORD>@<address>.trycloudflare.com/ws/telephony/exotel`. It contains a password, so do not show it on the screen. The tunnel's address changes each time you start it.

## What is not done yet
- **Hosting.** Prepared but not tried: [Hosting](hosting.md). Until then it runs on one computer, with a temporary public address for phone calls.
- **Permission to call the public.** Written operator approval, a registered sender and a legal check come first. Until then, only listed test numbers are called.
- **Speed.** Replies take about 1.3 seconds.
- **Live transfer** to a person during a call.
- **Checking the number on the form** with a code by SMS.
- **Hindi with many real speakers and accents** has not been measured, nor has the accuracy of summaries. A transcript can mishear a word that the agent understood.
- **If the voice server stops during a call,** that call's recording and transcript are lost.
