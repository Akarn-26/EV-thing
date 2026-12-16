"""
Data models and dataclasses for the EV Scheduling & Building Capacity Management System.
"""

from dataclasses import dataclass, field
from typing import List, Dict, Optional


@dataclass
class EVSession:
    """Represents a single EV charging session."""
    session_id: str
    node_id: str                       # Hardware node ID, e.g. 'ESP32_EV_01'
    vehicle_model: str                 # e.g. 'Tata Nexon EV Max', 'MG ZS EV'
    battery_capacity_kwh: float        # Total usable pack capacity
    arrival_slot: int                  # 0 to 95 (15-min intervals)
    departure_slot: int                # 0 to 95
    arrival_time_str: str              # e.g. '18:00'
    departure_time_str: str            # e.g. '07:30' (next day)
    initial_soc: float                 # 0.0 to 1.0 (e.g. 0.35)
    target_soc: float                  # 0.0 to 1.0 (e.g. 0.85)
    max_charge_power_kw: float         # e.g. 7.4 kW
    charging_efficiency: float = 0.92  # AC-to-DC conversion efficiency
    flexibility_opt_in: bool = True    # True = Flexible (accepts throttling for credits), False = Urgent
    v2b_enabled: bool = False          # True if vehicle consents to discharge during extreme peaks
    v2b_min_soc: float = 0.30          # Floor SOC for V2B

    @property
    def energy_requested_kwh(self) -> float:
        """Energy required from the charger to reach target SOC."""
        delta_soc = max(0.0, self.target_soc - self.initial_soc)
        return (delta_soc * self.battery_capacity_kwh) / self.charging_efficiency

    @property
    def dwell_slots(self) -> int:
        """Total slots the vehicle remains plugged in."""
        if self.departure_slot >= self.arrival_slot:
            return self.departure_slot - self.arrival_slot
        # Wraparound across midnight
        return (96 - self.arrival_slot) + self.departure_slot


@dataclass
class GridContext:
    """Contextual grid, base load, and pricing parameters."""
    sanctioned_limit_kw: float = 100.0           # Transformer / contract capacity
    base_load_forecast_kw: List[float] = field(default_factory=list)  # 96 slots
    solar_generation_kw: List[float] = field(default_factory=list)    # 96 slots
    tod_tariff: List[float] = field(default_factory=list)             # ₹/kWh per slot
    flexibility_credit_rate: float = 1.50                             # ₹/kWh-flex deferred


@dataclass
class EVSchedule:
    """Computed charging timetable and power profile for a single EV."""
    session_id: str
    node_id: str
    vehicle_model: str
    energy_requested_kwh: float
    energy_delivered_kwh: float
    initial_soc: float
    target_soc: float
    final_soc: float
    slack_hours: float
    urgency_score: float
    flexibility_opt_in: bool
    charging_slots: List[int]                  # Indices of slots where power > 0
    power_profile_kw: List[float]              # Power allocation for each of the 96 slots
    start_time_str: Optional[str] = None       # First slot when charging begins
    completion_time_str: Optional[str] = None  # Slot when required SOC is reached
    total_charging_hours: float = 0.0
    credits_earned: float = 0.0
    is_target_met: bool = True
    deficit_kwh: float = 0.0


@dataclass
class ScheduleReport:
    """System-level performance report and aggregate power profiles."""
    horizon_slots: int
    time_step_hours: float
    sanctioned_limit_kw: float
    base_load_kw: List[float]
    solar_pv_kw: List[float]
    ev_total_power_kw: List[float]
    net_building_load_kw: List[float]
    peak_load_kw: float
    peak_reduction_vs_uncoordinated_kw: float
    max_utilization_pct: float
    violations_count: int
    total_ev_energy_kwh: float
    total_credits_disbursed_inr: float
    all_targets_met: bool
    ev_schedules: Dict[str, EVSchedule] = field(default_factory=dict)
