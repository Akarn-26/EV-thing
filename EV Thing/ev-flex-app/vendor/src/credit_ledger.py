"""
Flexibility Credit Ledger.
Accounts for flexibility rewards earned by residents when their charging is throttled
or shifted away from high-demand/peak-tariff grid periods.
"""

from typing import List, Dict
from .models import EVSession, EVSchedule


class CreditLedger:
    """Computes and maintains flexibility credit balances for EV owners."""

    def __init__(self, credit_rate_inr: float = 1.50):
        """
        :param credit_rate_inr: ₹ credit awarded per kWh of charging demand deferred during peak periods.
        """
        self.credit_rate = credit_rate_inr

    def compute_credits_for_schedule(
        self,
        session: EVSession,
        power_profile: List[float],
        tod_tariff: List[float],
        base_load_profile: List[float],
        sanctioned_limit: float,
        dt_hours: float = 0.25,
    ) -> float:
        """
        Calculates flexibility credits for an individual session.
        Credits are awarded when:
          1. The driver opted into flexibility (flexibility_opt_in == True)
          2. The interval is a peak period (tariff >= ₹9.0/kWh or base load > 65% of transformer limit)
          3. The vehicle accepted a charging setpoint below its maximum rating (P_alloc < P_max)
        """
        if not session.flexibility_opt_in:
            return 0.0

        total_credits = 0.0
        peak_threshold_kw = sanctioned_limit * 0.65

        for slot, p_alloc in enumerate(power_profile):
            is_peak = (tod_tariff[slot] >= 9.0) or (base_load_profile[slot] >= peak_threshold_kw)
            if is_peak and session.arrival_slot <= slot < session.departure_slot:
                throttled_power_kw = max(0.0, session.max_charge_power_kw - p_alloc)
                energy_deferred_kwh = throttled_power_kw * dt_hours
                total_credits += energy_deferred_kwh * self.credit_rate

        return round(total_credits, 2)

    def generate_building_ledger_summary(
        self, fleet_schedules: Dict[str, EVSchedule]
    ) -> Dict[str, Dict[str, float]]:
        """
        Generates a summary of credits earned across the entire society.
        """
        summary = {}
        for sess_id, sched in fleet_schedules.items():
            summary[sess_id] = {
                "node_id": sched.node_id,
                "vehicle_model": sched.vehicle_model,
                "flexibility_opt_in": sched.flexibility_opt_in,
                "credits_earned_inr": sched.credits_earned,
                "energy_delivered_kwh": sched.energy_delivered_kwh,
            }
        return summary
