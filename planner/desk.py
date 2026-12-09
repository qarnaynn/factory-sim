import csv
import json
import os
import time
from collections import defaultdict

import brain
import reader

ROOT = os.path.join(os.path.dirname(__file__), "..")
BIG_BUY = 20000
OT_FLAG = 120


def load_history():
    rate = defaultdict(float)
    rows = list(csv.DictReader(open(os.path.join(ROOT, "history", "orders_history.csv"))))
    span = max(1, -min(int(r["order_day"]) for r in rows) + 1)
    for r in rows:
        rate[r["product"]] += int(r["qty"]) / span
    slip = defaultdict(list)
    for r in csv.DictReader(open(os.path.join(ROOT, "history", "supplier_history.csv"))):
        slip[r["supplier"]].append(int(r["actual_lead_days"]) - int(r["promised_lead_days"]))
    down = defaultdict(float)
    for r in csv.DictReader(open(os.path.join(ROOT, "history", "maintenance_history.csv"))):
        down[r["station"]] += float(r["downtime_hours"])
    return dict(rate=dict(rate), slip={k: sorted(v) for k, v in slip.items()}, downtime=dict(down))


class Desk:
    def __init__(self, M, use_llm=True):
        self.M = M
        self.hist = load_history()
        self.use_llm = use_llm
        self.reset()

    def reset(self):
        self.facts, self.readings, self.seen = [], [], set()
        self.approvals, self.bans = {}, set()
        self.plan, self.view, self.prev = None, None, None
        self.day, self.version, self.changes_since = 0, 0, []
        self.log = []

    def save(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        keep = dict(facts=self.facts, seen=sorted(self.seen), approvals=self.approvals, day=self.day,
                    readings=[dict(r, msg=dict(r["msg"])) for r in self.readings[-80:]])
        with open(path + ".tmp", "w") as f:
            json.dump(keep, f)
        os.replace(path + ".tmp", path)

    def load(self, path, today):
        if not os.path.exists(path):
            return
        d = json.load(open(path))
        if d.get("day", 0) > today:
            return
        self.facts, self.seen, self.approvals, self.readings = d["facts"], set(d["seen"]), d["approvals"], d["readings"]
        self.day = d["day"]

    def ingest(self, b):
        if b["day"] < self.day:
            self.reset()
        new = []
        for m in b["inbox"]:
            k = f"{m['day']}:{m['id']}:{m['text'][:40]}"
            if k in self.seen:
                continue
            self.seen.add(k)
            t0 = time.time()
            r = reader.read(dict(m, from_=m.get("from_")), b["day"], self.M, self.M.get("calendar", {}), b["last_day"], self.use_llm)
            r["ms"] = round((time.time() - t0) * 1000)
            r["day"] = b["day"]
            self.readings.append(r)
            self.facts += r["facts"]
            new.append(r)
            if r["suspicious"]:
                self.ask(f"msg:{m['id']}", "Suspicious message", f"Message {m['id']} from {m.get('from_')} {' and '.join(r['suspicious'][:2])}. Nothing from it is used until you approve.", "reject")
            for f in r["facts"]:
                if f.get("conf") == "low" and f["type"] not in ("info", "order_note"):
                    self.ask(f"chk:{m['id']}", "Please check message reading", f"Not sure about: \"{m['text'][:120]}\" -> read as: {f['summary']}. Using it for now.", "approve")
                if r["note"]:
                    self.ask(f"chk:{m['id']}", "Please check message reading", f"{r['note']}: {f['summary']}", "approve")
        self.changes_since += new
        return new

    def ask(self, id_, title, text, default="approve"):
        if id_ not in self.approvals:
            self.approvals[id_] = dict(id=id_, title=title, text=text, status="pending", default=default, day=self.day)

    def decide(self, id_, yes):
        a = self.approvals.get(id_)
        if not a:
            return False
        a["status"] = "approved" if yes else "rejected"
        kind, rest = id_.split(":", 1)
        if kind == "msg":
            for f in self.facts:
                if f["msg_id"] == rest:
                    f["state"] = "active" if yes else "rejected"
        if kind in ("exp", "ot", "buy") and not yes:
            self.bans.add(f"{kind}:{rest.split(':')[0]}")
        return True

    def replan(self, b, reason="new day"):
        if b["day"] != self.day:
            self.bans = set()
            self.approvals = {k: v for k, v in self.approvals.items() if v["status"] == "pending" and k.startswith("msg:")}
            self.day = b["day"]
        t0 = time.time()
        try:
            plan, view = brain.plan(self.M, b, self.facts, self.hist, self.bans)
            view["fallback"] = False
        except Exception as e:
            plan = brain.fallback_plan(self.M, b)
            view = dict(day=b["day"], fallback=True, error=str(e)[:200], explain=["Planner failed, using simple earliest-due-date fallback plan. " + str(e)[:120]],
                        orders=[], stations=[], materials=[], runs=[], ot={}, buys=[], later=[], late_orders=[], proj_cost=None, days=[])
        plan, errs = validate(plan, b, self.M)
        view["validation"] = errs
        view["ms_total"] = round((time.time() - t0) * 1000)
        for x in view.get("buys", []):
            val = x["qty"] * self.M["materials"][x["material"]]["unit_cost"]
            if x["expedite"]:
                self.ask(f"exp:{x['material']}:{b['day']}", "Expedite purchase", f"Air-freight {x['qty']} {x['material']} (premium RM {x['premium']:.0f}). Without it {x['material']} runs out on day {x['need_day']}. Projected saving RM {x.get('saving', 0):.0f}.")
            elif val > BIG_BUY:
                self.ask(f"buy:{x['material']}:{b['day']}", "Large purchase", f"{x['qty']} {x['material']} from {x['supplier']} worth about RM {val:,.0f}.")
        for st, v in view.get("ot", {}).items():
            if v >= OT_FLAG:
                self.ask(f"ot:{st}:{b['day']}", "Overtime", f"{v} min overtime on {st} (RM {v * 3:.0f}).")
        for o in view.get("orders", []):
            if o["risk"] == "risk":
                self.ask(f"late:{o['id']}", "Order at risk", f"{o['id']} ({o['product']}) due day {o['due']} projected {('day ' + str(o['fin'])) if o['fin'] else 'beyond window'}. Tell the customer? Reason: {o['why'] or 'capacity'}.", "approve")
        if self.view and self.view.get("day") == b["day"]:
            self.prev = self.view
        elif self.view:
            self.prev = None
        fresh = {id(r) for r in self.changes_since}
        view["changes"] = [dict(msg=r["msg"], facts=r["facts"], suspicious=r["suspicious"], source=r["source"], note=r["note"], ms=r["ms"], new=id(r) in fresh)
                           for r in reversed(self.readings) if r.get("day") == b["day"]]
        view["diff"] = diff(self.prev, view)
        view["reason"] = reason
        self.changes_since = []
        self.plan, self.view = plan, view
        self.version += 1
        self.log.append(dict(day=b["day"], reason=reason, ms=view["ms_total"], ts=time.time()))
        return plan, view

    def final_plan(self):
        p = dict(self.plan)
        rej = {a["id"].split(":")[1] for a in self.approvals.values() if a["status"] == "rejected" and a["id"].startswith("exp:")}
        p["purchases"] = [x for x in p["purchases"] if not (x["expedite"] and x["material"] in rej)]
        rot = {a["id"].split(":")[1] for a in self.approvals.values() if a["status"] == "rejected" and a["id"].startswith("ot:")}
        p["overtime"] = {k: v for k, v in p["overtime"].items() if k not in rot}
        return p

    def blocking(self):
        return [a for a in self.approvals.values() if a["status"] == "pending" and a["id"].split(":")[0] in ("exp", "msg", "buy", "ot")]

    def autopilot(self):
        for a in list(self.approvals.values()):
            if a["status"] == "pending":
                self.decide(a["id"], a["default"] == "approve")


def validate(plan, b, M):
    errs = []
    live = {o["id"]: o for o in b["orders"]}
    runs = []
    for r in plan.get("runs", []):
        o = live.get(r.get("order"))
        if not o or r.get("station") not in M["products"][o["product"]]["routing_min_per_unit"] or not isinstance(r.get("qty"), int) or not (0 < r["qty"] <= 5000):
            errs.append(f"dropped run {r}")
            continue
        runs.append(r)
    ot = {}
    for s, v in plan.get("overtime", {}).items():
        if s in M["stations"] and isinstance(v, int) and 0 < v <= M["overtime"]["max_min_per_station_per_day"]:
            ot[s] = v
        else:
            errs.append(f"dropped overtime {s}={v}")
    buys = []
    for p in plan.get("purchases", []):
        mat = M["materials"].get(p.get("material"))
        if not mat or p.get("supplier") not in [o["supplier"] for o in mat["supplier_options"]] or not (0 < p.get("qty", 0) <= 50000) or p["qty"] * mat["unit_cost"] > 150000:
            errs.append(f"dropped purchase {p}")
            continue
        buys.append(p)
    return dict(day=b["day"], runs=runs, overtime=ot, purchases=buys), errs


def diff(a, b):
    if not a or not b.get("orders"):
        return None
    ra = {(r["order"], r["station"]): r["qty"] for r in a.get("runs", [])}
    rb = {(r["order"], r["station"]): r["qty"] for r in b.get("runs", [])}
    runs = []
    for k in sorted(set(ra) | set(rb), key=lambda k: (k[1], k[0])):
        if ra.get(k, 0) != rb.get(k, 0):
            runs.append(dict(order=k[0], station=k[1], before=ra.get(k, 0), after=rb.get(k, 0)))
    ba = {(x["material"], x["expedite"]): x["qty"] for x in a.get("buys", [])}
    bb = {(x["material"], x["expedite"]): x["qty"] for x in b.get("buys", [])}
    buys = [dict(material=k[0], expedite=k[1], before=ba.get(k, 0), after=bb.get(k, 0)) for k in sorted(set(ba) | set(bb)) if ba.get(k, 0) != bb.get(k, 0)]
    fa = {o["id"]: o["fin"] for o in a.get("orders", [])}
    fins = [dict(order=o["id"], before=fa.get(o["id"]), after=o["fin"], due=o["due"]) for o in b["orders"] if o["id"] in fa and fa[o["id"]] != o["fin"]]
    ot = {s: (a.get("ot", {}).get(s, 0), b.get("ot", {}).get(s, 0)) for s in brain.ST if a.get("ot", {}).get(s, 0) != b.get("ot", {}).get(s, 0)}
    return dict(runs=runs, buys=buys, finish=fins, ot=ot, cost=(a.get("proj_cost"), b.get("proj_cost")),
                late=(len(a.get("late_orders", [])), len(b.get("late_orders", []))))
