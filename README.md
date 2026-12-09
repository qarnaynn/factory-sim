# Capstone 3 - Kenari planning desk

## what problem this solves (short version)

Kenari Electronics makes PCB stuff on 6 stations. The problem is the plan they make in the morning is already wrong by the afternoon. machine breaks, supplier late, engineering change part (ECN), customer push rush order. and most of that info only comes as whatsapp / email text, not clean data.

so this project is a planning desk that:
- reads those messages and turns them into facts (which station, how long, which supplier, which day)
- re-plans production for tomorrow + decides what material to buy
- explains why in normal words, and asks the planner for approval on the risky stuff (air freight, overtime, weird messages)

full brief from lecturer is here -> [docs/problem_statement.md](docs/problem_statement.md)

## result

tested on the 2 practice scenarios + 1 scenario i made myself (with prompt injection msgs + malay msgs). lower cost is better.

| scenario | baseline | mine | on time |
|---|---|---|---|
| practice1 | RM 60,669 | RM 34,444 | 32.8% -> 73.4% |
| practice2 | RM 63,310 | RM 34,136 | 61.3% -> 85.5% |
| custom_hostile | RM 69,277 | RM 37,128 | 50.0% -> 85.5% |

so around 43-46% cheaper than baseline. message reading got 42/42 correct on planning messages. replan takes ~60-80ms avg (around 0.3s worst case) without AI, target is under 2s.

details in [docs/eval_report.md](docs/eval_report.md)

## how to run

need python 3.11+

```
pip install -r requirements.txt
cp .env.example .env      # put your api key if you want the AI reader, optional
```

terminal 1 (the simulator from lecturer):
```
cd app
ALLOW_RESET=1 python server.py
```

terminal 2 (my planner):
```
cd planner
python app.py
```

open http://localhost:8100 and login with token `planner-demo` (or `viewer-demo` for read only). change the tokens in .env before showing anyone.

if no LLM_API_KEY it just uses the rule reader. still works, thats the fallback.

docker also can: `docker compose up --build` (sim on 8090, planner on 8100)

## run the evaluation

with the simulator running:
```
cd planner
python eval.py
```
it runs baseline vs mine on all scenarios and saves docs/eval_results.json

## files

- `app/` `scenarios/` `history/` `baseline_client.py` - from instructor, didnt touch the sim
- `scenarios/custom_hostile.json` - my own test scenario
- `planner/brain.py` - the planner (scheduling, purchasing, overtime, explanations)
- `planner/reader.py` - reads the messages (rules + AI, plus the checking)
- `planner/llm.py` - AI call stuff (retry, timeout, tracing, token cost)
- `planner/prompts/reader_v1.md` - the prompt, versioned
- `planner/desk.py` - keeps facts, approvals, validates plan before sending
- `planner/app.py` - web app + login + queue
- `planner/static/` - the screens
- `planner/eval.py` - evaluation
- `docs/` - problem statement, eval report, security notes, cost, and the explanation pdf

