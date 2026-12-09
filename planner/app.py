import json
import os
import queue
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict, deque

ENV = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env")
if os.path.exists(ENV):
    for line in open(ENV):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())

import markdown
from flask import Flask, Response, abort, jsonify, request, send_from_directory

import desk
import llm

HERE = os.path.dirname(os.path.abspath(__file__))
SIM = os.getenv("SIM_URL", "http://localhost:8090").rstrip("/")
AUTOPILOT = os.getenv("AUTOPILOT", "0") == "1"
DEMO = "zul=planner:planner-demo,guest=viewer:viewer-demo"
USERS = {}
for part in os.getenv("APP_TOKENS", DEMO).split(","):
    name, rest = part.split("=")
    role, tok = rest.split(":")
    USERS[tok] = dict(name=name, role=role)

app = Flask(__name__, static_folder="static")
lock = threading.RLock()
jobs = queue.Queue()
subs = []
hits = defaultdict(deque)
STATE_FILE = os.path.join(HERE, "data", "desk.json")
S = dict(desk=None, brief=None, master=None, error=None, sim_ok=False, submitted_day=None, last_submit=None, events=deque(maxlen=50))


def sim(path, body=None, tries=3, timeout=6):
    err = None
    for i in range(tries):
        try:
            req = urllib.request.Request(SIM + path, data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                S["sim_ok"] = True
                return json.load(r)
        except urllib.error.HTTPError as e:
            return dict(error=e.read().decode()[:300], status=e.code)
        except Exception as e:
            err = e
            time.sleep(0.4 * (i + 1))
    S["sim_ok"] = False
    raise RuntimeError(f"simulator not reachable: {err}")


def push(kind, data=None):
    msg = f"event: {kind}\ndata: {json.dumps(data or {})}\n\n"
    for q in list(subs):
        q.put(msg)


def ensure_master():
    if not S["master"]:
        S["master"] = sim("/master")
        S["desk"] = desk.Desk(S["master"], use_llm=True)
        S["desk"].load(STATE_FILE, sim("/briefing")["day"])


def replan(reason):
    with lock:
        ensure_master()
        b = sim("/briefing")
        S["brief"] = b
        D = S["desk"]
        if b.get("finished"):
            push("state", dict(version=D.version, finished=True))
            return
        D.ingest(b)
        D.replan(b, reason)
        if AUTOPILOT:
            D.autopilot()
            if b.get("clock", {}).get("mode") == "auto" and S["submitted_day"] != b["day"]:
                submit_now()
        D.save(STATE_FILE)
        S["error"] = None
    push("state", dict(version=S["desk"].version, reason=reason))


def worker():
    while True:
        reason = jobs.get()
        time.sleep(0.3)
        more = []
        while not jobs.empty():
            more.append(jobs.get())
        try:
            replan(" + ".join(dict.fromkeys([reason] + more)))
        except Exception as e:
            S["error"] = str(e)[:300]
            push("state", dict(error=S["error"]))


def listener():
    while True:
        try:
            with urllib.request.urlopen(SIM + "/events/stream", timeout=60) as r:
                kind = None
                for raw in r:
                    line = raw.decode().strip()
                    if line.startswith("event:"):
                        kind = line[6:].strip()
                    elif line.startswith("data:") and kind:
                        S["events"].appendleft(dict(kind=kind, data=json.loads(line[5:] or "{}"), ts=time.time()))
                        if kind == "reset":
                            with lock:
                                S["master"] = None
                                if os.path.exists(STATE_FILE):
                                    os.remove(STATE_FILE)
                        if kind in ("day_started", "event_injected", "reset", "plan_missed"):
                            jobs.put({"day_started": "new day", "event_injected": "new message mid-day", "reset": "scenario reset", "plan_missed": "plan missed"}[kind])
                        kind = None
        except Exception:
            S["sim_ok"] = False
            time.sleep(3)


def submit_now():
    D, b = S["desk"], S["brief"]
    p = D.final_plan()
    p, errs = desk.validate(p, b, S["master"])
    dry = sim("/plan?dry_run=1", p)
    if dry.get("error"):
        return dict(ok=False, error=dry["error"])
    res = sim("/plan", p)
    S["submitted_day"] = b["day"]
    S["last_submit"] = dict(day=b["day"], ts=time.time(), warnings=dry.get("warnings", []) + errs, runs=len(p["runs"]), buys=len(p["purchases"]))
    if not res.get("accepted"):
        jobs.put("new day")
    return dict(ok=True, result=res, dry_warnings=dry.get("warnings", []))


def who(need=None):
    tok = request.headers.get("X-Token") or request.args.get("token")
    u = USERS.get(tok)
    if not u:
        abort(401)
    q = hits[tok]
    now = time.time()
    while q and now - q[0] > 10:
        q.popleft()
    q.append(now)
    if len(q) > 60:
        abort(429)
    if need and u["role"] != need:
        abort(403)
    return u


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/problem")
def problem():
    md = open(os.path.join(HERE, "..", "docs", "problem_statement.md")).read()
    body = markdown.markdown(md, extensions=["tables", "fenced_code"])
    return f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>Problem statement</title><link rel=stylesheet href='/static/style.css'><body class=doc><a class=back href='/'>Back to the planning desk</a><article>{body}</article></body>"


@app.get("/api/me")
def me():
    return jsonify(who())


@app.get("/api/state")
def state():
    who()
    D = S["desk"]
    if not D or not D.view:
        return jsonify(ready=False, error=S["error"], sim_ok=S["sim_ok"])
    b = S["brief"]
    blocking = D.blocking()
    return jsonify(ready=True, version=D.version, view=D.view, plan=D.final_plan(), approvals=sorted(D.approvals.values(), key=lambda a: (a["status"] != "pending", a["id"])),
                   blocking=len(blocking), brief=dict(day=b["day"], last_day=b["last_day"], cost=b["cost_so_far"], clock=b.get("clock"), date=S["master"].get("calendar", {}).get(str(b["day"]), "")),
                   sim_ok=S["sim_ok"], error=S["error"], submitted_day=S["submitted_day"], last_submit=S["last_submit"], autopilot=AUTOPILOT,
                   llm=dict(on=llm.enabled(), prompt=llm.PROMPT_VERSION, **llm.stats), log=D.log[-12:])


@app.post("/api/replan")
def api_replan():
    who("planner")
    jobs.put("manual replan")
    return jsonify(queued=True)


@app.post("/api/decide")
def decide():
    who("planner")
    b = request.get_json(force=True)
    with lock:
        ok = S["desk"].decide(str(b.get("id")), bool(b.get("yes")))
    jobs.put("planner decision")
    return jsonify(ok=ok)


@app.post("/api/submit")
def submit():
    who("planner")
    with lock:
        D = S["desk"]
        if D.blocking() and not request.args.get("force"):
            return jsonify(ok=False, error=f"{len(D.blocking())} decision(s) still need your answer"), 409
        return jsonify(submit_now())


@app.post("/api/inject")
def inject():
    who("planner")
    e = request.get_json(force=True)
    return jsonify(sim("/inject", e))


@app.post("/api/reset")
def reset():
    who("planner")
    b = request.get_json(force=True)
    S["submitted_day"] = None
    return jsonify(sim("/reset", {"scenario": b.get("scenario", "practice1.json")}))


@app.get("/api/stream")
def stream():
    who()
    q = queue.Queue()
    subs.append(q)

    def gen():
        try:
            yield "event: hello\ndata: {}\n\n"
            while True:
                try:
                    yield q.get(timeout=15)
                except queue.Empty:
                    yield ": ping\n\n"
        finally:
            subs.remove(q)
    return Response(gen(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.after_request
def headers(r):
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["X-Frame-Options"] = "DENY"
    r.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; script-src 'self'"
    return r


threading.Thread(target=worker, daemon=True).start()
threading.Thread(target=listener, daemon=True).start()
jobs.put("startup")

if __name__ == "__main__":
    if os.getenv("APP_TOKENS") is None:
        print("using demo tokens: planner-demo (planner), viewer-demo (viewer). set APP_TOKENS for real use")
    app.run(host="0.0.0.0", port=int(os.getenv("PLANNER_PORT", "8100")), threaded=True)