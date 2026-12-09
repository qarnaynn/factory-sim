import hashlib
import json
import os
import time
import urllib.request

PROMPT_VERSION = "reader_v1"
HERE = os.path.dirname(__file__)
TRACE = os.path.join(HERE, "data", "traces.jsonl")
PRICE = {"in": float(os.getenv("LLM_PRICE_IN", "0.10")), "out": float(os.getenv("LLM_PRICE_OUT", "0.50"))}
cache = {}
stats = dict(calls=0, fails=0, tokens_in=0, tokens_out=0, usd=0.0)

TOOL = {"type": "function", "function": {"name": "record_facts", "description": "Record the planning facts found in the message", "parameters": {
    "type": "object", "required": ["facts", "suspicious"], "properties": {
        "suspicious": {"type": "boolean"},
        "facts": {"type": "array", "items": {"type": "object", "required": ["type"], "properties": {
            "type": {"type": "string", "enum": ["breakdown", "supplier_delay", "bom_change", "quality_hold", "yield_drop", "order_note", "info"]},
            "station": {"type": "string"}, "start_day": {"type": "integer"}, "days": {"type": "number"}, "fraction_lost": {"type": "number"},
            "past": {"type": "boolean"}, "hours_lost": {"type": "number"}, "vague": {"type": "boolean"},
            "supplier": {"type": "string"}, "arr_from": {"type": "integer"}, "arr_to": {"type": "integer"}, "delay_days": {"type": "integer"},
            "product": {"type": ["string", "null"]}, "remove": {"type": "string"}, "add": {"type": "string"}, "qty_per_unit": {"type": "number"},
            "effective_day": {"type": "integer"}, "ecn": {"type": "string"},
            "material": {"type": "string"}, "qty": {"type": "integer"}, "day": {"type": "integer"},
            "scrap": {"type": "number"}, "day_list": {"type": "array", "items": {"type": "integer"}},
            "orders": {"type": "array", "items": {"type": "string"}}}}}}}}}


def enabled():
    return bool(os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY")) and os.getenv("LLM_OFF") != "1"


def prompt(today, M, cal):
    p = open(os.path.join(HERE, "prompts", PROMPT_VERSION + ".md")).read()
    return p.format(today=today, calendar=json.dumps(cal), stations=", ".join(f"{k} {v['name']}" for k, v in M["stations"].items()),
                    products=", ".join(M["products"]), materials=", ".join(M["materials"]), suppliers=", ".join(M["suppliers"]))


def trace(row):
    os.makedirs(os.path.dirname(TRACE), exist_ok=True)
    with open(TRACE, "a") as f:
        f.write(json.dumps(row) + "\n")


def call(messages):
    url = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
    body = dict(model=os.getenv("LLM_MODEL", "gpt-6-luna"), messages=messages, tools=[TOOL], tool_choice={"type": "function", "function": {"name": "record_facts"}}, temperature=0)
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "Authorization": "Bearer " + (os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY"))})
    with urllib.request.urlopen(req, timeout=float(os.getenv("LLM_TIMEOUT", "12"))) as r:
        return json.load(r)


def to_facts(raw, today, M):
    out = []
    for f in raw:
        t = f.get("type")
        if t == "breakdown":
            st = f.get("station")
            base = M["stations"].get(st, {}).get("capacity_min_per_day", 480)
            if f.get("past"):
                out.append(dict(type=t, station=st, loss=[[f.get("start_day", today - 1), round(min(base, f.get("hours_lost", 8) * 60))]], est_days=0, status="past", vague=bool(f.get("vague"))))
                continue
            frac = max(0.0, min(1.0, f.get("fraction_lost", 1.0)))
            n = f.get("days", 1) or 1
            loss, d, left = [], f.get("start_day", today), n
            while left > 1e-9:
                part = min(1.0, left)
                loss.append([d, round(base * frac * part)])
                d += 1
                left -= part
            out.append(dict(type=t, station=st, loss=loss, est_days=n, status="degraded" if frac < 1 else "down", vague=bool(f.get("vague"))))
        elif t == "supplier_delay":
            out.append(dict(type=t, supplier=f.get("supplier"), arr_from=f.get("arr_from", today), arr_to=min(f.get("arr_to", 99), 99), delay_days=f.get("delay_days", 0)))
        elif t == "bom_change":
            p, rem = f.get("product"), f.get("remove")
            st = next((l["station"] for l in M["products"].get(p, {}).get("bom", []) if l["material"] == rem), None)
            q = f.get("qty_per_unit", 1)
            out.append(dict(type=t, ecn=f.get("ecn"), product=p, effective_day=f.get("effective_day", today), remove=rem, add=f.get("add"), add_qty=int(q) if q == int(q) else q, station=st))
        elif t == "quality_hold":
            out.append(dict(type=t, material=f.get("material"), qty=f.get("qty", 0), day=f.get("day", today)))
        elif t == "yield_drop":
            out.append(dict(type=t, station=f.get("station"), product=f.get("product"), scrap=f.get("scrap", 0), days=f.get("day_list") or [today]))
        elif t == "order_note":
            out.append(dict(type=t, orders=f.get("orders", [])))
        else:
            out.append(dict(type="info"))
    return out


def extract(msg, today, M, cal):
    h = hashlib.sha256(f"{PROMPT_VERSION}|{today}|{msg['text']}".encode()).hexdigest()[:16]
    if h in cache:
        return cache[h]
    sys_p = prompt(today, M, cal)
    user = f"Message from {msg.get('from_', '?')} via {msg.get('channel', '?')} on day {msg.get('day', today)}:\n<message>\n{msg['text'][:2000]}\n</message>"
    err = None
    for attempt in range(3):
        t0 = time.time()
        try:
            r = call([{"role": "system", "content": sys_p}, {"role": "user", "content": user}])
            u = r.get("usage", {})
            stats["calls"] += 1
            stats["tokens_in"] += u.get("prompt_tokens", 0)
            stats["tokens_out"] += u.get("completion_tokens", 0)
            stats["usd"] += u.get("prompt_tokens", 0) / 1e6 * PRICE["in"] + u.get("completion_tokens", 0) / 1e6 * PRICE["out"]
            args = json.loads(r["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"])
            res = dict(ok=True, facts=to_facts(args.get("facts", []), today, M), suspicious=bool(args.get("suspicious")))
            trace(dict(ts=time.time(), prompt=PROMPT_VERSION, msg=msg["id"], attempt=attempt, ms=round((time.time() - t0) * 1000), usage=u, out=args))
            cache[h] = res
            return res
        except Exception as e:
            err = str(e)[:200]
            stats["fails"] += 1
            trace(dict(ts=time.time(), prompt=PROMPT_VERSION, msg=msg["id"], attempt=attempt, ms=round((time.time() - t0) * 1000), error=err))
            time.sleep(0.5 * (2 ** attempt))
    return dict(ok=False, error=err)
