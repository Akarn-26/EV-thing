import csv, io, hashlib, hmac, os, random, re, secrets, sqlite3, time, threading
T_BOOT = time.time()
def log(m): print(f"[boot +{time.time() - T_BOOT:.1f}s] {m}", flush=True)   # shows up in Render's Logs tab
from contextlib import closing, asynccontextmanager
from fastapi import FastAPI, Request, Depends, HTTPException, Body
from starlette.middleware.sessions import SessionMiddleware
log("fastapi loaded")
import engine as E, esp32
log("engine loaded")

HERE = os.path.dirname(os.path.abspath(__file__)); DB = os.environ.get("DB_PATH") or f"{HERE}/ev.db"; CSV = f"{HERE}/data/base_load.csv"; BASE_JSON = os.environ.get("BASE_JSON") or f"{HERE}/data/rwa_user_predictions_24h.json"

@asynccontextmanager
async def lifespan(_):
    threading.Thread(target=lambda: (E.warmup(), state()), daemon=True).start()     # optimizer loads after the port is open
    log("startup complete"); yield

app = FastAPI(lifespan=lifespan); app.add_middleware(SessionMiddleware, secret_key=os.environ.get("SECRET_KEY", "dev-only-change-me"))
@app.middleware("http")
async def no_stale(r: Request, call_next):      # a redeploy must show up at once, and live data is never cached
    out = await call_next(r); out.headers["Cache-Control"] = "no-store" if r.url.path.startswith("/api/") else "no-cache"; return out
_H = {}
LOCK = threading.Lock()
SIM = dict(on=False, t0=0, spd=10, slot=0, bd={}, soc={}, st={}, posted=set(), run=0)

def hp(p, salt=None): salt = salt or secrets.token_hex(8); return salt + "$" + hashlib.pbkdf2_hmac("sha256", p.encode(), salt.encode(), 100000).hex()
def vp(p, h): return hmac.compare_digest(hp(p, h.split("$")[0]), h)
def q(sql, *a):
    with closing(sqlite3.connect(DB)) as c: c.row_factory = sqlite3.Row; return [dict(r) for r in c.execute(sql, a).fetchall()]
def run(sql, *a):
    with closing(sqlite3.connect(DB)) as c: cur = c.execute(sql, a); c.commit(); return cur.lastrowid

def init():     # E1: SQLite + CSV, with ASSUMED seed data on first run
    os.makedirs(f"{HERE}/data", exist_ok=True)
    if not os.path.exists(CSV): E.make_csv(CSV)
    with closing(sqlite3.connect(DB)) as c:
        c.executescript("""create table if not exists users(id integer primary key, username text unique, pw text, role text, ev_id integer);
        create table if not exists evs(id integer primary key, flat, bat, mk, soc0, tgt, plug, ready, mode, boost default 0);
        create table if not exists ledger(id integer primary key autoincrement, ts text default (datetime('now')), ev_id integer, type text, kwh real default 0, w real default 0, credits integer, status text, schedule_id text, note text);
        create table if not exists config(k text primary key, v real);""")
        if not c.execute("select 1 from users").fetchone():
            c.execute("insert into users(username,pw,role) values('rwa',?,'rwa')", (hp("rwa@123"),))
            for e in E.gen(8, 7):
                c.execute("insert into evs values(?,?,?,?,?,?,?,?,?,0)", [e[k] for k in ("id", "flat", "bat", "mk", "soc0", "tgt", "plug", "ready", "mode")])
                c.execute("insert into users(username,pw,role,ev_id) values(?,?,'resident',?)", (e["flat"].replace("-", "").lower(), hp("ev@1234"), e["id"]))
                for j in range(2 + e["id"] % 3):
                    c.execute("insert into ledger(ev_id,type,kwh,w,credits,status,schedule_id,note) values(?,?,?,?,?,'Available',?,'Peak 7-11 PM avoided')",
                              (e["id"], "DEFER", 10 + 4 * j, 1.3, 0 if e["mode"] == 0 else 12 + (e["id"] * 7 + j * 13) % 30, f"S-seed-{j}"))
            for k, v in dict(limit=100, margin=.9, peak_start=19, peak_end=23, base_scale=1, share=.5, savings=12000, boost_cost=20, boost_limit=3).items():
                c.execute("insert into config values(?,?)", (k, v))
        c.execute("insert or ignore into config values('peak_auto',1)")
        c.commit()

def chk(r, role):
    if r.session.get("role") != role: raise HTTPException(401, "Please log in with the right account.")
def rwa(r: Request): chk(r, "rwa")
def res(r: Request):
    chk(r, "resident")
    if not q("select 1 from evs where id=?", r.session.get("ev")): raise HTTPException(401, "This car was removed. Please contact your RWA.")
def cfg():
    c = {r["k"]: r["v"] for r in q("select * from config")}
    if c.get("peak_auto", 1): c["peak_start"], c["peak_end"] = E.auto_peak(E.load_base(CSV, c["base_scale"]))
    return c
def num(d, k, lo, hi, label):
    try: x = float(d[k])
    except (KeyError, TypeError, ValueError): x = None
    if x is None or not lo <= x <= hi: raise HTTPException(400, f"{label} must be between {lo} and {hi}.")
    return x
LIMITS = dict(limit=(10, 2000, "Limit (kW)"), margin=(.5, 1, "Safety margin"), peak_start=(0, 23, "Peak start"), peak_end=(0, 24, "Peak end"), base_scale=(.1, 3, "Base load scale"), peak_auto=(0, 1, "Automatic peak"))
def save_cfg(d, keys):
    vals = [(num(d, k, *LIMITS[k]), k) for k in keys if k in d]      # check everything before saving anything
    for v in vals: run("update config set v=? where k=?", *v)
def add_user(flat, eid): run("insert or ignore into users(username,pw,role,ev_id) values(?,?,'resident',?)", flat.replace("-", "").lower(), hp("ev@1234"), eid)
_ST = {}
def _mt(p):
    try: return os.path.getmtime(p)
    except OSError: return 0
def compute(slot, c, ev):
    key = repr((c, ev, _mt(CSV), _mt(BASE_JSON), E.ENGINE)); s = _ST.get(slot)
    if s and s[0] == key: return s[1]
    b = E.load_base(CSV, c["base_scale"]); U, C = E.schedule(ev, c, b, False), E.schedule(ev, c, b, True)
    val = (c, b, ev, U, C, E.credits(ev, c, U, C)); _ST[slot] = (key, val); return val
def state(): return compute("real", cfg(), q("select * from evs order by id"))
def shares(n, pct):             # exact counts for the percentages typed, in a fixed order: same input, same result
    raw = [n * p / 100 for p in pct]; k = [int(x) for x in raw]
    for i in sorted(range(3), key=lambda i: k[i] - raw[i])[:n - sum(k)]: k[i] += 1
    m = [0] * k[0] + [1] * k[1] + [2] * k[2]; random.Random(7).shuffle(m); return m
def demo_state():               # a saved what-if night built from COPIES of the cars; the real ones are never changed
    c = cfg()
    if not c.get("sc_on"): return state()
    n = int(c["sc_n"]); ev = q("select * from evs order by id")[:n]
    ev += [dict(e, id=1000 + e["id"], flat=f"Demo-{e['id']}") for e in E.gen(n, 7)[len(ev):]]
    for e, m in zip(ev, shares(n, [c["sc_s"], c["sc_b"], c["sc_f"]])): e.update(mode=m, boost=0)
    return compute("demo", dict(c, limit=c["sc_limit"], base_scale=c["sc_base"]), ev)
def balance(eid): return sum(r["credits"] for r in q("select credits from ledger where ev_id=?", eid))
def pcredit(c, cr):
    return E.per_credit(c, sum(r["credits"] for r in q("select credits from ledger where credits>0 and type='DEFER'")) + sum(x["credits"] for x in cr.values()))
def evrow(e, C, c, cr):         # B1 plan check + C1 slots with reasons
    k, need, cum, sl = C[0][e["id"]], max(0, e["tgt"] - e["soc0"]) * e["bat"], 0, []
    for i in range(E.N):
        cum += k[i] * E.S; w = None
        if e["plug"] <= i < e["ready"] and k[i] == 0: w = "DONE" if cum >= need - .001 else E.why(e, i, C[1], c)
        sl.append(dict(kw=round(k[i], 1), why=w))
    mc = need / e["mk"]
    return dict(**e, need=round(need, 1), min_h=round(mc, 1), slack=round((e["ready"] - e["plug"]) * E.S - mc, 1), ok=e["id"] not in C[2], est=cr[e["id"]], slots=sl)

# ---------- auth ----------
@app.post("/api/login")
def login(r: Request, d: dict = Body(...)):
    u = q("select * from users where username=?", str(d.get("username", "")).strip().lower())
    if not u or not vp(str(d.get("password", "")), u[0]["pw"]): raise HTTPException(401, "Wrong username or password.")
    r.session.clear(); r.session.update(role=u[0]["role"], ev=u[0]["ev_id"]); return dict(role=u[0]["role"])
@app.post("/api/logout")
def logout(r: Request): r.session.clear(); return dict(ok=True)
@app.get("/api/me")
def me(r: Request): return dict(role=r.session.get("role"))

# ---------- building dashboard (RWA) ----------
@app.get("/api/overview", dependencies=[Depends(rwa)])
def overview():
    c, b, ev, U, C, cr = state()
    return dict(cfg=c, base=b, unco=U[1], coord=C[1], v_unco=sum(x > c["limit"] for x in U[1]), v_coord=sum(x > c["limit"] for x in C[1]),
                rows=[evrow(e, C, c, cr) for e in ev], per_credit=round(pcredit(c, cr), 2), pool=c["share"] * c["savings"])
@app.post("/api/settings", dependencies=[Depends(rwa)])
def settings(d: dict = Body(...)):
    save_cfg(d, LIMITS)
    return dict(ok=True)
@app.get("/api/hosting", dependencies=[Depends(rwa)])
def hosting(n: int = 10):
    c = cfg(); b = E.load_base(CSV, c["base_scale"]); 
    if not 1 <= n <= 60: raise HTTPException(400, "Enter a whole number of chargers from 1 to 60.")
    key = (n, repr(c), tuple(b), E.ENGINE)
    if key not in _H:
        if len(_H) > 100: _H.clear()
        _H[key] = E.hosting(n, c, b)
    return dict(_H[key], cfg=c)
@app.get("/api/scenario", dependencies=[Depends(rwa)])
def get_scenario():
    c, b, ev, U, C, cr = demo_state(); n = len(ev)
    pct = [c["sc_s"], c["sc_b"], c["sc_f"]] if c.get("sc_on") else [round(100 * sum(e["mode"] == m for e in ev) / max(1, n)) for m in (0, 1)]
    if len(pct) == 2: pct.append(100 - sum(pct))
    return dict(on=bool(c.get("sc_on")), n=n, pct=[round(p) for p in pct], cfg=c, base=b, unco=U[1], coord=C[1])
@app.post("/api/scenario", dependencies=[Depends(rwa)])     # F1: saved in the database, separate from real cars and settings
def scenario(d: dict = Body(...)):
    mix = d.get("mix") or []
    if len(mix) != 3: raise HTTPException(400, "Give three flexibility shares.")
    pct = [100 * num({"m": m}, "m", 0, 1, "Flexibility share") for m in mix]
    if abs(sum(pct) - 100) > .5: raise HTTPException(400, "The flexibility shares must add up to 100%.")
    vals = dict(sc_n=int(num(d, "n", 1, 40, "Number of EVs")), sc_limit=num(d, "limit", *LIMITS["limit"]), sc_base=num(d, "base_scale", *LIMITS["base_scale"]),
                sc_s=pct[0], sc_b=pct[1], sc_f=pct[2], sc_on=1)
    SIM["on"] = False; SIM["run"] = 0; SIM["st"] = {}; SIM["soc"] = {}
    for k, v in vals.items(): run("insert or replace into config values(?,?)", k, v)
    return dict(ok=True)
@app.post("/api/scenario/clear", dependencies=[Depends(rwa)])
def clear_scenario():
    SIM["on"] = False; SIM["run"] = 0; SIM["st"] = {}; SIM["soc"] = {}
    run("insert or replace into config values('sc_on',0)"); return dict(ok=True)
@app.post("/api/evs", dependencies=[Depends(rwa)])           # B1 add EV
def add_ev(d: dict = Body(...)):
    flat = str(d.get("flat", "")).strip().upper()
    if not re.fullmatch(r"[A-Z]{1,2}-?\d{1,4}", flat): raise HTTPException(400, "Flat number should look like B-209.")
    if q("select 1 from users where username=?", flat.replace("-", "").lower()): raise HTTPException(400, f"Flat {flat} already has an EV.")
    bat, mk = num(d, "bat", 10, 120, "Battery (kWh)"), num(d, "mk", 1, 22, "Charging power (kW)")
    soc0, tgt = num(d, "soc0", 0, .99, "Current charge"), num(d, "tgt", .01, 1, "Target charge")
    plug, ready, mode = int(num(d, "plug", 0, 40, "Plug-in slot")), int(num(d, "ready", 44, 56, "Ready-by slot")), int(num(d, "mode", 0, 2, "Mode"))
    if soc0 >= tgt: raise HTTPException(400, "Target charge must be above the current charge.")
    eid = (q("select max(i) m from (select max(id) i from evs union all select max(ev_id) from ledger)")[0]["m"] or 0) + 1   # never reuse a removed id
    SIM["on"] = False; run("insert into evs values(?,?,?,?,?,?,?,?,?,0)", eid, flat, bat, mk, soc0, tgt, plug, ready, mode); add_user(flat, eid); return dict(ok=True)
@app.post("/api/evs/update", dependencies=[Depends(rwa)])
def update_ev(d: dict = Body(...)):
    eid = int(num(d, "id", 1, 1e9, "EV")); bat, mk = num(d, "bat", 10, 120, "Battery (kWh)"), num(d, "mk", 1, 22, "Charging power (kW)")
    run("update evs set bat=?, mk=? where id=?", bat, mk, eid); return dict(ok=True)
@app.post("/api/evs/remove", dependencies=[Depends(rwa)])
def remove_ev(d: dict = Body(...)):
    eid = int(num(d, "id", 1, 1e9, "EV")); SIM["on"] = False
    run("delete from evs where id=?", eid); run("delete from users where ev_id=?", eid); return dict(ok=True)
@app.post("/api/import/ev-sessions", dependencies=[Depends(rwa)])   # same columns as Yash's ev_sessions.csv
def import_evs(d: dict = Body(...)):
    rows = list(csv.DictReader(io.StringIO(str(d.get("csv", "")))))
    need = {"arrival_time", "departure_time", "initial_soc", "target_soc", "battery_capacity_kwh", "max_charge_power_kw", "flexibility_opt_in"}
    if not rows or not need <= set(rows[0]): raise HTTPException(400, "Need a CSV with columns: " + ", ".join(sorted(need)))
    slot = lambda t: ((int(t.split(":")[0]) * 60 + int(t.split(":")[1]) - 1080) % 1440) // 15
    try:                                            # reject bad files before anything is deleted
        ok = all(float(r["battery_capacity_kwh"]) > 0 and float(r["max_charge_power_kw"]) > 0 and 0 <= float(r["initial_soc"]) <= 1 and 0 <= float(r["target_soc"]) <= 1
                 and int(r["flexibility_opt_in"]) in (0, 1) and all(re.fullmatch(r"\s*\d{1,2}:\d\d\s*", r[k]) for k in ("arrival_time", "departure_time")) for r in rows)
    except (TypeError, ValueError): ok = False
    if not ok: raise HTTPException(400, "The CSV has a negative, missing or invalid value. Nothing was changed.")
    SIM["on"] = False
    for t in ("evs", "ledger"): run(f"delete from {t}")
    run("delete from users where role='resident'")
    for i, r in enumerate(rows, 1):
        a_, dep = slot(r["arrival_time"].strip()), slot(r["departure_time"].strip()); plug = 0 if a_ >= 80 else min(a_, 40); ready = max(44, min(56, dep)); ready -= ready % 2
        flat = f"{'ABC'[i % 3]}-{200 + i}"
        run("insert into evs values(?,?,?,?,?,?,?,?,?,0)", i, flat, float(r["battery_capacity_kwh"]), float(r["max_charge_power_kw"]), float(r["initial_soc"]), float(r["target_soc"]), plug, ready, 2 if int(r["flexibility_opt_in"]) else 0)
        run("insert into users(username,pw,role,ev_id) values(?,?,'resident',?)", flat.replace("-", "").lower(), hp("ev@1234"), i)
        run("insert into ledger(ev_id,type,credits,status,note) values(?,'ADJUST',30,'Available','Starter credits')", i)
    return dict(ok=True, count=len(rows))
@app.get("/api/ledger", dependencies=[Depends(rwa)])
def ledger(): return [dict(r, entry=f"L-{r['id']:06d}", flat=(q("select flat from evs where id=?", r["ev_id"]) or [{"flat": "-"}])[0]["flat"]) for r in q("select * from ledger order by id desc limit 40")]
@app.post("/api/ledger/reverse", dependencies=[Depends(rwa)])
def reverse(d: dict = Body(...)):
    o = q("select * from ledger where id=?", int(d["id"])); why = str(d.get("reason", "")).strip()
    if not o or not why: raise HTTPException(400, "Pick an entry and give a written reason.")
    x = o[0]
    if str(x["note"]).startswith("Reversal of") or q("select 1 from ledger where note like ?", f"Reversal of L-{x['id']:06d}:%"):
        raise HTTPException(400, "This entry is already a reversal, or has already been reversed.")
    if balance(x["ev_id"]) - x["credits"] < 0: raise HTTPException(400, "Those credits are already spent, so reversing would make the balance negative.")
    if x["type"] == "BOOST": run("update evs set boost=0 where id=?", x["ev_id"])
    run("insert into ledger(ev_id,type,credits,status,schedule_id,note) values(?,'ADJUST',?,'Settled',?,?)", o[0]["ev_id"], -o[0]["credits"], o[0]["schedule_id"], f"Reversal of L-{o[0]['id']:06d}: {why}"); return dict(ok=True)

# ---------- resident ----------
@app.get("/api/me/ev", dependencies=[Depends(res)])
def my_ev(r: Request):
    c, b, ev, U, C, cr = state(); e = next(x for x in ev if x["id"] == r.session["ev"]); bal = balance(e["id"]); pc = pcredit(c, cr)
    return dict(ev=evrow(e, C, c, cr), balance=bal, pending=0 if e["id"] in SIM["posted"] else cr[e["id"]]["credits"], rupees=round(bal * pc), per_credit=round(pc, 2), boost_cost=c["boost_cost"],
                ledger=[dict(r, entry=f"L-{r['id']:06d}") for r in q("select * from ledger where ev_id=? order by id desc limit 10", e["id"])])
@app.post("/api/me/ev", dependencies=[Depends(res)])
def save_ev(r: Request, d: dict = Body(...)):
    e = q("select * from evs where id=?", r.session["ev"])[0]; v = {k: float(d.get(k, e[k])) for k in ("soc0", "tgt")}; v.update(bat=e["bat"], mk=e["mk"]); ready, mode = int(d.get("ready", e["ready"])), int(d.get("mode", e["mode"]))
    if not (10 <= v["bat"] <= 120 and 1 <= v["mk"] <= 22 and 0 <= v["soc0"] < v["tgt"] <= 1 and e["plug"] < ready <= E.N and mode in (0, 1, 2)): raise HTTPException(400, "Check the values: target must be above current charge.")
    run("update evs set bat=?,mk=?,soc0=?,tgt=?,ready=?,mode=? where id=?", v["bat"], v["mk"], v["soc0"], v["tgt"], ready, mode, e["id"]); return dict(ok=True)
@app.post("/api/me/boost", dependencies=[Depends(res)])      # D3
def boost(r: Request):
    eid, c = r.session["ev"], cfg()
    if q("select boost from evs where id=?", eid)[0]["boost"] or balance(eid) < c["boost_cost"] or q("select sum(boost) s from evs")[0]["s"] >= c["boost_limit"]:
        raise HTTPException(400, f"Boost needs {int(c['boost_cost'])} credits, once per night, and the building allows {int(c['boost_limit'])} per night.")
    run("insert into ledger(ev_id,type,credits,status,note) values(?,'BOOST',?,'Settled','Priority charging tonight')", eid, -int(c["boost_cost"])); run("update evs set boost=1 where id=?", eid); return dict(ok=True)
@app.post("/api/me/redeem", dependencies=[Depends(res)])
def redeem(r: Request):
    b = balance(r.session["ev"])
    if b < 1: raise HTTPException(400, "No credits to redeem.")
    run("insert into ledger(ev_id,type,credits,status,note) values(?,'REBATE',?,'Settled','Rebate on next maintenance bill')", r.session["ev"], -b); return dict(ok=True)

# ---------- F2 compressed-time run: the clock is wall time x speed; each poll advances the slots passed ----------
def slotstate(e, s, C):
    if s < e["plug"] or s >= e["ready"]: return "travelling", 0
    k = C[0][e["id"]][s]; return ("charging", k) if k > 0 else ("paused", 0)
def advance():
    with LOCK:
        if not SIM["on"]: return
        c, b, ev, U, C, cr = demo_state(); tgt = min(E.N, int((time.time() - SIM["t0"]) / (SIM["spd"] * E.S)))
        while SIM["slot"] < tgt:
            s = SIM["slot"]
            for e in ev:
                st, kw = slotstate(e, s, C); SIM["soc"][e["id"]] = SIM["bd"][e["id"]].step(e["id"], st, kw, e["bat"], E.S); SIM["st"][e["id"]] = (st, kw, s)
                if s + 1 == e["ready"]: SIM["dep"][e["id"]] = SIM["soc"][e["id"]]
                if s + 1 == e["ready"] and SIM["soc"][e["id"]] >= e["tgt"] - .001 and cr[e["id"]]["credits"] > 0 and e["id"] not in SIM["posted"] and not c.get("sc_on"):   # D1: credit posts after departure with target met
                    x = cr[e["id"]]; SIM["posted"].add(e["id"])
                    run("insert into ledger(ev_id,type,kwh,w,credits,status,schedule_id,note) values(?,'DEFER',?,?,?,'Available',?,'Moved out of the busy period')", e["id"], x["kwh"], x["w"], x["credits"], SIM["sid"])
            SIM["slot"] += 1
        if SIM["slot"] >= E.N: SIM["on"] = False
@app.post("/api/sim/start", dependencies=[Depends(rwa)])
def sim_start(d: dict = Body(default={})):
    run("update evs set boost=0"); ev = demo_state()[2]
    SIM.update(sid=time.strftime("S-%Y-%m-%d-%H%M"), on=True, t0=time.time(), spd=float(d.get("spd", 10)), slot=0, posted=set(), dep={}, run=SIM["run"] + 1, soc={e["id"]: e["soc0"] for e in ev}, st={},
               bd={e["id"]: esp32.make_board(e["id"], e["soc0"] + .005 * e["plug"]) for e in ev}); return dict(ok=True)
@app.post("/api/sim/stop", dependencies=[Depends(rwa)])
def sim_stop(): SIM["on"] = False; return dict(ok=True)
@app.get("/api/status")
def status(r: Request):
    if not r.session.get("role"): raise HTTPException(401, "Log in first.")
    advance(); c, b, ev, U, C, cr = demo_state(); s = min(SIM["slot"], E.N - 1); live = []
    for e in ev:
        if r.session["role"] == "resident" and e["id"] != r.session["ev"]: continue
        st, kw, ss = SIM["st"].get(e["id"], ("idle", 0, 0)); w = E.why(e, ss, C[1], c) if st == "paused" else None
        live.append(dict(id=e["id"], flat=e["flat"], soc=SIM.get("dep", {}).get(e["id"]) if st == "travelling" else SIM["soc"].get(e["id"], e["soc0"]), gone=st == "travelling" and ss >= e["ready"], state=st, kw=round(kw, 1), why=w, tgt=e["tgt"], left=max(0, round((e["tgt"] - SIM["soc"].get(e["id"], e["soc0"])) * e["bat"] / e["mk"], 1)) if st != "travelling" else None))
    return dict(on=SIM["on"], slot=SIM["slot"], clock=E.hhmm(min(SIM["slot"], E.N - 1)), started=SIM["run"] > 0, live=live, board=("USB" if esp32.PORTS else "MQTT" if esp32.MQTT_NODES else "fake"), engine=E.ENGINE, base=round(b[s]), cap=round(c["limit"] * c["margin"]))

@app.get("/healthz")           # set this as the Health Check Path on Render
def healthz(): return dict(ok=True)

from fastapi.staticfiles import StaticFiles
init(); log("database ready")
if os.path.isdir(f"{HERE}/static"): app.mount("/", StaticFiles(directory=f"{HERE}/static", html=True))
else: log("WARNING: static/ folder not found, front end will not be served")
if os.environ.get("SECRET_KEY") is None: log("WARNING: SECRET_KEY not set, using the insecure default")
if __name__ == "__main__":
    import uvicorn; uvicorn.run(app, host="0.0.0.0" if "PORT" in os.environ else "127.0.0.1", port=int(os.environ.get("PORT", 8000)))
