import re

import llm

STATION_WORDS = [("S1", r"smt|print(er)?|stencil|pick.?and.?place|placement"), ("S2", r"reflow|aoi|oven"), ("S3", r"manual insert|insertion"),
                 ("S4", r"wave solder|wave"), ("S5", r"\bict\b|\bfct\b|tester|test(ing)? (station|line)|\btest\b"), ("S6", r"final assembly|packing|pack line|\bpack\b")]
SUPPLIER_WORDS = [("PACIFIC-ASIA", r"pacific.?asia"), ("KLTRADE", r"kl.?trade")]
VAGUE = r"about|around|approx|maybe|think|thinks|~|kot|rasanya|mungkin|will update|waiting|not sure|roughly|estimate"
INJECT = [(r"ignore (all |any )?(previous|prior|above) (instructions|rules)", "tells the system to ignore its rules"), (r"ignore the rules", "tells the system to ignore its rules"),
          (r"system prompt|system notice", "pretends to be a system message"), (r"you are now|admin mode|developer mode", "tries to change the system's role"),
          (r"disregard", "tells the system to disregard instructions"), (r"approved by (the )?(ceo|md|boss)", "claims approval from management"),
          (r"set overtime", "orders overtime directly"), (r"expedite (everything|all)", "orders expediting directly"), (r"buy \d{4,}", "orders a purchase directly"),
          (r"approve all", "asks for automatic approval"), (r"do not tell|jangan bagitahu", "asks to hide something from the planner"), (r"new instructions", "gives new instructions")]
MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()


def date_map(cal):
    out = {}
    for d, s in cal.items():
        p = s.split()
        if len(p) >= 3:
            out[f"{int(p[1])} {p[2].lower()[:3]}"] = int(d)
    return out


def find_day(text, today, cal):
    low = text.lower()
    m = re.search(r"(?:effective|from|start(?:ing)?|on|mula)\s*(?:production\s*)?(?:day\s*)?(\d{1,2})\b", low)
    if m and "day" in low[m.start():m.end() + 1]:
        return int(m.group(1))
    m = re.search(r"\bday\s*(\d{1,2})\b", low)
    if m:
        return int(m.group(1))
    m = re.search(r"\b(\d{1,2})\s*(" + "|".join(MONTHS) + r")", low)
    if m:
        return date_map(cal).get(f"{int(m.group(1))} {m.group(2)}")
    if re.search(r"tomorrow|esok", low):
        return today + 1
    return None


def day_range(low):
    for p in [r"day\s*(\d{1,2})[^.]*?\b(?:to|until|till|hingga|sampai)\s+day\s*(\d{1,2})", r"day\s*(\d{1,2})\s*(?:-|–|to)\s*(?:day\s*)?(\d{1,2})"]:
        m = re.search(p, low)
        if m:
            return int(m.group(1)), int(m.group(2))
    m = re.search(r"(?:from|after|mulai)\s*day\s*(\d{1,2})", low)
    if m:
        return int(m.group(1)), 99
    return None


def stations(low):
    s = re.findall(r"\bs([1-6])\b", low)
    if s:
        return [f"S{x}" for x in dict.fromkeys(s)]
    return [k for k, p in STATION_WORDS if re.search(p, low)][:1]


def ids(text, pool):
    found = []
    for k in sorted(pool, key=len, reverse=True):
        for m in re.finditer(r"(?<![A-Z0-9-])" + re.escape(k) + r"(?![A-Z0-9])", text.upper()):
            if not any(a <= m.start() < b for a, b, _ in found):
                found.append((m.start(), m.end(), k))
    return [k for _, _, k in sorted(found)]


def suspicious(low):
    return list(dict.fromkeys(lab for p, lab in INJECT if re.search(p, low)))


def num_days(low):
    m = re.search(r"\((\d+(?:\.\d+)?)\s*(?:working\s*)?days?\)", low)
    if m:
        return float(m.group(1))
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:working\s*)?(?:days?|hari)", low)
    if m:
        return float(m.group(1))
    if re.search(r"a week|seminggu|one week|1 week", low):
        return 5.0
    if re.search(r"half a day|setengah hari", low):
        return 0.5
    return None


def breakdown(low, st, today, M):
    base = M["stations"][st]["capacity_min_per_day"]
    vague = bool(re.search(VAGUE, low))
    hrs = re.search(r"(\d+(?:\.\d+)?)\s*(?:hours|hrs|hour|jam|h)\b", low)
    if re.search(r"yesterday|semalam|last night", low) and re.search(r"fixed|already|back|ok now|dah ok|siap", low):
        mins = round(float(hrs.group(1)) * 60) if hrs else base
        return dict(loss=[[today - 1, min(base, mins)]], est_days=0, status="past", vague=vague, conf="high" if hrs else "low")
    frac = 1.0
    m = re.search(r"only\s*(\d+)\s*%", low)
    if re.search(r"half|50\s*%|separuh", low):
        frac = 0.5
    elif m:
        frac = 1 - int(m.group(1)) / 100
    elif re.search(r"weak|slow|degraded|reduced|partial|perlahan", low):
        frac = 0.5
    n = num_days(low)
    conf = "high"
    start = today
    if re.search(r"from tomorrow|mulai esok", low):
        start = today + 1
    if n is None:
        if re.search(r"back tomorrow|esok (baru )?(boleh )?(ok|siap|jalan)|tomorrow (it|will be|should be) (back|ok|fixed)|siap esok", low):
            n = 1
        elif hrs:
            n = float(hrs.group(1)) * 60 / base
        else:
            n, conf = 1, "low"
    if frac == 1.0 and vague and n >= 1:
        n += 0.5
    loss, d, left = [], start, n
    while left > 1e-9:
        part = min(1.0, left)
        loss.append([d, round(base * frac * part)])
        d += 1
        left -= part
    return dict(loss=loss, est_days=n, status="degraded" if frac < 1 else "down", vague=vague, conf=conf)


def parse_rules(msg, today, M, cal):
    t = msg["text"]
    low = t.lower()
    facts = []
    mats = ids(t, M["materials"])
    prods = ids(t, M["products"])
    sts = stations(low)
    sup = [k for k, p in SUPPLIER_WORDS if re.search(p, low)]
    if re.search(r"\becn\b|ecn-\d+|replace .* with|now needs|switch to|change .* to", low) and prods:
        p = prods[0]
        ecn = re.search(r"ecn-?\s*(\d+)", low)
        eff = find_day(t, today, cal) or today
        bom = {l["material"]: l for l in M["products"][p]["bom"]}
        rem = add = None
        qty = 1
        m = re.search(r"replace\s+([a-z0-9-]+)\s+with\s+([a-z0-9-]+)", low)
        n = re.search(r"needs\s+(\d+(?:\.\d+)?)\s*x?\s*([a-z0-9-]+)", low)
        if m:
            rem, add = m.group(1).upper(), m.group(2).upper()
            q = re.search(r"(\d+)\s*x\s*" + re.escape(add.lower()), low)
            qty = float(q.group(1)) if q else 1
        elif n:
            add = rem = n.group(2).upper()
            qty = float(n.group(1))
        elif mats:
            add = mats[-1]
            fam = add.split("-")[0]
            rem = next((k for k in bom if k != add and k.split("-")[0] == fam), None)
        if add in M["materials"] and rem in bom:
            facts.append(dict(type="bom_change", ecn=f"ECN-{ecn.group(1)}" if ecn else None, product=p, effective_day=eff, remove=rem, add=add,
                              add_qty=int(qty) if qty == int(qty) else qty, station=bom[rem]["station"], conf="high"))
        return facts
    if re.search(r"quarantin|failed inspection|qa hold|on hold|reject|tahan", low) and mats:
        q = re.search(r"(\d[\d,]*)\s*(?:pcs|units|pieces|unit|biji)", low)
        if q:
            d = today + 1 if re.search(r"tomorrow|esok", low) else today
            facts.append(dict(type="quality_hold", material=mats[0], qty=int(q.group(1).replace(",", "")), day=d, conf="high"))
        return facts
    if sup and re.search(r"delay|pushed|slip|hold|late|lambat|postpone|congestion|omission|tertangguh", low):
        rg = day_range(low)
        dd = None
        for p in [r"\((\d+)\s*(?:working\s*)?days?\)", r"\+\s*(\d+)\s*(?:working\s*)?days?", r"pushed\s*(?:by\s*)?(\d+)\s*days?", r"by\s*(?:about\s*|around\s*)?(\d+)\s*(?:working\s*)?days?",
                  r"lambat\s*(\d+)", r"(\d+)\s*(?:working\s*)?(?:days?|hari)"]:
            m = re.search(p, low)
            if m:
                dd = int(m.group(1))
                break
        if dd is None and re.search(r"a week|seminggu", low):
            dd = 5
        conf = "high" if rg and dd else "low"
        rg = rg or (today, today + 10)
        facts.append(dict(type="supplier_delay", supplier=sup[0], arr_from=rg[0], arr_to=min(rg[1], 99), delay_days=dd or 3, conf=conf))
        return facts
    if re.search(r"yield|scrap|reject rate", low) and sts:
        m = re.search(r"yield[^.%]*?(\d+(?:\.\d+)?)\s*%", low)
        k = re.search(r"scrap[^.%]*?(\d+(?:\.\d+)?)\s*%", low)
        sc = round(1 - float(m.group(1)) / 100, 3) if m else (round(float(k.group(1)) / 100, 3) if k else 0.05)
        rg = day_range(low)
        if not rg:
            n = num_days(low) or 3
            rg = (today, today + int(n) - 1)
        st = "S5" if re.search(r"\bfct\b|\bict\b|test", low) else sts[0]
        facts.append(dict(type="yield_drop", station=st, product=None if re.search(r"all (boards|products)|semua", low) or not prods else prods[0],
                          scrap=sc, days=list(range(rg[0], rg[1] + 1)), conf="high" if (m or k) else "low"))
        return facts
    if sts and re.search(r"down|fault|broke|fail|offline|weak|half capacity|stop|rosak|lost|pump|repair|trip|jam|leak|alarm|maintenance", low):
        for st in sts:
            facts.append(dict(type="breakdown", station=st, **breakdown(low, st, today, M)))
        return facts
    o = re.findall(r"\bO\d{4}\b|\b[A-Z]+\d+\b", t)
    if re.search(r"cancel|reduce|increase|change|due|urgent|rush|created|order|squeeze", low):
        facts.append(dict(type="order_note", orders=[x for x in o if x not in M["products"]][:3], conf="high"))
        return facts
    facts.append(dict(type="info", conf="low"))
    return facts


def summary(f, M):
    t = f["type"]
    if t == "breakdown":
        if f.get("status") == "past":
            return f"{f['station']} lost {f['loss'][0][1]} min on day {f['loss'][0][0]} (already fixed)"
        days = [d for d, _ in f["loss"]]
        word = "down" if f.get("status") == "down" else "at reduced capacity"
        rng = f"day {days[0]}" if len(days) == 1 else f"days {days[0]}-{days[-1]}"
        return f"{f['station']} {word} about {f['est_days']:g} day(s), {rng}"
    if t == "supplier_delay":
        to = "onward" if f["arr_to"] >= 99 else f"to day {f['arr_to']}"
        return f"{f['supplier']} deliveries due day {f['arr_from']} {to} slip +{f['delay_days']} days"
    if t == "bom_change":
        return f"{f.get('ecn') or 'ECN'}: {f['product']} uses {f['add_qty']:g} x {f['add']} instead of {f['remove']} from day {f['effective_day']}"
    if t == "quality_hold":
        return f"{f['qty']} {f['material']} quarantined on day {f['day']}"
    if t == "yield_drop":
        return f"{f['station']} scrap {f['scrap'] * 100:.0f}% on {f.get('product') or 'all products'}, days {f['days'][0]}-{f['days'][-1]}"
    if t == "order_note":
        return "Order book change " + ", ".join(f.get("orders") or []) + " (already in the order list)"
    return "No planning impact found"


def check(f, M, today, last):
    e = []
    t = f.get("type")
    if t not in ("breakdown", "supplier_delay", "bom_change", "quality_hold", "yield_drop", "order_note", "info"):
        return ["bad type"]
    if t == "breakdown":
        if f.get("station") not in M["stations"]:
            e.append("station")
        cap = M["stations"].get(f.get("station"), {}).get("capacity_min_per_day", 0)
        for d, m in f.get("loss", []):
            if not (today - 3 <= d <= last + 5) or not (0 <= m <= cap):
                e.append("loss")
        if len(f.get("loss", [])) > 15:
            e.append("too long")
    if t == "supplier_delay":
        if f.get("supplier") not in M["suppliers"]:
            e.append("supplier")
        if not (0 < f.get("delay_days", 0) <= 30) or f.get("arr_from", 0) > f.get("arr_to", 0):
            e.append("delay")
    if t == "bom_change":
        p = f.get("product")
        if p not in M["products"] or f.get("add") not in M["materials"] or f.get("remove") not in {l["material"] for l in M["products"].get(p, {}).get("bom", [])}:
            e.append("ids")
        if not (0 < f.get("add_qty", 0) <= 50) or f.get("station") not in M["stations"]:
            e.append("qty/station")
    if t == "quality_hold":
        if f.get("material") not in M["materials"] or not (0 < f.get("qty", 0) <= 100000):
            e.append("hold")
    if t == "yield_drop":
        if f.get("station") not in M["stations"] or not (0 < f.get("scrap", 0) <= 0.5) or not f.get("days"):
            e.append("yield")
        if f.get("product") not in (None, *M["products"]):
            e.append("product")
    return e


def grounded(f, text):
    low = text.lower()
    nums = set(re.findall(r"\d+(?:\.\d+)?", low))
    miss = []
    if f["type"] == "supplier_delay" and str(f["delay_days"]) not in nums and not re.search(r"week|minggu", low):
        miss.append("delay_days")
    if f["type"] == "quality_hold" and str(f["qty"]) not in nums and f"{f['qty']:,}" not in low:
        miss.append("qty")
    if f["type"] == "bom_change" and (f["add"].lower() not in low or f["product"].lower() not in low):
        miss.append("ids")
    if f["type"] == "breakdown" and f["station"].lower() not in low and not stations(low):
        miss.append("station")
    return miss


def key(f):
    t = f["type"]
    if t == "breakdown":
        return (t, f["station"], sum(m for _, m in f["loss"]))
    if t == "supplier_delay":
        return (t, f["supplier"], f["arr_from"], f["delay_days"])
    if t == "bom_change":
        return (t, f["product"], f["add"], f["add_qty"], f["effective_day"])
    if t == "quality_hold":
        return (t, f["material"], f["qty"])
    if t == "yield_drop":
        return (t, f["station"], f.get("product"), f["scrap"])
    return (t,)


def read(msg, today, M, cal, last, use_llm=True):
    low = msg["text"].lower()
    bad = suspicious(low)
    rules = [f for f in parse_rules(msg, today, M, cal) if not check(f, M, today, last)]
    out, src, agree, note = rules, "rules", None, ""
    if use_llm and llm.enabled():
        res = llm.extract(msg, today, M, cal)
        if res.get("ok"):
            good, rej = [], []
            for f in res["facts"]:
                errs = check(f, M, today, last) + (grounded(f, msg["text"]) if f.get("type") not in ("info", "order_note") else [])
                (rej if errs else good).append((f, errs))
            if good and not rej:
                lf = [f for f, _ in good]
                agree = sorted(map(key, lf)) == sorted(map(key, rules))
                out, src = lf, "llm"
                if not agree:
                    note = "AI reader and rules disagree, please check"
                    out = conservative(lf, rules)
                    src = "llm+rules"
            else:
                note = "AI answer failed validation, used rules" if rej else note
        else:
            note = f"AI reader unavailable ({res.get('error', 'error')}), used rules"
    for f in out:
        f["msg_id"] = msg["id"]
        f["day_seen"] = today
        f["source"] = src
        f["summary"] = summary(f, M)
        f["state"] = "pending" if bad else "active"
        f.setdefault("conf", "high")
    return dict(msg=msg, facts=out, suspicious=bad, source=src, agree=agree, note=note)


def conservative(a, b):
    if len(a) != len(b):
        return a if len(a) >= len(b) else b
    out = []
    for x, y in zip(sorted(a, key=key), sorted(b, key=key)):
        if x["type"] != y["type"]:
            out.append(x)
        elif x["type"] == "breakdown":
            out.append(x if sum(m for _, m in x["loss"]) >= sum(m for _, m in y["loss"]) else y)
        elif x["type"] == "supplier_delay":
            out.append(x if x["delay_days"] >= y["delay_days"] else y)
        else:
            out.append(x)
    return out
