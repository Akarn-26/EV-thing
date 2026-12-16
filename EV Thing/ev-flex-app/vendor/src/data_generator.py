"""
Data Generator and Loader for Building Base Load, EV Charging Sessions, and Grid Context.
Grounds synthetic inputs in the IIT Bombay residential smart meter dataset and Caltech ACN-Data patterns.
"""

import json
import math
from typing import List, Tuple
from .models import EVSession, GridContext


def slot_to_time(slot_idx: int, start_hour: int = 18) -> str:
    """
    Converts a 15-minute slot index (0 to 95) to 'HH:MM' string.
    Default start_hour is 18 (6:00 PM), corresponding to residential evening arrival.
    """
    total_minutes = (start_hour * 60 + slot_idx * 15) % (24 * 60)
    hh = total_minutes // 60
    mm = total_minutes % 60
    return f"{hh:02d}:{mm:02d}"


def time_to_slot(time_str: str, start_hour: int = 18) -> int:
    """
    Converts 'HH:MM' string to slot index (0 to 95) relative to start_hour.
    """
    hh, mm = map(int, time_str.split(":"))
    req_minutes = hh * 60 + mm
    start_minutes = start_hour * 60
    diff = (req_minutes - start_minutes) % (24 * 60)
    return diff // 15


def generate_base_load_profile(sanctioned_limit_kw: float = 100.0, start_hour: int = 18) -> List[float]:
    """
    Synthesizes a realistic 24-hour building base load profile (96 slots of 15 min).
    Models Indian urban residential dynamics:
      - Evening peak (18:00 - 22:30): ACs, lighting, cooking (~70 - 82 kW)
      - Late night base (00:00 - 05:30): Baseline fans, fridge, night ACs (~35 - 45 kW)
      - Morning peak (06:30 - 09:30): Water geysers, pumps, kitchen appliances (~65 - 75 kW)
      - Afternoon lull (11:00 - 16:30): Residents away at work/school (~38 - 48 kW)
    """
    base_load = []
    for slot in range(96):
        time_str = slot_to_time(slot, start_hour)
        hh, mm = map(int, time_str.split(":"))
        clock_hour = hh + mm / 60.0

        # Construct realistic diurnal multi-peak profile
        if 18.0 <= clock_hour < 22.5:
            # Evening high peak: 70 - 82 kW
            t_norm = (clock_hour - 18.0) / 4.5
            kw = 70.0 + 12.0 * math.sin(math.pi * t_norm)
        elif 22.5 <= clock_hour < 24.0:
            # Evening ramp-down: 70 -> 45 kW
            t_norm = (clock_hour - 22.5) / 1.5
            kw = 70.0 - 25.0 * t_norm
        elif 0.0 <= clock_hour < 6.0:
            # Deep night minimum: 36 - 42 kW
            kw = 38.0 + 4.0 * math.sin(clock_hour)
        elif 6.0 <= clock_hour < 9.5:
            # Morning domestic peak: 62 - 76 kW
            t_norm = (clock_hour - 6.0) / 3.5
            kw = 60.0 + 16.0 * math.sin(math.pi * t_norm)
        elif 9.5 <= clock_hour < 17.0:
            # Daytime working hours: 40 - 48 kW
            kw = 42.0 + 5.0 * math.sin((clock_hour - 9.5) * 0.4)
        else: # 17.0 <= clock_hour < 18.0
            # Pre-evening rise
            kw = 55.0 + 15.0 * (clock_hour - 17.0)

        # Ensure bounds within sanctioned capacity
        kw = round(max(30.0, min(sanctioned_limit_kw * 0.88, kw)), 2)
        base_load.append(kw)
    return base_load


def generate_solar_generation_profile(peak_solar_kw: float = 15.0, start_hour: int = 18) -> List[float]:
    """
    Generates a 96-slot solar rooftop generation profile (active 06:30 to 17:30).
    """
    pv_profile = []
    for slot in range(96):
        time_str = slot_to_time(slot, start_hour)
        hh, mm = map(int, time_str.split(":"))
        clock_hour = hh + mm / 60.0

        if 6.5 <= clock_hour <= 17.5:
            # Bell curve centered around 12:30 PM (12.5 h)
            width = 5.5
            gen = peak_solar_kw * math.exp(-((clock_hour - 12.5) ** 2) / (2 * (width / 2.5) ** 2))
            pv_profile.append(round(max(0.0, gen), 2))
        else:
            pv_profile.append(0.0)
    return pv_profile


def generate_tod_tariff_profile(start_hour: int = 18) -> List[float]:
    """
    Generates Time-of-Day (ToD) tariff in ₹/kWh for each 15-minute slot.
    Tariff tiers based on Indian DISCOM residential ToD schedules:
      - Peak Hours (18:00 - 22:00): ₹10.50 / kWh
      - Normal Hours (06:00 - 18:00): ₹7.00 / kWh
      - Off-Peak / Solar / Night Hours (22:00 - 06:00): ₹4.50 / kWh
    """
    tariffs = []
    for slot in range(96):
        time_str = slot_to_time(slot, start_hour)
        hh, mm = map(int, time_str.split(":"))
        clock_hour = hh + mm / 60.0

        if 18.0 <= clock_hour < 22.0:
            tariffs.append(10.50)
        elif 22.0 <= clock_hour or clock_hour < 6.0:
            tariffs.append(4.50)
        else:
            tariffs.append(7.00)
    return tariffs


def generate_default_ev_fleet(start_hour: int = 18) -> List[EVSession]:
    """
    Generates a representative fleet of EV sessions for an apartment building.
    Explicitly includes:
      - 4 dedicated hardware nodes: ESP32_EV_01, ESP32_EV_02, ESP32_EV_03, ESP32_EV_04
      - 4 additional residential vehicles (EV_05 to EV_08) to simulate realistic building contention.
    """
    fleet_specs = [
        # 1. ESP32 Node 1: Tata Nexon EV Max (Flexible, overnight arrival)
        {
            "session_id": "SESS_01",
            "node_id": "ESP32_EV_01",
            "vehicle_model": "Tata Nexon EV Max",
            "battery_capacity_kwh": 40.5,
            "arrival_time": "18:30",
            "departure_time": "07:30",
            "initial_soc": 0.35,
            "target_soc": 0.85,
            "max_charge_power_kw": 7.2,
            "flexibility_opt_in": True,
            "v2b_enabled": False,
        },
        # 2. ESP32 Node 2: MG ZS EV (Urgent, evening arrival)
        {
            "session_id": "SESS_02",
            "node_id": "ESP32_EV_02",
            "vehicle_model": "MG ZS EV",
            "battery_capacity_kwh": 50.3,
            "arrival_time": "19:00",
            "departure_time": "06:30",
            "initial_soc": 0.25,
            "target_soc": 0.85,
            "max_charge_power_kw": 7.4,
            "flexibility_opt_in": False, # URGENT
            "v2b_enabled": False,
        },
        # 3. ESP32 Node 3: Mahindra XUV400 (Flexible, later arrival)
        {
            "session_id": "SESS_03",
            "node_id": "ESP32_EV_03",
            "vehicle_model": "Mahindra XUV400",
            "battery_capacity_kwh": 39.4,
            "arrival_time": "20:00",
            "departure_time": "08:30",
            "initial_soc": 0.40,
            "target_soc": 0.90,
            "max_charge_power_kw": 7.2,
            "flexibility_opt_in": True,
            "v2b_enabled": False,
        },
        # 4. ESP32 Node 4: Ather 450X 2W Scooter (Urgent, early morning departure)
        {
            "session_id": "SESS_04",
            "node_id": "ESP32_EV_04",
            "vehicle_model": "Ather 450X (2W)",
            "battery_capacity_kwh": 3.7,
            "arrival_time": "18:45",
            "departure_time": "06:00",
            "initial_soc": 0.20,
            "target_soc": 0.95,
            "max_charge_power_kw": 1.5,
            "flexibility_opt_in": False, # URGENT
            "v2b_enabled": False,
        },
        # 5. EV 05: Tata Tiago EV (Flexible)
        {
            "session_id": "SESS_05",
            "node_id": "EV_05",
            "vehicle_model": "Tata Tiago EV",
            "battery_capacity_kwh": 24.0,
            "arrival_time": "19:30",
            "departure_time": "08:00",
            "initial_soc": 0.30,
            "target_soc": 0.80,
            "max_charge_power_kw": 3.3,
            "flexibility_opt_in": True,
            "v2b_enabled": False,
        },
        # 6. EV 06: Ola S1 Pro 2W (Flexible)
        {
            "session_id": "SESS_06",
            "node_id": "EV_06",
            "vehicle_model": "Ola S1 Pro (2W)",
            "battery_capacity_kwh": 4.0,
            "arrival_time": "18:15",
            "departure_time": "07:15",
            "initial_soc": 0.25,
            "target_soc": 0.90,
            "max_charge_power_kw": 2.2,
            "flexibility_opt_in": True,
            "v2b_enabled": False,
        },
        # 7. EV 07: Tata Nexon EV (Flexible, late arrival)
        {
            "session_id": "SESS_07",
            "node_id": "EV_07",
            "vehicle_model": "Tata Nexon EV",
            "battery_capacity_kwh": 40.5,
            "arrival_time": "21:15",
            "departure_time": "09:00",
            "initial_soc": 0.45,
            "target_soc": 0.85,
            "max_charge_power_kw": 7.2,
            "flexibility_opt_in": True,
            "v2b_enabled": False,
        },
        # 8. EV 08: MG ZS EV (Urgent, high energy need)
        {
            "session_id": "SESS_08",
            "node_id": "EV_08",
            "vehicle_model": "MG ZS EV",
            "battery_capacity_kwh": 50.3,
            "arrival_time": "21:30",
            "departure_time": "07:00",
            "initial_soc": 0.30,
            "target_soc": 0.85,
            "max_charge_power_kw": 7.4,
            "flexibility_opt_in": False, # URGENT
            "v2b_enabled": False,
        },
    ]

    sessions = []
    for spec in fleet_specs:
        arr_slot = time_to_slot(spec["arrival_time"], start_hour)
        dep_slot = time_to_slot(spec["departure_time"], start_hour)
        sess = EVSession(
            session_id=spec["session_id"],
            node_id=spec["node_id"],
            vehicle_model=spec["vehicle_model"],
            battery_capacity_kwh=spec["battery_capacity_kwh"],
            arrival_slot=arr_slot,
            departure_slot=dep_slot,
            arrival_time_str=spec["arrival_time"],
            departure_time_str=spec["departure_time"],
            initial_soc=spec["initial_soc"],
            target_soc=spec["target_soc"],
            max_charge_power_kw=spec["max_charge_power_kw"],
            charging_efficiency=0.92,
            flexibility_opt_in=spec["flexibility_opt_in"],
            v2b_enabled=spec.get("v2b_enabled", False),
        )
        sessions.append(sess)
    return sessions


def build_default_test_environment(sanctioned_limit_kw: float = 100.0, start_hour: int = 18) -> Tuple[GridContext, List[EVSession]]:
    """Builds and returns the complete test environment (GridContext + EV Fleet)."""
    base_load = generate_base_load_profile(sanctioned_limit_kw, start_hour)
    pv_load = generate_solar_generation_profile(15.0, start_hour)
    tod_tariff = generate_tod_tariff_profile(start_hour)
    
    grid = GridContext(
        sanctioned_limit_kw=sanctioned_limit_kw,
        base_load_forecast_kw=base_load,
        solar_generation_kw=pv_load,
        tod_tariff=tod_tariff,
        flexibility_credit_rate=1.50
    )
    fleet = generate_default_ev_fleet(start_hour)
    return grid, fleet


def save_test_dataset_to_disk(filepath_prefix: str = "data/"):
    """Serializes the test environment to JSON files in the data directory."""
    grid, fleet = build_default_test_environment()
    
    # Save Grid & Base Load
    grid_dict = {
        "sanctioned_limit_kw": grid.sanctioned_limit_kw,
        "flexibility_credit_rate_inr_per_kwh": grid.flexibility_credit_rate,
        "base_load_forecast_kw": grid.base_load_forecast_kw,
        "solar_generation_kw": grid.solar_generation_kw,
        "tod_tariff_inr_per_kwh": grid.tod_tariff,
    }
    with open(f"{filepath_prefix}grid_context_24h.json", "w") as f:
        json.dump(grid_dict, f, indent=2)

    # Save Fleet Sessions
    fleet_dict = [
        {
            "session_id": s.session_id,
            "node_id": s.node_id,
            "vehicle_model": s.vehicle_model,
            "battery_capacity_kwh": s.battery_capacity_kwh,
            "arrival_time": s.arrival_time_str,
            "departure_time": s.departure_time_str,
            "arrival_slot": s.arrival_slot,
            "departure_slot": s.departure_slot,
            "initial_soc": s.initial_soc,
            "target_soc": s.target_soc,
            "energy_requested_kwh": round(s.energy_requested_kwh, 2),
            "max_charge_power_kw": s.max_charge_power_kw,
            "flexibility_opt_in": s.flexibility_opt_in,
            "v2b_enabled": s.v2b_enabled
        }
        for s in fleet
    ]
    with open(f"{filepath_prefix}ev_sessions.json", "w") as f:
        json.dump(fleet_dict, f, indent=2)

    print(f"Generated test datasets successfully in {filepath_prefix}")
