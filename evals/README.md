# M1 voice test

**Question:** does a call with this agent feel real enough that people want to keep talking, over an actual phone line? This also picks the provider.

## Running it
1. Every tester agrees to be recorded, and their number goes in `RECORD_TEST_NUMBERS`.
2. Each script in `scripts.md` is called once per provider (`VOICE_PROVIDER`), so 40 calls. Alternate which provider goes first.
3. Testers act the situation in their own words. They must not read lines aloud, except where a line is in quotes.
4. Use real mobiles on at least two networks. Do 4 or more calls somewhere noisy.
5. Rename recordings to random IDs and keep the key private. Listeners must not know which provider they hear.
6. At least 5 native Hindi speakers score each recording in a copy of `scoring.csv`. Nobody scores a call they made.

## Scores (1 to 5)
| Column | 1 | 3 | 5 |
|---|---|---|---|
| natural | Clearly a machine | Fine, slightly stiff | Like talking to a good salesperson |
| emotion | Flat or wrong for the moment | Sometimes fits | Tone fits the moment throughout |
| language | Bookish, wrong or odd accent | Understandable | How people here really speak |
| listening | Talks over or ignores me | Mostly follows | Lets me finish and answers what I meant |
| continue | I would hang up | I would stay if I had to | I would happily continue |

`hung_up_at_s`: when you would have hung up, blank if never. `talked_over`: times the agent spoke over a pause. `wrong_facts`: anything said that is not in the sample listings.

## Gate
| Measure | Pass | Source |
|---|---|---|
| natural, average | at least 4.0 | listeners |
| Reply delay | P50 up to 750 ms, P95 up to 1800 ms | call log |
| Playback stop after caller speaks | P95 up to 400 ms | call log |
| Talks over a pause | under 1 in 10 pauses | listeners |
| Invented property facts | 0 | listeners, checked against the tool log |

The call log measures delay inside our gateway. It leaves out the phone network, so time at least 5 recordings made on the tester's phone by hand and report the difference.

If both providers pass, choose the higher `natural`, then `listening`. If neither passes, follow the fallback in `docs/phase-1-plan.md`.
