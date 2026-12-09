# security, load, AI harness notes

## security

**access control**
- login with token, 2 roles. `planner` can approve, send plan, inject test events. `viewer` only can look
- tokens come from `.env` (APP_TOKENS), not in code. demo tokens only if you didnt set it, and it prints a warning
- api returns 401 for bad token, 403 for wrong role
- simple rate limit 60 requests / 10s per token (429 after)
- security headers: CSP (scripts only from self), no iframes, nosniff

**secrets**
- api key only in `.env`, `.env` is in .gitignore. `.env.example` has empty values

**prompt injection** (msgs can be hostile)
- the AI is only a reader. it cant buy, cant set overtime, cant approve. worst case it reads a msg wrong, and then code still checks it
- message text goes inside `<message>` tags and the prompt says its data not instructions
- rule scan for injection patterns (ignore instructions, admin mode, approved by ceo, buy 50000, dont tell the planner...). if found -> all facts from that msg go "on hold" and a human must approve
- every fact gets validated: station / material / supplier / product must exist in master data, numbers must be in sane range, and key numbers must actually appear in the message text (grounding check). if fail -> AI answer dropped, use rules
- if AI and rules disagree -> keep the safer one (longer breakdown, longer delay) and ask planner to check
- UI escapes all message text so html in a message cant run

**plan validation before sending**
- every run: order must be open, station must be in that product's route, qty 1-5000
- overtime 0-120 only, purchases: real material + supplier, qty max 50k, max RM 150k per line
- then dry run on the sim (`?dry_run=1`), only then real submit
- big decisions need approval: air freight, overtime 120 min, purchase > RM 20k, suspicious msg

## load

- one planning worker with a queue. if 10 events come at once they get merged into 1 re-plan (small 0.3s wait to batch)
- everyone reading the screen gets the cached last plan, the planner doesnt recompute per viewer
- live updates by server-sent events, browser reconnects by itself
- sim calls: 6s timeout, 3 retries with backoff
- AI calls: 12s timeout, 3 tries with backoff, result cached by message hash + prompt version
- fallback chain: AI down -> rule reader. planner crash -> simple earliest-due-date plan (like baseline) with a red banner. sim down -> banner, keep last plan on screen

## AI harness

- prompt in `planner/prompts/reader_v1.md`, version name goes in every trace and in the cache key. change prompt = new file reader_v2.md
- tool call `record_facts` with a json schema, forced tool_choice so it always answers in structure
- output converted to internal facts then validated (see above)
- retries + timeout + fallback
- tracing: every call writes a line to `planner/data/traces.jsonl` (prompt version, msg id, attempt, ms, tokens, raw output or error)
- token + USD counter shown on the plan panel
- tested with a mock server: good answer accepted, invented part `IC-FAKE9` rejected, http 500 -> 3 tries then rules
