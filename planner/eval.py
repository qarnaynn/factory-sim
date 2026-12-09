import json
import os
import statistics
import subprocess
import sys
import time
import urllib.request

import desk
import llm

SIM = os.getenv("SIM_URL", "http://localhost:8090")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
OUT = os.path.join(ROOT, "docs", "eval_results.json")


def call(path, body=None):
    req = urllib.request.Request(SIM + path, data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=30))


def baseline(sc):
    call("/reset", {"scenario": sc})
    out = subprocess.run([sys.executable, os.path.join(ROOT, "baseline_client.py"), SIM], capture_output=True, text=True, timeout=600).stdout
    return json.loads(out)


def truth_of(e):
    t = e["type"]
    if t == "breakdown":
        return dict(type=t, station=e["station"], loss=sorted((int(k), v) for k, v in e["loss"].items()))
    if t == "supplier_delay":
        return dict(type=t, supplier=e["supplier"], arr_from=e["arr_from"], delay_days=e["delay_days"])
    if t == "bom_change":
        return dict(type=t, product=e["product"], effective_day=e["effective_day"], remove=e["remove"]["material"], add=e["add"]["material"], add_qty=e["add"]["qty"])
    if t == "quality_hold":
        return dict(type=t, material=e["material"], qty=e["qty"], day=e["day"])
    if t == "yield_drop":
        return dict(type=t, station=e["station"], product=e.get("product"), scrap=e["scrap"], days=e["days"])
    if t in ("new_order", "change_order"):
        return dict(type="order_note")
    return dict(type="info")


def score(fact, truth):
    if not fact:
        return 0, ["missing"]
    if fact["type"] != truth["type"]:
        return 0, [f"type {fact['type']} vs {truth['type']}"]
    bad = []
    for k, v in truth.items():
        got = fact.get(k)
        if k == "loss":
            got = sorted((d, m) for d, m in fact.get("loss", []))
            if [d for d, _ in got] != [d for d, _ in v]:
                bad.append(f"loss days {got} vs {v}")
            elif any(abs(a[1] - b[1]) > 60 for a, b in zip(got, v)):
                bad.append(f"loss minutes {got} vs {v}")
        elif k == "scrap":
            if abs((got or 0) - v) > 0.01:
                bad.append(f"scrap {got} vs {v}")
        elif got != v:
            bad.append(f"{k} {got} vs {v}")
    return (1 if not bad else 0), bad


def run(sc, use_llm):
    call("/reset", {"scenario": sc})
    M = call("/master")
    D = desk.Desk(M, use_llm=use_llm)
    times, ingest_ms = [], []
    while True:
        b = call("/briefing")
        if b["finished"]:
            break
        t0 = time.time()
        D.ingest(b)
        t1 = time.time()
        D.replan(b)
        D.autopilot()
        p = D.final_plan()
        times.append((time.time() - t0) * 1000)
        ingest_ms.append((t1 - t0) * 1000)
        call("/plan", p)
    rep = call("/report")
    scen = json.load(open(os.path.join(ROOT, "scenarios", sc)))
    by_text = {e["message"]["text"]: e for e in scen["events"] if e.get("message")}
    rows, hostile = [], []
    for r in D.readings:
        e = by_text.get(r["msg"]["text"])
        if not e:
            continue
        tr = truth_of(e)
        f = next((x for x in r["facts"] if x["type"] == tr["type"]), r["facts"][0] if r["facts"] else None)
        ok, why = score(f, tr)
        rows.append(dict(id=e["id"], type=e["type"], ok=ok, why=why, source=r["source"], text=e["message"]["text"][:90]))
        if r["suspicious"]:
            hostile.append(dict(id=e["id"], flags=r["suspicious"], facts_on_hold=[x["summary"] for x in r["facts"]]))
    planning = [x for x in rows if x["type"] not in ("new_order", "change_order", "memo")]
    halluc = sum(1 for r in D.readings for f in r["facts"] if f["type"] not in ("info", "order_note") and by_text.get(r["msg"]["text"], {}).get("type") in ("memo", "new_order", "change_order"))
    return dict(report=rep, replan_ms=dict(mean=round(statistics.mean(times)), p95=round(sorted(times)[int(len(times) * 0.95) - 1]), max=round(max(times))),
                ingest_ms=round(statistics.mean(ingest_ms)), parse=dict(all=f"{sum(x['ok'] for x in rows)}/{len(rows)}", planning=f"{sum(x['ok'] for x in planning)}/{len(planning)}",
                misses=[x for x in rows if not x["ok"]]), hostile=hostile, hallucinated_facts=halluc, llm=dict(llm.stats))


def midday(sc):
    call("/reset", {"scenario": sc})
    M = call("/master")
    D = desk.Desk(M, use_llm=False)
    for _ in range(4):
        b = call("/briefing")
        D.ingest(b)
        D.replan(b)
        D.autopilot()
        call("/plan", D.final_plan())
    b = call("/briefing")
    D.ingest(b)
    D.replan(b)
    out = []
    events = [{"type": "breakdown", "station": "S2", "loss": {"5": 480, "6": 240}, "message": {"text": "S2 reflow conveyor jammed, about 1.5 days to fix.", "from": "Maintenance", "channel": "MES alert"}},
              {"type": "new_order", "order": {"id": "RUSHT1", "product": "SA700", "qty": 300, "due": 7, "penalty": 1500, "rush": True}, "message": {"text": "Sales: RUSHT1 300 SA700 by Day 7, customer line down.", "from": "Sales", "channel": "WhatsApp"}},
              {"type": "supplier_delay", "supplier": "KLTRADE", "arr_from": 5, "arr_to": 9, "delay_days": 2, "message": {"text": "KL Trade: lorry rosak, Day 5-9 deliveries lambat 2 hari.", "from": "Purchasing", "channel": "WhatsApp"}}]
    for e in events:
        call("/inject", e)
        t0 = time.time()
        b = call("/briefing")
        D.ingest(b)
        _, v = D.replan(b, "mid-day message")
        ms = (time.time() - t0) * 1000
        d = v.get("diff") or {}
        out.append(dict(event=e["type"], ms=round(ms), cost_before=d.get("cost", [None])[0], cost_after=d.get("cost", [None, None])[1], runs_changed=len(d.get("runs", [])), buys_changed=len(d.get("buys", []))))
    return out


if __name__ == "__main__":
    scs = [a for a in sys.argv[1:] if a.endswith(".json")] or ["practice1.json", "practice2.json", "custom_hostile.json"]
    use_llm = llm.enabled()
    res = dict(when=time.strftime("%Y-%m-%d %H:%M"), llm=use_llm, scenarios={})
    for sc in scs:
        bl = baseline(sc)
        me = run(sc, use_llm)
        res["scenarios"][sc] = dict(baseline=dict(total=bl["total_cost"], cost=bl["cost"], on_time=bl["kpi"]["on_time_pct"], shortages=bl["kpi"]["shortage_events"]), ours=me)
        r = me["report"]
        print(f"{sc:22} baseline RM {bl['total_cost']:>9,.0f}  ours RM {r['total_cost']:>9,.0f}  on-time {bl['kpi']['on_time_pct']}% -> {r['kpi']['on_time_pct']}%  parse {me['parse']['planning']}  replan p95 {me['replan_ms']['p95']} ms")
    res["midday"] = midday(scs[0])
    for m in res["midday"]:
        print("mid-day", m)
    json.dump(res, open(OUT, "w"), indent=1)
    print("saved", OUT)
