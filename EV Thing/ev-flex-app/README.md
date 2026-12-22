# EV Flex: Society Charging Manager

A web app for apartment societies (RWAs) that lets residents charge their EVs without overloading the building's sanctioned electrical limit, and rewards residents who are flexible about *when* they charge.

* **Residents** plan a charge (target %, ready-by time, flexibility mode), see tonight's schedule and why charging paused, and earn credits.
* **The RWA / building manager** sees building load against the sanctioned limit, compares uncoordinated vs coordinated charging, tests how many chargers the building can host, and manages the credit pool.
* **Demo mode** plays one whole night in compressed time (1 hour = 10 seconds) with virtual ESP32 boards reporting their SOC live.

Part of the *EV Flexibility & Building Capacity Management System* (DFP-31). This repository is the **app layer**: screens, login, database, credits and the demo. The scheduling optimizer is a copy of the team's scheduler kept in `vendor/` so the app runs on its own.

---

## Quick start

You need **Python 3.10 or newer** (tested on 3.12). Nothing else.

```bash
git clone <your-repo-url> ev-flex-app
cd ev-flex-app

# optional but recommended: a virtual environment
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate

pip install -r requirements.txt
python app.py
```

Open **http://127.0.0.1:8000** in a browser.

The first start creates everything it needs: `ev.db` (SQLite database with assumed starter data) and `data/base_load.csv` (an assumed building load curve).

To open it from a phone on the same Wi-Fi:

```bash
uvicorn app:app --host 0.0.0.0 --port 8000
```

then browse to `http://<your-computer-ip>:8000`.

### Logins (assumed starter data)

| Role | Username | Password |
|---|---|---|
| RWA admin | `rwa` | `rwa@123` |
| Residents (8 EVs) | `a201`, `b202`, `c203`, `a204`, `b205`, `c206`, `a207`, `b208` | `ev@1234` |

These are demo passwords. **Change them and set a real `SECRET_KEY` before any real use** (see [Security](#security-notes)).

### Reset everything

Stop the app, delete `ev.db`, start again.

---

## 5-minute demo script

1. Log in as `rwa`. **Dashboard**: the red line (everyone charges at once) goes over the dashed limit; the green line (scheduler) stays under it. The shaded band is the peak hours.
2. **Hosting**: drag the charger slider and watch the verdict move between *Safe*, *Marginal* and *Upgrade needed*.
3. **Demo**: press **Run the night**. The clock, the chart cursor and the virtual boards (SOC bars, charging or paused) update live.
4. **Schedule**: charge/pause bar for every EV with the reason for each pause.
5. Log out, log in as `b202`. **My EV**: change the target or mode and see *Target OK / At risk* and the credit estimate. **Wallet**: balance, history, **Boost**, **Redeem**.
6. Back as `rwa`, **Credits**: the ledger, the per-credit value and a logged reversal.

---

## Input checks

The screens block negative numbers, and the server rejects out-of-range values when settings, scenarios, EVs or CSV files are saved. Demo controls are in **RWA > Demo**; **Add an EV** (flat number such as `B-209`) is in **RWA > Schedule**.

## Features

| Group | Feature | Where |
|---|---|---|
| A. Building dashboard | Load vs limit chart (base load from CSV, limit and safety-margin lines, violation count) | RWA > Dashboard |
| | Settings: limit, safety margin, peak hours | RWA > Dashboard |
| | Uncoordinated vs coordinated comparison on one chart | RWA > Dashboard |
| B. EV screens | Add EV and plan charge (battery, max kW, SOC, target, ready-by) with *Target OK / At risk* | Resident > My EV, RWA > Schedule |
| | Flexibility mode (Strict / Balanced / Flexible) with live credit estimate | Resident > My EV |
| | Live SOC, state and time to target | Resident > My EV |
| C. Schedule and simulator | Charge/pause timeline per EV with a reason for each pause | RWA > Schedule, Resident > My EV |
| | Hosting simulator (charger slider, *Safe / Marginal / Upgrade needed*) | RWA > Hosting |
| D. Credits | Credit calculation (baseline minus actual, times stress weight) | backend |
| | Wallet and history (one ledger row per event) | Resident > Wallet |
| | Boost (spend credits for priority, limited per night) | Resident > Wallet |
| E. Backend | SQLite database and CSV load profile | `ev.db`, `data/` |
| | Scheduler (stays under the limit, 15-minute slots) | `engine.py`, `yash_engine.py` |
| | ESP32 link (USB serial or MQTT) with a built-in fake board | `esp32.py` |
| F. Demo mode | Scenario controls: EV count, limit, base load %, flexibility mix | RWA > Demo |
| | Compressed-time run, 1 hour = 10 s | RWA > Demo |

Not included: notifications, PDF reports, screens for credit weights, rescheduling when someone leaves early, real V2B payouts, Wi-Fi/MQTT as the default link.

---

## How it works

```mermaid
flowchart LR
  subgraph Inputs
    A[data/base_load.csv<br/>or rwa_user_predictions_24h.json]
    B[EVs: typed by residents,<br/>seeded, or imported CSV]
    C[Settings typed by RWA:<br/>limit, margin, peak hours]
    D[data/electricity_tariffs.csv<br/>optional]
  end
  subgraph Backend [FastAPI backend]
    E[engine.py<br/>scheduler + credits + hosting]
    F[(ev.db SQLite:<br/>EVs, users, ledger, settings)]
    G[Demo clock<br/>1 h = 10 s]
  end
  H[esp32.py<br/>fake board / USB / MQTT]
  I[Browser: Resident and RWA screens]
  A --> E
  B --> F
  C --> F
  D --> E
  F --> E
  E --> G
  G <--> H
  E --> I
  F --> I
  H --> I
```

### Scheduler

All times are **15-minute slots from 18:00 to 08:00** (56 slots).

* **Baseline:** every EV charges at full power the moment it plugs in. This is what "uncoordinated" means and it is the reference for credits.
* **Coordinated:** the building may use at most `limit x safety margin`. **Strict** EVs (and boosted ones) are placed first, as early as possible. The other EVs (Balanced, Flexible) are scheduled by the optimizer in `vendor/src` (a linear program that minimizes tariff cost, with urgency priority and a hard capacity cap).
* **Fallback:** if the optimizer fails for any reason, a simple rule takes over (Balanced avoids peak hours, Flexible fills the lowest-load slots). Start with `ENGINE=simple` to force it.
* **Reason codes for a pause:** `LIMIT_NEAR` (building near its limit), `PEAK_AVOIDED` (moved out of peak hours), `DEFERRED_FLEX` (moved to a quieter slot), `DONE` (target reached).
* Flexibility never lowers an EV's target. Only the timing changes.

### Credits

* Credit = kWh moved out of the baseline, times a **stress weight**, summed over slots. No difference from baseline means no credit.
* Stress weight is 0 when the uncoordinated building load is under 70% of the limit and rises to 2 at 100%.
* Credits are posted to the ledger **after the EV departs with its target met**. Until then the wallet shows them as pending.
* Entries are never edited. The RWA can reverse an entry with a written reason, which creates a new ledger row.
* **Boost** costs 20 credits, once per EV per night, and the building allows 3 boosts per night.
* **Redeem** turns the whole balance into a rebate request. Rebate value: `pool = rebate share x monthly savings`, one credit = `pool / total credits`, capped at ₹5. The monthly savings figure (₹12,000) is a **placeholder** until real tariff data exists. Credits are points, never money inside the app.

### Demo clock and ESP32 boards

The demo clock is wall-clock time multiplied by a speed (1 hour = 10 s by default; 3 s and 1 s also available). The page polls every 1.5 s. Each 15-minute step, the backend sends every EV's state and kW to its board and reads the SOC back.

* Not plugged in or already departed: *travelling*, SOC drops 0.5% per step. (Each EV starts the night slightly higher so it arrives at its planned SOC.)
* Plugged in with power allocated: *charging*, SOC rises. Plugged in without power: *paused*, SOC unchanged.

---

## Inputs: where data comes from and how to use real data

| Input | Default (assumed) | Real data |
|---|---|---|
| Building load | `data/base_load.csv`, generated, made-up curve | Replace the file (columns `time,base_kw`, one row per 15 min from 18:00), or put `rwa_user_predictions_24h.json` (key `rwa_base_load`, 96 values) in `data/`, or set `BASE_JSON=/path/to/file.json` |
| EVs | 8 seeded EVs | **RWA > Schedule > Import EVs from CSV** (replaces current EVs, creates logins), or residents edit their own plan, or **Add an EV** |
| Tariff | Default tiers (₹10.50 peak 18-22, ₹4.50 night, ₹7.00 otherwise) | Put `data/electricity_tariffs.csv` in the folder, columns `hour,tod_tariff_inr` |
| Limit, margin | 100 kW, 90% | Dashboard > Settings |
| Peak hours | Found automatically from the building load (the busy stretch around the highest load) | Untick the box in Dashboard > Settings to type them |
| Savings and rebate share | ₹12,000, 50% (placeholder) | `config` table in `ev.db` (`savings`, `share`) |
| SOC and state | Built-in fake board | See [ESP32 link](#esp32-link) |

**EV CSV format** (same as the team's `ev_sessions.csv`):

```csv
session_id,node_id,vehicle_model,arrival_time,departure_time,initial_soc,target_soc,battery_capacity_kwh,max_charge_power_kw,flexibility_opt_in,v2b_enabled
SESS_01,ESP32_EV_01,Tata Nexon EV Max,18:30,07:30,0.35,0.85,40.5,7.2,1,0
```

`flexibility_opt_in` 1 = Flexible, 0 = Strict. Ready-by times are snapped to the 05:00-08:00 choices the screens offer. After an import, logins are the flat name without the dash in lowercase (B-201 becomes `b201`), password `ev@1234`.

To load the team's default 8-EV fleet instead, run `python seed_from_yash.py` (pass `online` for sessions sampled from the open EV dataset; this needs the team's full repo, set `YASH_REPO=/path/to/it`).

---

## ESP32 link

By default every EV uses a built-in **fake board** with the same behavior as the hardware, so the demo always runs. The Demo tab shows `ESP32 link: fake`, `USB` or `MQTT`.

**USB serial** (as in the project spec): edit `esp32.py`

```python
PORTS = {1: "COM3", 2: "/dev/ttyUSB0"}      # EV id -> port
```

`pip install pyserial`. One JSON object per line, 115200 baud:

```
backend -> board: {"ev":1,"state":"charging","kw":7.4,"bat":60,"dt_h":0.25}
board   -> backend: {"ev":1,"soc":0.53}
```

The board changes SOC: up when charging, unchanged when paused, down 0.5% per step when travelling.

**MQTT** (topics used by the team's firmware): edit `esp32.py`

```python
MQTT_NODES = {1: "ESP32_EV_01"}
BROKER = "localhost"
```

`pip install paho-mqtt`. The app publishes to `apartment/ev/{node}/command` (`allocated_power_kw`, `action` = `CHARGE` or `IDLE`) and reads `current_soc` from `apartment/ev/{node}/telemetry`. Any EV without a port or node uses the fake board. A missing or unreachable board also falls back to the fake board, so it cannot stop the demo.

> Hardware has not been tested in this repository (no board was available while building it). If the firmware simulates battery time in real seconds, it needs a time-scale setting to follow the compressed demo clock.

---

## Project structure

```
ev-flex-app/
├── app.py               FastAPI app: login, database, API routes, demo clock
├── engine.py            Calculations: CSV load, simple scheduler, credits, hosting simulator, engine switch
├── yash_engine.py       Adapter that runs the LP optimizer in vendor/ behind the same interface
├── esp32.py             ESP32 link: fake board, USB serial board, MQTT board
├── seed_from_yash.py    Optional: load the team's EV fleet into the database
├── static/index.html    The whole front end (plain HTML and JavaScript, no build step)
├── vendor/src/          Copy of the team's scheduler code (models, optimizer, urgency, ledger)
├── data/                Created on first run: base_load.csv (and your own files)
├── ev.db                Created on first run: SQLite database
├── requirements.txt
└── README.md
```

### Database tables (`ev.db`)

| Table | Holds |
|---|---|
| `users` | username, hashed password, role (`rwa` or `resident`), linked EV |
| `evs` | flat, battery kWh, max kW, current and target SOC, plug-in and ready-by slot, mode, boost flag |
| `ledger` | one row per credit event: time, EV, type (`DEFER`, `BOOST`, `REBATE`, `ADJUST`), kWh, average weight, credits (+/-), status, schedule id, note |
| `config` | limit, margin, peak hours, base-load scale, rebate share, savings, boost cost and limit |

### API (all under `/api`, JSON)

| Method and path | Who | Purpose |
|---|---|---|
| `POST /login`, `POST /logout`, `GET /me` | all | session login (cookie) |
| `GET /overview` | RWA | base, uncoordinated and coordinated load, per-EV schedule rows, credit pool |
| `POST /settings` | RWA | limit, margin, peak hours, base-load scale |
| `GET /hosting?n=20` | RWA | hosting simulator verdict for n chargers |
| `POST /scenario` | RWA | set EV count, limit, base load %, flexibility mix |
| `POST /evs`, `POST /import/ev-sessions` | RWA | add one EV, or import a CSV |
| `GET /ledger`, `POST /ledger/reverse` | RWA | view ledger, reverse an entry with a reason |
| `POST /sim/start`, `POST /sim/stop` | RWA | demo run (`spd` = seconds per simulated hour) |
| `GET /status` | all | live clock, SOC, state per EV (residents see only their own) |
| `GET /me/ev`, `POST /me/ev` | resident | own EV, plan check, schedule, wallet; save plan |
| `POST /me/boost`, `POST /me/redeem` | resident | spend credits |

FastAPI also serves interactive API docs at `http://127.0.0.1:8000/docs`.

---

## Configuration

| Environment variable | Default | Meaning |
|---|---|---|
| `SECRET_KEY` | `dev-only-change-me` | Signs login cookies. **Set your own.** |
| `ENGINE` | `lp` | `simple` forces the simple scheduler instead of the optimizer |
| `BASE_JSON` | none | Path to a `rwa_user_predictions_24h.json` for the building load |
| `YASH_REPO` | `vendor/` | Use a different copy of the scheduler code (folder that contains `src/`) |

Run one server process only. The demo clock and board state live in memory.

---

## Security notes

* Demo passwords are public in this README. Change them (or recreate users) before real use.
* Set `SECRET_KEY` to a long random string, and serve over HTTPS if exposed beyond your own network.
* Passwords are stored as salted PBKDF2-SHA256 hashes. Role checks are enforced on the server for every route.
* There is no rate limiting or password-reset flow in this prototype.

---

## Assumptions and limitations

* The building load, the EV list, the tariff tiers and the savings figure are **assumed** until real data is provided. Rupee values are illustrative.
* The planning window is one night (18:00-08:00). Daytime charging is not modeled.
* The optimizer treats Balanced and Flexible the same way; the difference between them only exists in the fallback scheduler.
* Credits use the simple rule above. No reliability score, per-month cap or expiry job yet.
* No notifications, reports or PDF export. Real V2B is not implemented.
* Hardware boards are untested here (see ESP32 link).

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `ModuleNotFoundError` | Run `pip install -r requirements.txt` in the same environment you start the app from |
| Port 8000 already in use | `uvicorn app:app --port 8001` |
| Logged out unexpectedly | Normal after changing `SECRET_KEY` or restarting with a different key; log in again |
| "Wrong username or password" for an imported EV | Username is the flat without the dash, lowercase (`b201`); password `ev@1234` |
| Wrong or odd data after experiments | Stop the app, delete `ev.db`, start again |
| Demo shows `ESP32 link: fake` but you wired a board | Check the port in `esp32.py`, that `pyserial` is installed, and that no other program holds the port |

---

## Credits

Built by the DFP-31 team (IIITDM Jabalpur). App layer (screens, login, database, credits, demo): Alok Karn. The scheduling code in `vendor/src` is copied from the team's scheduler repository and keeps that project's license and authorship.

## Deploying on Render

Start command `python app.py`, health check `/healthz`, set `SECRET_KEY`, run one instance. Free services sleep after 15 idle minutes and lose local files (including `ev.db`) on sleep, restart or redeploy. To keep data, use a paid service with a persistent disk and set `DB_PATH` to a file on it, for example `/var/data/ev.db`.
