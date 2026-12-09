# cost estimate (AI tokens)

model: gpt-6-luna (OpenAI). price i used: USD 0.10 per 1M input tokens, USD 0.50 per 1M output (checked Dec 2026, please recheck before presenting, prices change). can swap to any openai-compatible api with LLM_BASE_URL + LLM_MODEL.

only the message reader uses AI. the planning itself is normal python, so 0 token cost.

## per message
- system prompt ~660 tokens + tool schema ~350 + message ~80-150 = about **1,150 input tokens**
- output (the json facts) about **100 tokens**
- cost = 1150 x 0.10/1M + 100 x 0.50/1M = **~USD 0.00017** per message
- worst case 3 retries = ~USD 0.0005

## per day / scenario / month

| | messages | USD | RM (x4.2) |
|---|---|---|---|
| 1 practice day (avg) | ~1 | 0.00017 | 0.0007 |
| 1 practice scenario (25 days) | 14-25 | ~0.004 | ~0.02 |
| production day (guess 40 msgs/day) | 40 | 0.007 | 0.03 |
| production month (22 working days) | 880 | ~0.15 | ~0.6 |
| busy month x10 + all retries | 8,800 | ~4.4 | ~18 |

exchange rate 4.2 is just rough.

basically the AI cost is nothing compared to one day of late penalty (RM 150-1500 per order). cache also helps, same message never gets sent twice.

if we wanted the AI to also write the explanations it would add maybe 2-3k tokens per re-plan, still under RM 10/month. but i chose code-generated explanations so the numbers cant be hallucinated.
