"""Adapter: runs Yash's CapacityConstrainedScheduler behind the same schedule() contract as engine.py.
Uses the copy of his scheduler in vendor/src (set YASH_REPO to use a different copy). ENGINE=simple turns it off.
Contract in:  evs (our EV rows), c (settings), base (kW per slot).  Out: (K, L, unmet) = kW per EV per slot, total load, EVs short of target."""
import os, sys
sys.path.insert(0, os.environ.get("YASH_REPO") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))   # default: the copy in vendor/
from src import CapacityConstrainedScheduler, GridContext
from src.models import EVSession
from src.data_generator import generate_tod_tariff_profile
import csv
H = 96                                     # his horizon: 96 slots of 15 min from 18:00 (we show the first N)
def hm(s): m = 1080 + (s % H) * 15; return f"{(m // 60) % 24:02d}:{m % 60:02d}"

def tariff():                              # optional data/electricity_tariffs.csv (columns hour, tod_tariff_inr), else his default tiers
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "electricity_tariffs.csv")
    if os.path.exists(p):
        with open(p) as f: m = {int(r["hour"]): float(r["tod_tariff_inr"]) for r in csv.DictReader(f)}
        return [m.get((18 + s // 4) % 24, 7.0) for s in range(H)]
    return generate_tod_tariff_profile(start_hour=18)

def schedule(evs, c, base, coord, simple):
    if not coord: return simple(evs, c, base, False)          # baseline (charge at once) stays our own simple rule
    # His LP treats "urgent" as higher priority, not "charge now" (cost = tariff - alpha*urgency, same for every slot of one EV).
    # So Strict/Boost EVs are placed first by our rule (as early as possible); his LP then schedules the others in what is left.
    strict = [e for e in evs if e["mode"] == 0 or e["boost"]]; evs_lp = [e for e in evs if e not in strict]
    K, L, unmet = simple(strict, c, base, True) if strict else ({}, list(base), {})
    if not evs_lp: return K, L, unmet
    base = L
    N, b96 = len(base), (list(base) + [base[-1]] * H)[:H]
    fleet = [EVSession(session_id=f"EV{e['id']}", node_id=f"ESP32_EV_{e['id']:02d}", vehicle_model=e["flat"], battery_capacity_kwh=e["bat"],
                       arrival_slot=e["plug"], departure_slot=e["ready"], arrival_time_str=hm(e["plug"]), departure_time_str=hm(e["ready"]),
                       initial_soc=e["soc0"], target_soc=e["tgt"], max_charge_power_kw=e["mk"], charging_efficiency=1.0,
                       flexibility_opt_in=(e["mode"] > 0 and not e["boost"]), v2b_enabled=False) for e in evs_lp]   # Balanced and Flexible -> his flexible sessions
    grid = GridContext(sanctioned_limit_kw=c["limit"] * c["margin"], base_load_forecast_kw=b96, solar_generation_kw=[0.0] * H,
                       tod_tariff=tariff(), flexibility_credit_rate=1.5)
    rep = CapacityConstrainedScheduler(alpha_urgency=6.0, shortfall_penalty=10000.0, time_step_hours=0.25, start_hour=18).compute_schedule(grid, fleet)
    L = list(base)
    for e in evs_lp:
        s = rep.ev_schedules[f"EV{e['id']}"]; K[e["id"]] = list(s.power_profile_kw[:N])
        for i in range(N): L[i] += K[e["id"]][i]
        if not s.is_target_met: unmet[e["id"]] = max(s.deficit_kwh, 0.1)
    return K, L, unmet
