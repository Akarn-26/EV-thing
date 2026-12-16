"""
Core Constrained LP Scheduling Optimizer for Building Capacity Management.
Uses scipy.optimize.linprog (HiGHS solver) for high-performance, deterministic optimization.
"""

import numpy as np
from scipy.optimize import linprog
from typing import List, Dict, Tuple
from .models import EVSession, GridContext, EVSchedule, ScheduleReport
from .urgency_engine import UrgencyEngine
from .credit_ledger import CreditLedger
from .data_generator import slot_to_time


class CapacityConstrainedScheduler:
    """
    Constrained Dispatch & Scheduling Engine.
    Allocates charging power setpoints to ensure aggregate demand <= Sanctioned Capacity,
    while prioritizing urgent EV deadlines and shifting flexible loads to off-peak tariff periods.
    """

    def __init__(
        self,
        alpha_urgency: float = 6.0,
        shortfall_penalty: float = 10000.0,
        time_step_hours: float = 0.25,
        start_hour: int = 18,
    ):
        """
        :param alpha_urgency: Multiplier for urgency weights in objective function
        :param shortfall_penalty: Penalty weight for failing to meet requested energy
        :param time_step_hours: Interval size (0.25 h = 15 min)
        :param start_hour: Clock hour of slot 0 (18 = 6:00 PM)
        """
        self.alpha = alpha_urgency
        self.penalty = shortfall_penalty
        self.dt = time_step_hours
        self.start_hour = start_hour
        self.urgency_engine = UrgencyEngine(beta=0.75, time_step_hours=time_step_hours)
        self.credit_ledger = CreditLedger(credit_rate_inr=1.50)

    def _is_connected(self, session: EVSession, slot: int) -> bool:
        """Determines if the vehicle is connected at a given slot index."""
        if session.departure_slot >= session.arrival_slot:
            return session.arrival_slot <= slot < session.departure_slot
        else:
            # Dwell spans midnight
            return (slot >= session.arrival_slot) or (slot < session.departure_slot)

    def compute_schedule(
        self, grid: GridContext, fleet: List[EVSession]
    ) -> ScheduleReport:
        """
        Solves the LP optimization problem and generates per-EV and building-level schedules.
        """
        N = len(fleet)
        T = len(grid.base_load_forecast_kw)  # 96 slots
        assert T == 96, "Base load forecast must contain 96 15-minute slots for 24h horizon."

        # Compute initial urgency metrics for all vehicles
        urgency_scores = []
        energy_reqs = []
        slacks = []
        for sess in fleet:
            e_rem, slack, score = self.urgency_engine.compute_session_urgency(
                sess, sess.arrival_slot, sess.initial_soc
            )
            energy_reqs.append(e_rem)
            slacks.append(slack)
            urgency_scores.append(score)

        # -------------------------------------------------------------
        # Decision Variables Vector: x = [p_{0,0}, ..., p_{0,T-1}, ..., p_{N-1,T-1}, s_0, ..., s_{N-1}]
        # Total variables: N * T + N
        # -------------------------------------------------------------
        num_power_vars = N * T
        num_shortfall_vars = N
        num_vars = num_power_vars + num_shortfall_vars

        # 1. Objective Function Coefficients (c^T x)
        # Minimize: sum_i sum_t (ToD(t) - alpha * u_i) * p_{i,t} * dt + penalty * sum_i s_i
        c = np.zeros(num_vars)
        for i in range(N):
            u_i = urgency_scores[i]
            for t in range(T):
                idx = i * T + t
                # Tariff cost minus urgency-weighted service incentive
                # Adding small quadratic-like tie-breaker (slight preference for earlier slots)
                early_tie_breaker = 0.001 * (t / float(T))
                c[idx] = (grid.tod_tariff[t] - self.alpha * u_i + early_tie_breaker) * self.dt
            # Shortfall penalty for vehicle i
            c[num_power_vars + i] = self.penalty

        # 2. Variable Bounds
        bounds = []
        for i, sess in enumerate(fleet):
            for t in range(T):
                if self._is_connected(sess, t):
                    bounds.append((0.0, sess.max_charge_power_kw))
                else:
                    bounds.append((0.0, 0.0))  # Not connected, zero charging allowed
        # Shortfall bounds: s_i >= 0
        for i in range(N):
            bounds.append((0.0, None))

        # 3. Inequality Constraints (A_ub * x <= b_ub)
        # Constraint Type A: Sanctioned Capacity Limit at every slot t
        # sum_i p_{i,t} <= P_sanctioned - P_base(t) + P_solar(t)
        A_ub_list = []
        b_ub_list = []

        headroom_profile = []
        for t in range(T):
            headroom = max(0.0, grid.sanctioned_limit_kw - grid.base_load_forecast_kw[t] + grid.solar_generation_kw[t])
            headroom_profile.append(headroom)
            
            row = np.zeros(num_vars)
            for i in range(N):
                row[i * T + t] = 1.0
            A_ub_list.append(row)
            b_ub_list.append(headroom)

        # Constraint Type B: Energy Delivery Target
        # - sum_t (eta_i * dt * p_{i,t}) - s_i <= - E_req_i  (Ensures battery reaches target or flags shortfall)
        for i, sess in enumerate(fleet):
            row = np.zeros(num_vars)
            eta = sess.charging_efficiency
            for t in range(T):
                row[i * T + t] = - eta * self.dt
            row[num_power_vars + i] = -1.0  # shortfall variable
            A_ub_list.append(row)
            b_ub_list.append(- energy_reqs[i])

        # Constraint Type C: No Overcharging
        # sum_t (eta_i * dt * p_{i,t}) <= E_req_i
        for i, sess in enumerate(fleet):
            row = np.zeros(num_vars)
            eta = sess.charging_efficiency
            for t in range(T):
                row[i * T + t] = eta * self.dt
            A_ub_list.append(row)
            b_ub_list.append(energy_reqs[i])

        A_ub = np.array(A_ub_list)
        b_ub = np.array(b_ub_list)

        # 4. Solve the Linear Program
        res = linprog(c, A_ub=A_ub, b_ub=b_ub, bounds=bounds, method="highs")

        if not res.success:
            raise RuntimeError(f"Optimization failed: {res.message}")

        # 5. Extract and Construct Results
        opt_x = res.x
        ev_schedules: Dict[str, EVSchedule] = {}
        ev_total_power_kw = [0.0] * T

        all_met = True
        total_ev_energy = 0.0
        total_credits = 0.0

        for i, sess in enumerate(fleet):
            p_profile = [float(opt_x[i * T + t]) for t in range(T)]
            shortfall = float(opt_x[num_power_vars + i])

            # Integrate total delivered energy to battery
            delivered_energy_kwh = sum(p_profile) * sess.charging_efficiency * self.dt
            total_ev_energy += sum(p_profile) * self.dt

            for t in range(T):
                ev_total_power_kw[t] += p_profile[t]

            # Charging slots and timings
            active_slots = [t for t, p in enumerate(p_profile) if p > 0.05]
            
            start_str = slot_to_time(active_slots[0], self.start_hour) if active_slots else None
            end_str = slot_to_time(active_slots[-1] + 1, self.start_hour) if active_slots else None
            charging_hours = len(active_slots) * self.dt

            # Compute actual final SOC
            final_soc = min(1.0, sess.initial_soc + (delivered_energy_kwh / sess.battery_capacity_kwh))
            is_met = (shortfall < 0.1) and (final_soc >= (sess.target_soc - 0.01))
            if not is_met:
                all_met = False

            # Compute flexibility credits
            credits = self.credit_ledger.compute_credits_for_schedule(
                sess, p_profile, grid.tod_tariff, grid.base_load_forecast_kw, grid.sanctioned_limit_kw, self.dt
            )
            total_credits += credits

            ev_schedules[sess.session_id] = EVSchedule(
                session_id=sess.session_id,
                node_id=sess.node_id,
                vehicle_model=sess.vehicle_model,
                energy_requested_kwh=round(energy_reqs[i], 2),
                energy_delivered_kwh=round(delivered_energy_kwh, 2),
                initial_soc=round(sess.initial_soc, 3),
                target_soc=round(sess.target_soc, 3),
                final_soc=round(final_soc, 3),
                slack_hours=round(slacks[i], 2),
                urgency_score=round(urgency_scores[i], 3),
                flexibility_opt_in=sess.flexibility_opt_in,
                charging_slots=active_slots,
                power_profile_kw=[round(p, 2) for p in p_profile],
                start_time_str=start_str,
                completion_time_str=end_str,
                total_charging_hours=round(charging_hours, 2),
                credits_earned=round(credits, 2),
                is_target_met=is_met,
                deficit_kwh=round(max(0.0, shortfall), 2),
            )

        # 6. Aggregate Building Load Profile & Key Metrics
        net_building_load_kw = []
        violations = 0
        for t in range(T):
            net_kw = grid.base_load_forecast_kw[t] + ev_total_power_kw[t] - grid.solar_generation_kw[t]
            net_building_load_kw.append(round(net_kw, 2))
            if net_kw > (grid.sanctioned_limit_kw + 0.01):
                violations += 1

        peak_kw = max(net_building_load_kw)
        max_utilization = (peak_kw / grid.sanctioned_limit_kw) * 100.0

        # Compute Uncoordinated (Baseline) Peak for comparison
        uncoord_peak = self._compute_uncoordinated_peak(grid, fleet)
        peak_reduction = max(0.0, uncoord_peak - peak_kw)

        return ScheduleReport(
            horizon_slots=T,
            time_step_hours=self.dt,
            sanctioned_limit_kw=grid.sanctioned_limit_kw,
            base_load_kw=[round(b, 2) for b in grid.base_load_forecast_kw],
            solar_pv_kw=[round(s, 2) for s in grid.solar_generation_kw],
            ev_total_power_kw=[round(p, 2) for p in ev_total_power_kw],
            net_building_load_kw=net_building_load_kw,
            peak_load_kw=round(peak_kw, 2),
            peak_reduction_vs_uncoordinated_kw=round(peak_reduction, 2),
            max_utilization_pct=round(max_utilization, 1),
            violations_count=violations,
            total_ev_energy_kwh=round(total_ev_energy, 2),
            total_credits_disbursed_inr=round(total_credits, 2),
            all_targets_met=all_met,
            ev_schedules=ev_schedules,
        )

    def _compute_uncoordinated_peak(
        self, grid: GridContext, fleet: List[EVSession]
    ) -> float:
        """
        Simulates uncoordinated (First-Come First-Served at max power) charging baseline.
        Every EV charges immediately upon arrival at max power until its battery reaches target SOC.
        """
        T = len(grid.base_load_forecast_kw)
        uncoord_ev_power = [0.0] * T

        for sess in fleet:
            energy_needed = sess.energy_requested_kwh
            energy_accum = 0.0
            slots_span = sess.dwell_slots
            for s_offset in range(slots_span):
                slot = (sess.arrival_slot + s_offset) % 96
                if energy_accum < energy_needed:
                    p = min(sess.max_charge_power_kw, (energy_needed - energy_accum) / (sess.charging_efficiency * self.dt))
                    uncoord_ev_power[slot] += p
                    energy_accum += p * sess.charging_efficiency * self.dt

        uncoord_net_load = [
            grid.base_load_forecast_kw[t] + uncoord_ev_power[t] - grid.solar_generation_kw[t]
            for t in range(T)
        ]
        return max(uncoord_net_load)
