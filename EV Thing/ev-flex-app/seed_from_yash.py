"""Fill this app's database with the EV fleet from Yash's pipeline (his online-data-grounded sessions).
Usage:  YASH_REPO=/path/to/his/repo python seed_from_yash.py [online]     (then start the app; optionally ENGINE=yash)"""
import os, sys
import app                                                   # creates ev.db first (uses absolute paths)
repo = os.environ["YASH_REPO"]; sys.path.insert(0, repo); os.chdir(repo)
if "online" in sys.argv[1:]:                                  # sessions sampled from the real online dataset (needs pandas, downloads once)
    from src.online_data_fetcher import OnlineDataFetcher
    fleet = OnlineDataFetcher().generate_grounded_sessions(num_sessions=8, esp32_nodes_count=4, start_hour=18)
else:                                                         # his default 8-EV apartment fleet (ESP32_EV_01..04 + 4 more)
    from src.data_generator import generate_default_ev_fleet
    fleet = generate_default_ev_fleet(18)
for t in ("evs", "ledger"): app.run(f"delete from {t}")
app.run("delete from users where role='resident'")
for i, s in enumerate(fleet, 1):
    plug = 0 if s.arrival_slot >= 80 else min(s.arrival_slot, 40)   # 17:xx arrivals wrap to slot 92+; treat as 18:00
    ready = max(44, min(56, s.departure_slot)); ready -= ready % 2    # our ready-by choices are 05:00 to 08:00 in 30-min steps
    flat = f"{'ABC'[i % 3]}-{200 + i}"
    app.run("insert into evs values(?,?,?,?,?,?,?,?,?,0)", i, flat, s.battery_capacity_kwh, s.max_charge_power_kw, s.initial_soc, s.target_soc, plug, ready, 2 if s.flexibility_opt_in else 0)
    app.run("insert into users(username,pw,role,ev_id) values(?,?, 'resident',?)", flat.replace("-", "").lower(), app.hp("ev@1234"), i)
    app.run("insert into ledger(ev_id,type,credits,status,note) values(?,'ADJUST',30,'Available','Starter credits')", i)
print(f"Seeded {len(fleet)} EVs from {repo}")
