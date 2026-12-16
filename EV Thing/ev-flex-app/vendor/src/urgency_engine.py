"""
Urgency & Slack-Time Calculation Engine.
Quantifies session urgency and priority weights according to Section 5.2 of data-and-model-specifications.md.
"""

from typing import Dict, List, Tuple
from .models import EVSession


class UrgencyEngine:
    """Calculates real-time energy requirements, slack time, and urgency scores."""

    def __init__(self, beta: float = 0.75, time_step_hours: float = 0.25):
        """
        :param beta: Slack scaling coefficient (typically 0.5 to 1.0)
        :param time_step_hours: Interval duration in hours (0.25 h = 15 min)
        """
        self.beta = beta
        self.dt = time_step_hours

    def compute_session_urgency(
        self, session: EVSession, current_slot: int, current_soc: float
    ) -> Tuple[float, float, float]:
        """
        Calculates remaining energy, slack time in hours, and normalized urgency score.

        :param session: EVSession instance
        :param current_slot: Current slot index (0 to 95)
        :param current_soc: Current state of charge (0.0 to 1.0)
        :return: (energy_rem_kwh, slack_hours, urgency_score)
        """
        # 1. Remaining Energy Required (kWh)
        delta_soc = max(0.0, session.target_soc - current_soc)
        e_rem_kwh = (delta_soc * session.battery_capacity_kwh) / session.charging_efficiency

        if e_rem_kwh <= 1e-4:
            return 0.0, 999.0, 0.0

        # 2. Minimum Time Required at Max Power (hours)
        t_min_hours = e_rem_kwh / session.max_charge_power_kw

        # 3. Time Left until Departure (hours)
        if session.departure_slot >= current_slot:
            slots_left = session.departure_slot - current_slot
        else:
            slots_left = (96 - current_slot) + session.departure_slot

        time_left_hours = slots_left * self.dt

        # 4. Slack Time (hours)
        slack_hours = time_left_hours - t_min_hours

        # 5. Normalized Urgency Score u_i(t) in [0.0, 1.0]
        if slack_hours <= 0.0:
            urgency_score = 1.0  # Critical: Must charge at maximum power immediately
        else:
            urgency_score = 1.0 / (1.0 + self.beta * slack_hours)

        # Priority boost if user explicitly opted out of flexibility (Urgent preference)
        if not session.flexibility_opt_in:
            urgency_score = min(1.0, urgency_score * 1.35)

        return e_rem_kwh, slack_hours, urgency_score

    def compute_fleet_urgency_profile(
        self, fleet: List[EVSession]
    ) -> Dict[str, Dict[str, float]]:
        """
        Calculates initial urgency, slack, and feasibility for all vehicles in the fleet.
        """
        metrics = {}
        for s in fleet:
            e_rem, slack, score = self.compute_session_urgency(s, s.arrival_slot, s.initial_soc)
            metrics[s.session_id] = {
                "node_id": s.node_id,
                "vehicle_model": s.vehicle_model,
                "energy_required_kwh": round(e_rem, 2),
                "slack_hours": round(slack, 2),
                "urgency_score": round(score, 3),
                "is_feasible": slack >= 0.0,
                "flexibility_opt_in": s.flexibility_opt_in,
            }
        return metrics
