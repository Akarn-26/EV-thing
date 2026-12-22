"""All calculations: CSV load, scheduler (E2), credits (D1), hosting simulator (C2). 15-minute slots, 18:00 to 08:00."""
import csv, json, math, os, random, time
S, T0, N = 0.25, 18, 56

def hhmm(i): m = T0 * 60 + i * 15; return f"{(m // 60) % 24:02d}:{m % 60:02d}"

def make_csv(path):               # ASSUMED building load until Yash's dataset arrives (same columns: time, base_kw)
    with open(path, "w", newline="") as f:
        w = csv.writer(f); w.writerow(["time", "base_kw"])
        for i in range(N):
            h = T0 + i * S
            w.writerow([hhmm(i), round(28 + 42 * math.exp(-((h - 21) / 1.8) ** 2) + 10 * math.exp(-((h - 31) / 1.5) ** 2) + 1.5 * math.sin(i * 1.7), 1)])

def load_base(path, scale=1.0):
    j = os.environ.get("BASE_JSON") or os.path.join(os.path.dirname(path), "rwa_user_predictions_24h.json")
    if os.path.exists(j):         # Yash's pipeline output: {"user_predictions":..., "rwa_base_load":[96 kW values from 18:00]}
        v = [x * scale for x in json.load(open(j))["rwa_base_load"]]
    else:
        with open(path) as f: v = [float(r["base_kw"]) * scale for r in csv.DictReader(f)]
    return (v + [v[-1]] * N)[:N]

def gen(n, seed, mix=(.2, .3, .5)):   # ASSUMED EVs; mix = share of Strict / Balanced / Flexible
    r, out = random.Random(seed), []
    for i in range(n):
        m = r.random()
        out.append(dict(id=i + 1, flat=f"{'ABC'[i % 3]}-{201 + i}", bat=r.choice([30, 40, 60, 75]), mk=r.choice([3.3, 7.4, 7.4, 11]),
                        soc0=round(.1 + r.random() * .4, 2), tgt=.8, plug=r.randrange(0, 17), ready=44 + 2 * r.randrange(7),
                        mode=0 if m < mix[0] else 1 if m < mix[0] + mix[1] else 2, boost=0))
    return out

def inpeak(i, c):
    h, a, b = (T0 + i * S) % 24, c["peak_start"], c["peak_end"]
    return a <= h < b if a <= b else h >= a or h < b

def auto_peak(base):              # peak hours = the busy stretch around the highest building load
    lo, hi = min(base), max(base); th = lo + .6 * (hi - lo); a = b = base.index(hi)
    while a > 0 and base[a - 1] >= th: a -= 1
    while b < len(base) - 1 and base[b + 1] >= th: b += 1
    return (T0 * 4 + a) // 4 % 24, -(-(T0 * 4 + b + 1) // 4) % 24

def schedule_simple(evs, c, base, coord):
    """coord=False: baseline, everyone charges at full power on plug-in.
    coord=True: Strict/Boost first, then earliest departure; each EV fills slots under limit x margin.
    Strict = as early as possible. Balanced = avoids peak hours if it has slack. Flexible = lowest-load slots."""
    L, K, unmet, cap = list(base), {e["id"]: [0.0] * N for e in evs}, {}, c["limit"] * c["margin"]
    pr = lambda e: 0 if e["mode"] == 0 or e["boost"] else 1
    for e in (sorted(evs, key=lambda e: (pr(e), e["ready"])) if coord else evs):
        need, sl = max(0, e["tgt"] - e["soc0"]) * e["bat"], list(range(e["plug"], e["ready"]))
        if coord and pr(e) and e["mode"] == 1: sl.sort(key=lambda i: (inpeak(i, c), L[i], i))
        elif coord and pr(e): sl.sort(key=lambda i: (L[i], i))
        for i in sl:
            if need <= .001: break
            k = min(e["mk"], max(0, cap - L[i]) if coord else e["mk"], need / S)
            K[e["id"]][i] = k; L[i] += k; need -= k * S
        if need > .05: unmet[e["id"]] = round(need, 1)
    return K, L, unmet

def why(e, i, L, c):              # reason code for a pause
    if L[i] > c["limit"] * c["margin"] - 1: return "LIMIT_NEAR"
    return "PEAK_AVOIDED" if inpeak(i, c) and e["mode"] > 0 else "DEFERRED_FLEX"

def credits(evs, c, U, C):
    """D1: credits = (baseline - actual kWh) x stress weight, summed per slot. No gap, no credit.
    Stress weight: 0 below 70% of limit, 2 at 100% (from the uncoordinated load)."""
    out = {}
    for e in evs:
        cr = k = 0
        for i in range(N):
            d = max(0, U[0][e["id"]][i] - C[0][e["id"]][i]) * S
            cr += d * min(1, max(0, (U[1][i] / c["limit"] - .7) / .3)) * 2; k += d
        out[e["id"]] = dict(credits=round(cr), kwh=round(k, 1), w=round(cr / k, 2) if k else 0)
    return out

def per_credit(c, total): return min(5.0, c["share"] * c["savings"] / max(1, total))   # never pays more than saved

def _trial(n, c, base):
    ev = gen(n, 99); U, C = schedule(ev, c, base, False), schedule(ev, c, base, True)
    pk, missed, cap = max(C[1]), len(C[2]), c["limit"] * c["margin"]
    v = "Safe" if pk <= cap + .01 and not missed else "Marginal" if pk <= c["limit"] + .01 and missed <= max(1, n // 10) else "Upgrade needed"
    return v, U, C, pk, missed

def hosting(n, c, base):
    v, U, C, pk, missed = _trial(n, c, base)
    lo, hi = 0, 60                # largest charger count that is still Safe
    while lo < hi:
        m = (lo + hi + 1) // 2
        if _trial(m, c, base)[0] == "Safe": lo = m
        else: hi = m - 1
    return dict(verdict=v, peak=round(pk), uncoord_peak=round(max(U[1])), violations=sum(x > c["limit"] for x in U[1]), missed=missed,
                max_safe=lo, base=base, unco=U[1], coord=C[1], base_peak=round(max(base)), safe=round(c["limit"] * c["margin"]))

# Engine switch. Default: Yash's LP optimizer (copy kept in vendor/). Falls back to the simple rule if it fails.
# ENGINE=simple forces the simple rule. The optimizer is imported lazily (see warmup) so the web server can open its port first.
ENGINE = "simple" if os.environ.get("ENGINE", "lp") == "simple" else "lp"
_simple, _lp = schedule_simple, None

def _load_lp():
    global _lp
    if _lp is None:
        import yash_engine; _lp = yash_engine
    return _lp

def warmup():
    """Load the optimizer in a background thread right after startup."""
    global ENGINE
    if ENGINE == "simple": return
    t = time.time()
    try: _load_lp(); print(f"[engine] LP optimizer loaded in {time.time() - t:.1f}s", flush=True)
    except Exception as ex: ENGINE = "simple"; print(f"[engine] LP optimizer unavailable ({ex!r}); using simple scheduler", flush=True)

def schedule(evs, c, base, coord):
    global ENGINE
    if not coord or ENGINE == "simple": return _simple(evs, c, base, coord)
    try: lp = _load_lp()
    except Exception: ENGINE = "simple"; return _simple(evs, c, base, coord)
    try: return lp.schedule(evs, c, base, coord, _simple)
    except Exception: return _simple(evs, c, base, coord)
