import math
import time
from collections import Counter, defaultdict

ST = ["S1", "S2", "S3", "S4", "S5", "S6"]
SLIP = {"KLTRADE": 1, "PACIFIC-ASIA": 2}
OT_STEP = [120, 60]
H_RUN = 10
H_MRP = 18
EXP_F = 1.0
PRIO_K = 4.0
FC = 0.8


class Ctx:
    def __init__(self, M, facts, b, history=None, bans=()):
        self.M = M
        self.facts = [f for f in facts if f.get("state", "active") == "active"]
        self.today = b["day"]
        self.last = b["last_day"]
        self.bans = set(bans)
        self.rate = (history or {}).get("rate", {})
        self._bom = {}
        self._cap = {}
        self._scrap = {}

    def route(self, p):
        return list(self.M["products"][p]["routing_min_per_unit"])

    def ct(self, p, s):
        return self.M["products"][p]["routing_min_per_unit"][s]

    def setup(self, s):
        return self.M["stations"][s]["setup_min"]

    def base(self, s):
        return self.M["stations"][s]["capacity_min_per_day"]

    def bom(self, p, d):
        k = (p, d)
        if k not in self._bom:
            lines = [(l["material"], l["qty"], l["station"]) for l in self.M["products"][p]["bom"]]
            for f in sorted([f for f in self.facts if f["type"] == "bom_change" and f["product"] == p], key=lambda f: f["effective_day"]):
                if d >= f["effective_day"]:
                    lines = [l for l in lines if l[0] != f["remove"]]
                    lines.append((f["add"], f["add_qty"], f["station"]))
            self._bom[k] = lines
        return self._bom[k]

    def loss(self, s, d):
        return sum(m for f in self.facts if f["type"] == "breakdown" and f["station"] == s for dd, m in f["loss"] if dd == d)

    def cap(self, s, d):
        k = (s, d)
        if k not in self._cap:
            self._cap[k] = max(0, self.base(s) - self.loss(s, d))
        return self._cap[k]

    def scrap(self, s, p, d):
        k = (s, p, d)
        if k not in self._scrap:
            v = 0.01 if s == "S5" else 0.005
            for f in self.facts:
                if f["type"] == "yield_drop" and f["station"] == s and d in f["days"] and f.get("product") in (None, p):
                    v = max(v, f["scrap"])
            self._scrap[k] = v
        return self._scrap[k]

    def opts(self, m):
        return self.M["materials"][m]["supplier_options"]


def real_arrival(po, facts, today, expect=False):
    a = po["promised_arrival"]
    hit = False
    for f in sorted([f for f in facts if f["type"] == "supplier_delay" and f.get("state", "active") == "active"], key=lambda f: f["day_seen"]):
        if f["supplier"] == po["supplier"] and po["ordered_day"] < f["day_seen"] and f["arr_from"] <= a <= f["arr_to"]:
            a += f["delay_days"]
            hit = True
    if expect and not hit and a > today:
        a += SLIP.get(po["supplier"], 0)
    return a if a >= today else today + 1


def round_buy(ctx, m, sup, qty):
    o = [x for x in ctx.opts(m) if x["supplier"] == sup][0]
    qty = max(qty, o["moq"])
    return int(math.ceil(qty / o["order_multiple"]) * o["order_multiple"])


def make_state(ctx, b, buys=()):
    orders = {o["id"]: dict(id=o["id"], product=o["product"], qty=o["qty"], due=o["due"], pen=o["penalty_per_day"], rush=o.get("rush", False),
                            done=dict(o["wip"]), fin=None, why=Counter()) for o in b["orders"]}
    stock = dict(b["stock"])
    rec = defaultdict(list)
    for f in ctx.facts:
        if f["type"] == "quality_hold":
            if f["day"] == ctx.today:
                stock[f["material"]] = max(0, stock.get(f["material"], 0) - f["qty"])
            elif f["day"] > ctx.today:
                rec[f["day"]].append((f["material"], -f["qty"]))
    for po in b["purchase_orders"]:
        rec[real_arrival(po, ctx.facts, ctx.today, True)].append((po["material"], po["qty"]))
    for pu in buys:
        rec[pu["arrival"] + (0 if pu["expedite"] else SLIP.get(pu["supplier"], 0))].append((pu["material"], pu["qty"]))
    return dict(orders=orders, stock=stock, rec=rec, last=dict(b["last_product_on_station"]))


def start_target(ctx, o, d):
    p = o["product"]
    r = ctx.route(p)
    y = [1 - ctx.scrap(s, p, d) for s in r]
    exp = o["done"][r[-1]]
    for i in range(len(r) - 1):
        exp += (o["done"][r[i]] - o["done"][r[i + 1]]) * math.prod(y[i + 1:])
    need = o["qty"] - exp
    if need <= 0:
        return o["done"][r[0]]
    return min(o["done"][r[0]] + math.ceil(need / math.prod(y)) + 1, math.ceil(o["qty"] * 1.15))


def prio(ctx, o, d):
    r = ctx.route(o["product"])
    rem = [s for s in r if o["done"][s] < o["qty"]]
    work = sum(ctx.ct(o["product"], s) * (o["qty"] - o["done"][s]) for s in rem)
    slack = o["due"] - d - 0.6 * len(rem)
    return (-(o["pen"] / max(work, 30)) * math.exp(-max(0.0, slack) / PRIO_K), o["due"], o["id"])


def run_day(ctx, S, d, ot, free=False, cons=None):
    for m, q in S["rec"].pop(d, []):
        S["stock"][m] = max(0, S["stock"].get(m, 0) + q)
    live = [o for o in S["orders"].values() if o["fin"] is None]
    pr = sorted(live, key=lambda o: prio(ctx, o, d))
    runs, used = [], {}
    for st in ST:
        total = ctx.cap(st, d) + ot.get(st, 0)
        left = total
        lst = S["last"].get(st)
        seen, chunk = set(), []
        for o in pr:
            p = o["product"]
            r = ctx.route(p)
            if st not in r:
                continue
            i = r.index(st)
            av = start_target(ctx, o, d) - o["done"][st] if i == 0 else o["done"][r[i - 1]] - o["done"][st]
            if av <= 0:
                continue
            setup = 0 if (p in seen or p == lst) else ctx.setup(st)
            ct = ctx.ct(p, st)
            capq = int((left - setup) // ct) if left > setup else 0
            lines = [l for l in ctx.bom(p, d) if l[2] == st]
            matq, short = 10 ** 9, None
            if not free:
                for m, q, _ in lines:
                    k = int(S["stock"].get(m, 0) // q)
                    if k < matq:
                        matq, short = k, m
            q = min(av, capq, matq)
            if q < av:
                o["why"][f"capacity at {st}" if capq <= matq else f"material {short}"] += 1
            if q <= 0:
                continue
            left -= setup + q * ct
            seen.add(p)
            for m, qq, _ in lines:
                S["stock"][m] = S["stock"].get(m, 0) - qq * q
                if cons is not None:
                    cons[m][d] += qq * q
            o["done"][st] += int(round(q * (1 - ctx.scrap(st, p, d))))
            chunk.append(dict(order=o["id"], station=st, qty=q, product=p))
        prods = list(dict.fromkeys(([lst] if lst in {c["product"] for c in chunk} else []) + [c["product"] for c in chunk]))
        chunk.sort(key=lambda c: prods.index(c["product"]))
        if chunk:
            S["last"][st] = chunk[-1]["product"]
        runs += chunk
        used[st] = (round(total - left, 1), total)
    for o in live:
        if o["done"][ctx.route(o["product"])[-1]] >= o["qty"]:
            o["fin"] = d
    return runs, used


def project(ctx, b, H, ot0=None, buys=(), free=False):
    S = make_state(ctx, b, buys)
    cons = defaultdict(lambda: defaultdict(float))
    cost, used, today_runs = 0.0, {}, []
    end = min(ctx.today + H, ctx.last)
    for d in range(ctx.today, end + 1):
        runs, u = run_day(ctx, S, d, (ot0 or {}) if d == ctx.today else {}, free, cons)
        if d == ctx.today:
            today_runs = runs
        used[d] = u
        for o in S["orders"].values():
            if o["fin"] is None and d >= o["due"]:
                cost += o["pen"]
    tail = min(3, ctx.last - end)
    for o in S["orders"].values():
        if o["fin"] is None and o["due"] <= end + tail:
            cost += o["pen"] * max(1, min(tail, end + tail - o["due"] + 1))
    return dict(cost=cost, runs=today_runs, used=used, cons=cons, end=end, orders=S["orders"], stock=S["stock"])


def mrp(ctx, b, P):
    need = defaultdict(lambda: defaultdict(float))
    for m, dd in P["cons"].items():
        for d, q in dd.items():
            need[m][d] += q
    fc_from = ctx.today + 2
    for d in range(fc_from, min(ctx.today + H_MRP, ctx.last) + 1):
        for p, r in ctx.rate.items():
            for m, q, _ in ctx.bom(p, d):
                need[m][d] += r * q * FC
    S = make_state(ctx, b)
    stock0 = dict(S["stock"])
    rec = defaultdict(lambda: defaultdict(float))
    for d, items in S["rec"].items():
        for m, q in items:
            rec[m][d] += q
    buys, plans = [], []
    end = min(ctx.today + H_MRP, ctx.last)
    for m in ctx.M["materials"]:
        if not need.get(m):
            continue
        extra = defaultdict(float)
        opts = sorted(ctx.opts(m), key=lambda o: (o["price_factor"], o["lead_days"]))
        fast = min(opts, key=lambda o: o["lead_days"])
        normal_arr = ctx.today + fast["lead_days"]
        exp_arr = ctx.today + ctx.M["expedite"]["lead_days"]
        line = lambda: list(_bal(stock0.get(m, 0), rec[m], extra, need[m], ctx.today, end))
        first = next(((d, v) for d, v in line() if v < -1e-9), None)
        if first and first[0] < normal_arr and exp_arr < normal_arr and f"exp:{m}" not in ctx.bans:
            dstar, bal = first
            vs = []
            for L in (1, 2, 4, 8, 99):
                gap = [d for d, v in line() if dstar <= d < min(normal_arr, dstar + L) and v < 0]
                q = max([-v for d, v in line() if d in gap] + [0])
                if q <= 0:
                    continue
                best = None
                for o in opts:
                    qty = round_buy(ctx, m, o["supplier"], q)
                    prem = round(qty * ctx.M["materials"][m]["unit_cost"] * o["price_factor"] * (ctx.M["expedite"]["price_factor"] - 1), 2)
                    if best is None or prem < best[0]:
                        best = (prem, o["supplier"], qty)
                if not vs or best[2] != vs[-1][2]:
                    vs.append(best)
            if vs:
                prem, sup, qty = vs[0]
                cand = dict(material=m, supplier=sup, qty=qty, expedite=True, arrival=exp_arr, need_day=dstar, short=round(-bal), kind="expedite", premium=prem, variants=vs)
                if dstar <= exp_arr + 1:
                    buys.append(cand)
                else:
                    plans.append(dict(material=m, day=dstar - 3, supplier=sup, need_day=dstar, expedite=True))
        for _ in range(6):
            hit = next(((d, v) for d, v in line() if v < -1e-9 and d >= normal_arr), None)
            if not hit:
                break
            dstar, bal = hit
            ok = [o for o in opts if ctx.today + o["lead_days"] + (SLIP.get(o["supplier"], 1) if o["price_factor"] == 1.0 else 0) <= dstar] or [fast]
            o = ok[0]
            arr = ctx.today + o["lead_days"]
            if dstar > arr + 2 and not (o["price_factor"] == 1.0 and dstar <= arr + 4):
                plans.append(dict(material=m, day=dstar - o["lead_days"] - 2, supplier=o["supplier"], need_day=dstar))
                break
            cover = 10 if o["price_factor"] == 1.0 else 5
            q = -bal + sum(need[m][d] for d in range(dstar + 1, min(dstar + cover, end + 1)))
            qty = round_buy(ctx, m, o["supplier"], q * 1.05)
            buys.append(dict(material=m, supplier=o["supplier"], qty=qty, expedite=False, arrival=arr, need_day=dstar, short=round(-bal), kind="normal" if arr <= dstar else "late"))
            extra[min(arr, dstar)] += qty
    return buys, plans, need


def _bal(start, rec, extra, need, d0, end):
    bal = start
    for d in range(d0, end + 1):
        bal += rec.get(d, 0) + extra.get(d, 0) - need.get(d, 0)
        yield d, bal


def choose_expedites(ctx, b, buys):
    base = [x for x in buys if not x["expedite"]]
    cand = [x for x in buys if x["expedite"]]
    if not cand:
        return base, []
    H = 16
    keep = list(cand)
    dropped = []
    P = project(ctx, b, H, buys=base + keep)
    for x in sorted(cand, key=lambda x: -x["premium"]):
        rest = [y for y in keep if y is not x]
        Q = project(ctx, b, H, buys=base + rest)
        x["saving"] = round(Q["cost"] - P["cost"], 2)
        if x["saving"] <= x["premium"] * EXP_F:
            keep, P = rest, Q
            x["dropped"] = True
            dropped.append(x)
    for x in [x for x in cand if len(x["variants"]) > 1]:
        rest = [y for y in keep if y is not x]
        Q = project(ctx, b, H, buys=base + rest)
        best = (Q["cost"], None)
        for prem, sup, qty in x["variants"]:
            v = dict(x, supplier=sup, qty=qty, premium=prem)
            R = project(ctx, b, H, buys=base + rest + [v])
            if R["cost"] + prem * EXP_F < best[0]:
                best = (R["cost"] + prem * EXP_F, v, R["cost"])
        if best[1]:
            best[1]["saving"] = round(Q["cost"] - best[2], 2)
            best[1].pop("dropped", None)
            keep = rest + [best[1]]
            dropped = [d for d in dropped if d["material"] != x["material"]]
        else:
            keep = rest
    return base + keep, dropped


def choose_overtime(ctx, b, buys):
    ot = {}
    best = project(ctx, b, H_RUN, ot, buys)
    base_cost = best["cost"]
    for _ in range(4):
        cand = None
        for st in ST:
            if f"ot:{st}" in ctx.bans or ot.get(st):
                continue
            for v in OT_STEP:
                t = dict(ot, **{st: v})
                P = project(ctx, b, H_RUN, t, buys)
                gain = best["cost"] - P["cost"] - v * ctx.M["overtime"]["cost_per_min"]
                if gain > 0 and (cand is None or gain > cand[0]):
                    cand = (gain, t, P)
        if not cand:
            break
        ot, best = cand[1], cand[2]
    return ot, best, base_cost


def plan(M, b, facts, history=None, bans=()):
    t0 = time.time()
    ctx = Ctx(M, facts, b, history, bans)
    Pfree = project(ctx, b, H_MRP, free=True)
    buys, later, need = mrp(ctx, b, Pfree)
    buys, dropped = choose_expedites(ctx, b, buys)
    ot, P, no_ot_cost = choose_overtime(ctx, b, buys)
    runs = [dict(order=r["order"], station=r["station"], qty=r["qty"]) for r in P["runs"]]
    out = dict(day=ctx.today, runs=runs, overtime=ot, purchases=[dict(material=x["material"], supplier=x["supplier"], qty=x["qty"], expedite=x["expedite"]) for x in buys])
    view = build_view(ctx, b, P, buys, later, need, ot, no_ot_cost, dropped)
    view["ms"] = round((time.time() - t0) * 1000)
    return out, view


def fallback_plan(M, b):
    ctx = Ctx(M, [], b)
    S = make_state(ctx, b)
    runs, _ = run_day(ctx, S, ctx.today, {})
    return dict(day=ctx.today, runs=[dict(order=r["order"], station=r["station"], qty=r["qty"]) for r in runs], overtime={}, purchases=[])


def build_view(ctx, b, P, buys, later, need, ot, no_ot_cost, dropped=()):
    d0 = ctx.today
    days = list(range(d0, P["end"] + 1))
    today = defaultdict(dict)
    for r in P["runs"]:
        today[r["order"]][r["station"]] = today[r["order"]].get(r["station"], 0) + r["qty"]
    orders = []
    for o in sorted(b["orders"], key=lambda o: (o["due"], -o["penalty_per_day"])):
        po = P["orders"][o["id"]]
        r = ctx.route(o["product"])
        fin = po["fin"]
        late = (fin - o["due"]) if fin else (P["end"] - o["due"] + 1 if o["due"] <= P["end"] else 0)
        risk = "late" if d0 > o["due"] else ("risk" if (fin is None and o["due"] <= P["end"]) or (fin and fin > o["due"]) else "ok")
        why = ", ".join(k for k, _ in po["why"].most_common(2)) if risk != "ok" else ""
        orders.append(dict(id=o["id"], product=o["product"], qty=o["qty"], due=o["due"], pen=o["penalty_per_day"], rush=o.get("rush", False),
                           route=[dict(st=s, done=o["wip"][s], pct=min(100, round(100 * o["wip"][s] / o["qty"]))) for s in r],
                           today=today.get(o["id"], {}), fin=fin, late=max(0, late), risk=risk, why=why))
    stations = []
    for s in ST:
        cap_today = ctx.cap(s, d0)
        status = "DOWN" if cap_today == 0 else ("DEGRADED" if cap_today < ctx.base(s) else "UP")
        bf = [f for f in ctx.facts if f["type"] == "breakdown" and f["station"] == s and any(dd >= d0 for dd, _ in f["loss"])]
        back = max((dd for f in bf for dd, m in f["loss"] if m > 0), default=None)
        stations.append(dict(id=s, name=ctx.M["stations"][s]["name"], status=status, base=ctx.base(s), cap=cap_today, ot=ot.get(s, 0),
                             used=P["used"][d0][s][0], back=(back + 1) if back is not None and status != "UP" else None,
                             note="; ".join(f.get("summary", "") for f in bf),
                             next=[dict(day=d, cap=ctx.cap(s, d), used=P["used"][d][s][0]) for d in days[:8]]))
    S = make_state(ctx, b)
    stock0 = S["stock"]
    mats = []
    for m in ctx.M["materials"]:
        pos = [dict(po=p["id"], qty=p["qty"], supplier=p["supplier"], promised=p["promised_arrival"], real=real_arrival(p, ctx.facts, d0), plan=real_arrival(p, ctx.facts, d0, True))
               for p in b["purchase_orders"] if p["material"] == m]
        nb = [x for x in buys if x["material"] == m]
        nd = [round(need[m][d]) for d in days]
        if not pos and not nb and not any(nd) and not stock0.get(m):
            continue
        bal, line, short = stock0.get(m, 0), [], None
        for i, d in enumerate(days):
            bal += sum(q for mm, q in S["rec"].get(d, []) if mm == m) + sum(x["qty"] for x in nb if x["arrival"] == d) - need[m][d]
            line.append(round(bal))
            if bal < 0 and short is None:
                short = d
        users = sorted({o["product"] for o in b["orders"] for l in ctx.bom(o["product"], d0) if l[0] == m})
        mats.append(dict(id=m, name=ctx.M["materials"][m]["name"], stock=round(stock0.get(m, 0), 2), pos=pos, need=nd, bal=line, short=short,
                         buys=nb, users=users, later=[x for x in later if x["material"] == m],
                         noair=[dict(qty=x["qty"], premium=x["premium"], saving=x.get("saving", 0)) for x in dropped if x["material"] == m]))
    mats.sort(key=lambda x: (x["short"] is None, x["short"] or 0, -len(x["buys"]), x["id"]))
    lines = explain(ctx, b, P, buys, ot, orders, stations, no_ot_cost)
    for x in sorted([x for x in dropped if x.get("saving", 0) > 0], key=lambda x: -x["saving"])[:4]:
        lines.append(f"Not air-freighting {x['material']}: {x['qty']} pcs would cost RM {x['premium']:.0f} premium but only save about RM {max(0, x.get('saving', 0)):.0f} in penalties. Orders using it wait for the normal delivery.")
    return dict(day=d0, days=days, orders=orders, stations=stations, materials=mats, explain=lines, proj_cost=round(P["cost"]),
                late_orders=[o["id"] for o in orders if o["risk"] != "ok"], runs=P["runs"], ot=ot, buys=buys, later=later)


def explain(ctx, b, P, buys, ot, orders, stations, no_ot_cost):
    out = []
    for s in stations:
        if s["status"] != "UP":
            ret = f", expected back on day {s['back']}" if s["back"] else ""
            out.append(f"{s['id']} {s['name']} is {s['status'].lower()} today ({s['cap']} of {s['base']} min available{ret}).")
    for st, v in ot.items():
        hit = [o["id"] for o in orders if st in o["today"] and o["risk"] != "ok"] or [o["id"] for o in orders if st in o["today"]][:3]
        out.append(f"Overtime {v} min on {st} (RM {v * ctx.M['overtime']['cost_per_min']:.0f}) cuts projected late penalty by about RM {no_ot_cost - P['cost']:.0f} over the next {H_RUN} days. Helps {', '.join(hit[:4])}.")
    for x in buys:
        tag = "EXPEDITE " if x["expedite"] else ""
        why = f"stock runs out on day {x['need_day']} (short about {x['short']})"
        extra = f", premium RM {x['premium']:.0f}, saves about RM {x.get('saving', 0):.0f} in penalties" if x["expedite"] else ""
        if x["kind"] == "late":
            extra = ", arrives after the shortage starts, so some orders will wait"
        out.append(f"{tag}Buy {x['qty']} {x['material']} from {x['supplier']}, arrives day {x['arrival']}: {why}{extra}.")
    for o in orders:
        if o["risk"] == "risk" and o["fin"]:
            out.append(f"{o['id']} ({o['product']}, due day {o['due']}) projected to finish day {o['fin']}, {o['late']} day(s) late. Main reason: {o['why'] or 'capacity'}.")
        elif o["risk"] == "risk":
            out.append(f"{o['id']} ({o['product']}, due day {o['due']}) will not finish inside the {H_RUN}-day window. Main reason: {o['why'] or 'capacity'}.")
        elif o["risk"] == "late":
            out.append(f"{o['id']} ({o['product']}) is already late (due day {o['due']}), costing RM {o['pen']}/day. Pushed to the front of the queue.")
    return out
