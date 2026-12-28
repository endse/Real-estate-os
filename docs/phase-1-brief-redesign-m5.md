# Brief: CRM redesign, then M5 preparation

Agreed 27 December 2026. Look changed on 28 December 2026: the first design (architect's drawing) was rejected, and "Day line" was chosen from three pictures.

**Goal:** a CRM that a builder remembers after one demo and salespeople find quick to use, plus a system rehearsed and ready to deploy. Done when every screen has the new design, all tests pass, and a backup restore and the off switch have both been shown to work locally.

**In scope**
- New look and new layouts for every CRM screen, plus the login and the public form
- Property images with admin upload, and a demo property list with drawings
- Server setup, backups, restore, alerts, off switch and runbook, rehearsed locally

**Out of scope**
- Paid servers, public addresses and calls to real buyers
- Per-builder themes, dark mode and Nira's voice in the wording

## Decisions
| Decision | Reason |
|---|---|
| Day line style: today as a timeline, coral and warm pink, plum text, rounded cards with soft shadows (`docs/design.md`) | User's choice from three pictures: modern and lively, with "what to do now" on top |
| Neutral wording | A visual brand was chosen over the agent as a teammate |
| "RealEstate OS" inside (name kept in one place), the builder's name on the public form | Customers give consent to the builder |
| Phone and computer designed equally | User's choice |
| Drawn fronts and floor plans for demo homes | Cannot be mistaken for real homes |
| Admin upload of property images | The pilot builder will need it for real photos |

## Assumptions and open questions
- **Demo data:** about 24 made-up properties in Noida, Gurugram and Greater Noida, clearly marked as demo.
- **Images:** JPEG, PNG or WebP. Location details hidden in uploaded photos are removed.
- **Pilot:** invited testers only until the builder's real list is loaded.
- **Ready:** domain name, Exotel with AgentStream.
- **Still needed from the user:** an AWS account, written operator approval, a registered sender, a legal check of the consent wording.
- **Exotel test:** a real phone call needs a public address. Ask before opening one.

## Steps
1. **Style and two screens:** dashboard and lead page. Web tests, phone and computer screenshots. **Stop for the user's review.**
2. **Property images:** storage, upload, permissions. Tests include rejected files and access from another organisation.
3. **Demo properties and drawings,** added to Demo Realty. Existing data is not deleted.
4. **Remaining screens:** leads, calls, call detail, properties, visits, settings, login, public form. All web tests rerun.
5. **M5 rehearsal:** the full system in containers, a restored backup, a triggered alert, the off switch. **Stop before anything paid or public.**
