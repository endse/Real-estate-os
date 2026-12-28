# CRM design: the day line

The CRM opens on the salesperson's day: who is late, what is next, and when. It should feel warm and lively, with soft depth and rounded shapes. People use it all day, often on a phone outdoors, so contrast and speed come before decoration.

## Colour
| Token | Value | Use |
|---|---|---|
| `ink` | `#3b1233` | text, the current tab, the "now" marker |
| `sub` | `#775069` | secondary text |
| `paper` | `#fff5f0` | page background |
| `sheet` | `#ffffff` | cards, inputs, dialogs |
| `blush` | `#fff7f4` | rows and tiles inside a card |
| `coral` | `#ff7d68` | the main action of a view, always with `ink` text |
| `coral-soft` | `#ffe6e2` | second action, with `ink` text |
| `rose` | `#e8475f` | time passed on the day line, its dots, the trend line |
| `accent` | `#b3234b` | links, focus rings, the current item in the phone bar |

- **Day panel** ground: `linear-gradient(105deg, #ffd9cf, #ffdbe6 55%, #fbe0f4)`. Used for the day panel and the lead header only.
- **Lead stages**, light to dark, already checked for visible steps: `#ff9d8c #f27a74 #dc5a68 #b93f61 #8f2b57 #5f1c47`.
- **Overdue, danger, do-not-contact:** `#b3121d`, white text when filled. Nothing else uses this red.
- **Interest:** Hot `#ffe1d6`/`#8a2500`, Warm `#fff0c2`/`#6b4700`, Cold `#dfeafd`/`#1d4380`. Always with the word.
- **Initials** (ground/text), picked by a stable hash of the lead id: `#ffb199/#4a1408 #f7a8c4/#4a0f2c #d9b8f2/#3a1458 #ffd08a/#4a2c00 #c9c3f5/#231a5c #ffdca0/#4a2c00`.
- The Tailwind `stone` scale is redefined as plum-tinted neutrals, so existing classes follow. Text contrast at least 4.5:1, borders of inputs at least 3:1. No meaning by colour alone.

## Type
Self-hosted from npm, never requested from a font server.
- **Bricolage Grotesque** (variable): page titles, section headings, large numbers.
- **Figtree** (variable): everything else. **Mukta** (400, 600, 700) for Hindi in both.
- Text 15px. Page title 27px, 32px from `md`. Section headings 18px. Large numbers 38px. Small text 13px, never below 12px. Sentence case everywhere.

## Shape and depth
- Cards: radius 24px, no border, shadow `0 1px 2px #3b12330d, 0 10px 30px #b0405014`. Tiles inside a card: radius 18px on `blush`, no shadow.
- Buttons and badges are pills; inputs have a 12px radius. Dialogs look like cards.
- Page gaps 22px, 16px on phones.

## Mark
A plum rounded square holding a coral house, with three sound bars as its windows. Logo and favicon.

## Shell
- From `md`: a top row with mark, product name over builder's name, then rounded tabs (Dashboard, Leads, Calls, Properties, Visits, and Settings for admins), then the user's initials, which open a small menu with their name and Sign out. The current tab is filled with `ink`. Tabs must not wrap or overflow at 768px: tighten them, and hide the product name there if needed.
- Below `md`: mark, names and the initials menu on top (the menu also holds Settings for admins), and a fixed white bottom bar with five icon-and-label items, at least 48px high and clear of the home indicator. Content never hides behind it.
- The product name lives in `src/lib/brand.ts`. The public form never shows it.

## Dashboard
Title is the date in the organisation's timezone, then one line: "2 visits and 2 follow-ups. 1 is overdue." It counts today's remaining visits, plus follow-ups that are overdue or due today.

Order on all sizes: day panel, trend and stages, follow-ups and upcoming visits, recent calls.

### Day panel
**Late card.** The oldest overdue follow-up: Overdue label, when it was due, initials, name (links to the lead), what they want, the reason, then Call, Book visit and Complete. When there are more: "3 more overdue", linking to the follow-ups section. With nothing overdue there is no late card and the line takes the full width.

**Day line** (horizontal from `xl`, vertical below):
- Runs from 9 am to 7 pm, widened to whole hours when now or any item falls outside. Labels thin out when it gets longer.
- Passed time is `rose`, the rest white. A plum marker shows the time now and moves every minute.
- Above the line: initials for today's calls at their times, each linking to its call. The API gives the newest five; if today has more, "+4 earlier" at the start. The vertical version leaves calls out, because they are listed below.
- On the line: a dot at the true time of each remaining visit and each follow-up due later today.
- Below the line: a card for each, with initials, name, time, kind, place or reason, and one action (Call, or Open visit, which goes to the lead). Cards never overlap: they start at their dot, are pushed apart in time order, stay inside the panel, and a thin line joins each to its dot.
- Horizontal shows at most four cards. With more, three cards and "2 more today", linking to the section below. Vertical shows the first four, then the same link.
- Nothing left today: "Nothing else planned today."

**Do not contact.** Call and Book visit appear only once the lead is loaded and is not marked do-not-contact. Until then, and for do-not-contact leads, the action is "Open lead".

### Trend
Three choices at the top: Calls, New leads, Visits booked, each with its 7-day total and "4 today". The chosen one is drawn as a filled curve over seven days. The curve never rises above or dips below the real values between days. Peak and today are labelled; hover, focus or tap shows any day. A visually hidden table holds the same numbers.

### Stages
"Where your leads are": six stages left to right as a flowing band whose thickness is the count, with number and name under each. Zero is a thin line. Below `md`, six horizontal bars. Each stage links to its filtered list. Lost and Do not contact are plain links under it.

### Lists
Follow-ups (with open and overdue counts, and Complete), upcoming visits, and recent calls as tiles with initials, time, length, interest and summary.

## Lead page
The first screen answers: who is this, what do they want, what happened last, what do I do now.
- **Header** on the day-panel ground: large initials, name, status, phone, and one line of what they want ("2 BHK in Noida, up to ₹90 lakh"). **Call** (main) and **Book visit**. On phones these two sit in a fixed bar just above the bottom bar. With do-not-contact set, neither is shown.
- **Main column:** AI callback, follow-ups, calls (the newest open, with summary, next step and interest; older ones as rows), site visits, matching properties.
- **Side column** (22rem from `lg`, after the main column on phones): what they want, status and owner, timeline.
- "What they want" lists known fields, then "Still to find out: locality, purpose, timeline".

## Writing and motion
Neutral, short and exact. Buttons say what happens. Empty sections say what will appear there. No invented targets or scores.
Motion: colour changes 120ms; on first load the curve and bands may draw in once, within 400ms. None with reduced motion.
Long names wrap between words; a single word longer than its space is set smaller before it is broken.
