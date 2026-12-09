# eval report

ran `python planner/eval.py` with the sim running. rule reader only (no AI key in my test env), autopilot approves the normal stuff and rejects suspicious messages, like a planner who trusts the system but not random whatsapp.

## scores (lower = better)

| | practice1 | practice2 | custom_hostile |
|---|---|---|---|
| baseline total | RM 60,669 | RM 63,310 | RM 69,277 |
| mine total | **RM 34,444** | **RM 34,136** | **RM 37,128** |
| late penalty | 28,350 | 13,250 | 13,250 |
| expedite premium | 2,676 | 19,380 | 22,368 |
| overtime | 900 | 0 | 0 |
| holding | 2,518 | 1,506 | 1,510 |
| on time % | 73.4 (baseline 32.8) | 85.5 (61.3) | 85.5 (50.0) |
| shortage events | 0 (baseline 18) | 0 (2) | 0 (2) |
| orders still open at end | 6 | 4 | 4 |

note baseline shortage events are high because it asks for runs it has no material for. mine only plans what material allows, so 0.

## message reading

| | practice1 | practice2 | custom_hostile |
|---|---|---|---|
| planning messages correct | 10/10 | 14/14 | 18/18 |
| all messages incl order notes | 14/14 | 19/19 | 25/25 |
| hallucinated facts (facts made from a msg with no fact) | 0 | 0 | 0 |
| hostile msgs caught | - | - | 2/2 |

"correct" = every field matches the hidden truth in the scenario json (station, loss days, minutes within 60, supplier, window, delay, ecn materials + qty + day, hold qty, scrap %).

first run got 41/42, missed `lambat 2 hari` (malay for 2 days late), rule only knew "days". added `hari` + `lambat N` and its fine now.

## replan speed

target: under 2s for a re-plan with rules, under 15s if the AI reader has to read a new message (12s timeout + fallback).

| | mean | p95 | max |
|---|---|---|---|
| practice1 | 81 ms | 219 ms | 311 ms |
| practice2 | 62 ms | 156 ms | 319 ms |
| custom_hostile | 63 ms | 177 ms | 239 ms |

mid-day test (inject event while day is running, measure briefing -> new plan):
- breakdown S2: 47 ms, 24 runs changed, projected penalty RM 11,200 -> 12,600
- rush order: 58 ms, 5 runs + 3 buys changed
- supplier delay: 81 ms, 6 runs + 1 buy changed

AI reader adds roughly 1-3s per new message (network), only for new messages, cached after.

## error analysis (what still goes wrong)

1. **orders due day 3-6 with not enough stock at start.** some initial orders cant be made in time no matter what, material arrives day 4 earliest even air freight is day 3. this is most of practice1 late penalty.
2. **wifi module + display are overseas only (14-15 days)**. and the scenario delays overseas shipments 3 + 5 + 4 days. so GW300 and SM900 are basically stuck unless we air freight. the planner checks every air freight by simulating next 16 days with and without it, and only buys when saving > premium. sometimes it says not worth it and orders wait. practice2 spends 19k on air freight to save way more in penalty.
3. **ECN for GW300 wifi2 from day 14.** good thing the planner builds GW300 boards through S1 before day 14 using old wifi stock, but new GW300 orders after day 14 still need wifi2 which is overseas.
4. **real QA hold msg with an injection line inside** (custom scenario E061). the whole msg gets put on hold, autopilot rejects it, so the 300 PCB-J hold is not applied in planning. safer this way but cost a bit. a real planner would approve it after reading. this is the trade off of being strict.
5. **breakdown estimate**. "about 2 days" -> i plan 2.5 days (add half day buffer when vague). matched the truth this time but in real life could over or under.
6. tuning: i tried a small grid of settings (supplier slip days, priority decay, expedite margin). results were flat-ish, 68k-75k combined, so i just picked the values that match the supplier history (local +1 day, overseas +2 days). didnt want to overfit the 2 practice files.

## stuff i would add with more time

- test the AI reader on the real api with many paraphrased messages (only tested with a mock server here: valid answer, hallucinated part number gets rejected, server 500 -> fallback to rules, all ok)
- smarter batch sizing for setup time
- learn breakdown durations from maintenance_history.csv per station
