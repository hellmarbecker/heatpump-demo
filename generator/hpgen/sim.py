"""Vectorised heat pump fleet simulator.

One call to `Simulator.tick(minute)` produces one row per pump (1,800 columns)
as a pyarrow Table. Rows are sparse: the core variables are always present, a
generic one only when the pump's model has it and it was sent that minute, so on
most `fill` (default 10%) of the 1,800 columns hold a value and the rest are NULL. Everything is numpy-vectorised across pumps, so
a tick for 100,000 pumps takes on the order of a second.

Core variables follow a simple but coherent physical model:
  outdoor temperature (season + day + weather) -> heating demand
  -> operating mode / compressor state machine -> frequency, temperatures,
  pressures, power, heat, COP, counters.
Ground-source pumps (fleet.ground) take their heat from brine instead of outdoor air: the brine
comes from the ground at a nearly constant, seasonally lagged temperature and cools down while the
compressor runs (borehole drawdown). They have no outdoor fan and never defrost, need no backup
heater in a cold spell, and reach a higher COP in winter. t_outdoor is still reported (weather
compensation); t_evaporator, t_suction and p_low follow the brine.
A few planted "stories" make the dashboard interesting:
  * ~1% of pumps have a slow refrigerant leak: lower p_low, lower COP
  * firmware 5.0.2 triggers ~2.5x more defrost cycles
  * SG-Ready participants are blocked by the utility 17:00-19:00
"""

from __future__ import annotations

import math

import numpy as np
import pyarrow as pa

from .catalog import (CATALOG, CORE_MEASUREMENTS, CORE_STATES, GENERIC_DRAWS, GENERIC_MEASUREMENTS,
                      GENERIC_STATES, SOURCE_MEASUREMENTS)
from .fleet import COUNTRIES, FIRMWARES, MODELS, N_AIR_MODELS, Fleet

F32 = np.float32
CHUNK = 128  # generic measurements are computed in chunks of variables to bound memory
DEFAULT_FILL = 0.10  # maximum share of the 1,800 variables present in one report
FILL_MEAN = 0.9      # rows average this fraction of the maximum; the rest is headroom for variance

ERROR_CHOICES = np.array([101, 202, 303, 404, 505], dtype=np.uint16)
ERROR_WEIGHTS = np.array([0.2, 0.25, 0.2, 0.2, 0.15])


def report_probabilities(fill: float, n_models: int, seed: int = 7) -> np.ndarray:
    """P(generic variable v is in a report) per pump model, shape (n_generic, n_models).

    Two effects make a row sparse, as on real controllers:
      * applicability: a model only has some of the registers (fixed per model)
      * reporting: an applicable register is sent with its own rate (on change, or every n minutes)
    Both are drawn from a fixed seed, so every run reports the same variables per model.
    `fill` is the expected share of present values per row, core variables included.
    """
    if not 0 < fill <= 1:
        raise ValueError("fill must be in (0, 1]")
    n_generic = GENERIC_DRAWS  # drawn for all generic slots; the rows of the slots in use are returned
    n_core = len(CORE_STATES) + len(CORE_MEASUREMENTS)
    g = float(np.clip((fill * len(CATALOG) - n_core) / n_generic, 0, 1))  # needed share of generics
    rng = np.random.default_rng(seed)
    applicable_share = min(1.0, 2 * g)
    n_base = min(n_models, N_AIR_MODELS)
    applicable = rng.random((n_generic, n_base)) < applicable_share
    m = g / applicable_share if applicable_share else 0.0  # mean rate among applicable registers
    u = rng.random(n_generic)
    rate = 2 * m * u if m <= 0.5 else (2 * m - 1) + (2 - 2 * m) * u  # uniform with mean m, within [0, 1]
    if n_models > n_base:  # models added later draw after the original ones, which stay as they were
        applicable = np.hstack([applicable, rng.random((n_generic, n_models - n_base)) < applicable_share])
    return (applicable * rate[:, None]).astype(F32)[:len(GENERIC_STATES) + len(GENERIC_MEASUREMENTS)]


def _q(x: np.ndarray, res: float) -> np.ndarray:
    """Quantise to sensor resolution (this is also what makes the data compress)."""
    return (np.round(x / res) * res).astype(F32)


class Simulator:
    def __init__(self, fleet: Fleet, start_minute: int, seed: int = 1, counters: dict | None = None,
                 fill: float = DEFAULT_FILL):
        self.f = fleet
        P = fleet.n
        self.rng = rng = np.random.default_rng(seed + start_minute // 60)

        self.weather = rng.normal(0, 1.5, P).astype(F32)
        self.country_weather = rng.normal(0, 3.0, len(COUNTRIES)).astype(F32)
        self.heat_on = rng.random(P) < 0.5
        self.cool_on = np.zeros(P, bool)
        self.comp_prev = self.heat_on.copy()
        self.dhw_left = np.zeros(P, np.int16)
        self.defrost_left = np.zeros(P, np.int16)
        self.error = np.zeros(P, np.uint16)
        self.error_left = np.zeros(P, np.int32)
        self.room_drop = np.zeros(P, F32)
        self.t_flow = rng.uniform(25, 40, P).astype(F32)
        self.t_dhw = rng.uniform(44, 54, P).astype(F32)
        self.drawdown = np.zeros(P, F32)  # ground source: brine cooled by recent extraction, K
        self.fw502 = fleet.firmware_idx == [f[0] for f in FIRMWARES].index("5.0.2")

        if counters is None:
            age_days = np.array(
                [max(1, start_minute / 86400 - (d.toordinal() - 719163)) for d in fleet.install_date], F32
            )
            kwh_day = fleet.rated_kw * rng.uniform(1.5, 3.5, P).astype(F32)
            counters = {
                "energy_in_wh": (age_days * kwh_day * 1000).astype(np.uint64),
                "heat_out_wh": (age_days * kwh_day * 3600).astype(np.uint64),
                "compressor_starts": (age_days * rng.uniform(5, 20, P)).astype(np.uint32),
                "compressor_run_min": (age_days * rng.uniform(300, 700, P)).astype(np.uint32),
                "defrost_count": (age_days * rng.uniform(1, 6, P) * ~fleet.ground).astype(np.uint32),
            }
        self.counters = counters

        # generic states: persistent (n_vars, n_pumps) matrix
        self.gs_card = np.array([v.cardinality for v in GENERIC_STATES], np.uint8)
        self.gs_flip = np.array([v.flip_prob for v in GENERIC_STATES])
        self.gs_follow = np.array([v.follows_compressor for v in GENERIC_STATES])
        self.gs = (rng.random((len(GENERIC_STATES), P)) * self.gs_card[:, None]).astype(np.uint8)

        # generic measurements: static part + coupling + persistent AR(1) noise
        g = GENERIC_MEASUREMENTS
        col = lambda attr: np.array([getattr(v, attr) for v in g], F32)[:, None]  # noqa: E731
        self.gm_base, self.gm_spread = col("base"), col("pump_spread")
        self.gm_comp, self.gm_out, self.gm_noise = col("comp_coupling"), col("outdoor_coupling"), col("noise")
        self.gm_res = col("resolution")
        self.pump_factor = rng.standard_normal(P).astype(F32)[None, :]
        self.gm_ar = np.zeros((len(g), P), F32)

        mean_fill = fill if fill >= 1 else fill * FILL_MEAN
        self.report_p = report_probabilities(mean_fill, len(MODELS))
        n_core = len(CORE_STATES) + len(CORE_MEASUREMENTS)
        # hard cap per row; a ground pump's brine temperatures count against it
        self.max_generic = np.maximum(int(fill * len(CATALOG)) - n_core - len(SOURCE_MEASUREMENTS) * fleet.ground, 0)
        self.names = ["pump_id", "ts", *[v.name for v in CATALOG]]

    # ------------------------------------------------------------------ core
    def _core(self, minute: int) -> dict[str, np.ndarray]:
        f, rng, P = self.f, self.rng, self.f.n
        hour = ((minute / 3600.0) + 1.0) % 24.0  # ~CET local time
        doy = (minute / 86400.0) % 365.2425
        U = lambda: rng.random(P)  # noqa: E731
        N = lambda s: rng.normal(0, s, P).astype(F32)  # noqa: E731

        # --- weather
        self.weather = (0.998 * self.weather + N(0.12)).astype(F32)
        self.country_weather = (0.999 * self.country_weather + rng.normal(0, 0.1, len(COUNTRIES))).astype(F32)
        seasonal = f.climate_mean - f.climate_amp * math.cos(2 * math.pi * (doy - 15) / 365.2425)
        diurnal = -4.0 * math.cos(2 * math.pi * (hour - 4) / 24)
        t_out = (seasonal + diurnal + self.weather + self.country_weather[f.country_idx] + N(0.1)).astype(F32)

        # --- heat source: outdoor air, or brine from the borehole (ground temperature: annual mean
        # + 1 K, a damped seasonal swing ~6 weeks behind the air, minus the drawdown from extraction)
        g = f.ground
        t_ground = f.climate_mean + 1 - 0.3 * f.climate_amp * math.cos(2 * math.pi * (doy - 60) / 365.2425)
        t_brine = (t_ground - self.drawdown + N(0.05)).astype(F32)
        t_src = np.where(g, t_brine, t_out).astype(F32)  # what the evaporator sees
        t_amb = np.where(g, 18, t_out)                   # where the unit stands (indoors for ground)

        demand = np.clip((16 - t_out) / 26, 0, 1.2).astype(F32)
        cdemand = (np.clip((t_out - 25) / 8, 0, 1) * f.cooling).astype(F32)

        # --- errors
        new_err = (self.error == 0) & (U() < 1.5e-5 * (1 + 4 * f.degraded))
        n_new = int(new_err.sum())
        if n_new:
            self.error[new_err] = rng.choice(ERROR_CHOICES, n_new, p=ERROR_WEIGHTS)
            self.error_left[new_err] = rng.integers(30, 600, n_new)
        self.error_left[self.error != 0] -= 1
        self.error[(self.error != 0) & (self.error_left <= 0)] = 0
        fault = (self.error != 0) & (self.error != 404)

        # --- grid signal / silent mode
        sg_blocked = f.sg_participant & (17 <= hour < 19)
        sg_boost = f.sg_participant & (11 <= hour < 14)
        sg = np.where(sg_blocked, 1, np.where(sg_boost, 3, 2)).astype(np.uint8)
        silent = f.silent_night & (hour >= 22 or hour < 6)
        blocked = fault | sg_blocked

        # --- domestic hot water
        morning = 6 <= hour < 8 or 18 <= hour < 21
        p_dhw = (0.02 + 0.06 * morning) * f.dhw_affinity
        start_dhw = (self.dhw_left == 0) & (self.t_dhw < 47) & (U() < p_dhw)
        self.dhw_left[start_dhw] = rng.integers(15, 35, int(start_dhw.sum()))
        dhw = (self.dhw_left > 0) & ~blocked
        self.dhw_left[self.dhw_left > 0] -= 1

        # --- heating / cooling state machine (Markov with demand-dependent rates)
        p_on = np.clip(demand * 0.15 + sg_boost * 0.05, 0, 1)
        p_off = np.clip(0.05 * (1.05 - demand), 0.003, 1)
        r = U()
        self.heat_on = np.where(self.heat_on, r >= p_off, r < p_on) & (demand > 0.02)
        r = U()
        self.cool_on = np.where(self.cool_on, r >= 0.02, r < cdemand * 0.1) & (cdemand > 0) & ~self.heat_on
        heat_on = self.heat_on & ~blocked
        cool_on = self.cool_on & ~blocked
        op_mode = np.where(dhw, 2, np.where(heat_on, 1, np.where(cool_on, 3, 0))).astype(np.uint8)
        comp = op_mode != 0

        # --- defrost
        cand = comp & ~g & (op_mode != 3) & (t_out > -8) & (t_out < 6) & (self.defrost_left == 0)
        p_def = 0.008 * (1 + 1.5 * self.fw502)
        start_def = cand & (U() < p_def)
        self.defrost_left[start_def] = rng.integers(4, 9, int(start_def.sum()))
        defrost = (self.defrost_left > 0) & comp
        self.defrost_left[self.defrost_left > 0] -= 1

        backup = (heat_on & ~g & (t_out < -10)) | (fault & (demand > 0.3))
        circ = comp | backup | ((demand > 0.1) & ~fault)

        # --- compressor & hydraulics
        load = np.where(op_mode == 2, 0.85, np.where(op_mode == 3, 0.2 + 0.8 * cdemand, np.clip(demand, 0.15, 1)))
        load = load.astype(F32)
        freq = np.where(comp, 25 + 85 * load + N(1.5), 0)
        if silent.any():
            freq = np.where(silent & comp, np.minimum(freq, 60), freq)
        freq = np.where(defrost, 75, freq).astype(F32)

        curve = np.clip(35 + (20 - t_out) * 0.6, 28, 55)
        setpoint = np.where(op_mode == 2, 55, np.where(op_mode == 3, 18, curve)).astype(F32)
        target = np.where(defrost, 20, np.where(comp, setpoint, 22 + 0.2 * t_out))
        rate = np.where(comp, 0.2, 0.03)
        self.t_flow = (self.t_flow + rate * (target - self.t_flow) + N(0.15)).astype(F32)
        t_flow = self.t_flow
        spread = np.where(defrost, -2, np.where(comp, 3 + 4 * load, 0.5))
        t_return = (t_flow - spread + N(0.1)).astype(F32)

        flow_rate = np.where(circ & (self.error != 303), 12 + f.rated_kw * 0.6 + N(0.3), 0)
        self.t_dhw = np.clip(self.t_dhw + np.where(op_mode == 2, 0.5, -0.025), 35, 60).astype(F32)

        # --- borehole: extraction cools the brine (up to ~4 K at full load), recovers when idle
        extract = np.where(g & comp & (op_mode != 3), load, 0)
        self.drawdown = (self.drawdown + 0.02 * (4 * extract - self.drawdown)).astype(F32)

        # --- refrigerant cycle (brine-to-refrigerant plate exchangers need a smaller approach than air coils)
        approach = np.where(g, 3 + 2 * load, 7 + 3 * load)
        t_evap = np.where(comp, t_src - approach - 3 * f.degraded, t_src)
        t_suction = np.where(comp, t_evap + 5, t_src)
        t_discharge = np.where(comp, t_flow + 25 + 15 * load, t_amb + 0.3 * (t_flow - t_amb))
        p_low = np.where(comp, 4.7 * np.exp(0.027 * t_evap), 4.7 * np.exp(0.027 * t_src))
        p_high = np.where(comp, 4.7 * np.exp(0.027 * (t_flow + 5)), 4.7 * np.exp(0.027 * t_amb))
        p_low = p_low * np.where(f.degraded, 0.85, 1.0)
        p_high = p_high * np.where(f.degraded, 0.92, 1.0)

        # --- power, heat, COP
        lift = np.maximum(t_flow + 5 - t_evap, 10)
        carnot_cop = 0.5 * (t_flow + 5 + 273.15) / lift
        # cooling rejects heat into the outdoor air or into the (cool) ground
        cool_cop = np.where(g, np.clip(5.5 - 0.1 * (t_brine - 10), 3.5, 6.5), np.clip(3.8 - 0.08 * (t_out - 25), 2, 5))
        cop_c = np.where(op_mode == 3, cool_cop, carnot_cop) * np.where(f.degraded, 0.72, 1.0)
        cop_c = np.clip(cop_c * (1 + N(0.02)), 1.3, 6.5)
        heat_out = np.where(comp, f.rated_kw * freq / 110 * np.where(f.degraded, 0.85, 1.0), 0)
        power_in = np.where(comp, heat_out / cop_c, 0.012)
        heat_out = np.where(defrost, -0.3 * f.rated_kw * 0.3, heat_out)
        power_in = np.where(defrost, 0.25 * f.rated_kw * 0.3, power_in)
        power_in = power_in + backup * 3.0
        heat_out = heat_out + backup * 2.95
        cop = np.where(comp & (power_in > 0.05), np.maximum(heat_out / power_in, 0), 0)

        fan = np.where(comp & ~defrost & ~g, 250 + 650 * load, 0)  # ground source: no outdoor unit
        if silent.any():
            fan = np.where(silent & comp, np.minimum(fan, 500), fan)
        eev = np.where(comp, 15 + 55 * load + N(1.0), 0)
        inv_temp = 20 + 0.35 * freq + 0.15 * t_amb + N(0.5) + 30 * (self.error == 505)
        voltage = 230 + N(1.5)
        current = power_in * 1000 / voltage

        self.room_drop = np.where(
            fault & ~backup, np.minimum(self.room_drop + 0.01 * demand, 6), self.room_drop * 0.98
        ).astype(F32)
        t_room = 21 + 0.3 * math.sin(2 * math.pi * (hour - 11) / 24) - self.room_drop + N(0.05)

        # --- counters
        c = self.counters
        c["energy_in_wh"] = c["energy_in_wh"] + np.round(power_in * 1000 / 60).astype(np.uint64)
        c["heat_out_wh"] = c["heat_out_wh"] + np.round(np.maximum(heat_out, 0) * 1000 / 60).astype(np.uint64)
        c["compressor_starts"] = c["compressor_starts"] + (comp & ~self.comp_prev).astype(np.uint32)
        c["compressor_run_min"] = c["compressor_run_min"] + comp.astype(np.uint32)
        c["defrost_count"] = c["defrost_count"] + start_def.astype(np.uint32)
        self.comp_prev = comp
        self._comp_load = np.where(comp, load, 0).astype(F32)[None, :]
        self._t_out = t_out[None, :]
        # brine back to the borehole is colder by the heat extracted (~3 K at full load), warmer in cooling
        dt_brine = np.where(comp & (op_mode != 3), 3 * load, np.where(comp, -2 * load, 0)) + N(0.05)
        self._brine = {"t_brine_in": _q(t_brine, 0.1), "t_brine_out": _q(t_brine - dt_brine, 0.1)}

        u8 = lambda x: np.asarray(x).astype(np.uint8)  # noqa: E731
        out = {
            "op_mode": op_mode,
            "compressor_on": u8(comp),
            "defrost_active": u8(defrost),
            "dhw_active": u8(op_mode == 2),
            "backup_heater_on": u8(backup),
            "circ_pump_on": u8(circ),
            "fan_on": u8(fan > 0),
            "error_code": self.error.copy(),
            "alarm_active": u8(self.error != 0),
            "sg_ready_state": sg,
            "silent_mode": u8(np.broadcast_to(silent, (P,))),
            "four_way_valve": u8((op_mode == 3) | defrost),
            "t_outdoor": _q(t_out, 0.1),
            "t_flow": _q(t_flow, 0.1),
            "t_return": _q(t_return, 0.1),
            "t_flow_setpoint": _q(setpoint, 0.5),
            "t_dhw": _q(self.t_dhw, 0.1),
            "t_room": _q(t_room, 0.1),
            "t_suction": _q(t_suction, 0.1),
            "t_discharge": _q(t_discharge, 0.1),
            "t_evaporator": _q(t_evap, 0.1),
            "p_high": _q(p_high, 0.01),
            "p_low": _q(p_low, 0.01),
            "compressor_freq": _q(freq, 1),
            "fan_speed": _q(fan, 10),
            "flow_rate": _q(flow_rate, 0.1),
            "eev_position": _q(eev, 1),
            "inverter_temp": _q(inv_temp, 0.5),
            "supply_voltage": _q(voltage, 0.1),
            "current": _q(current, 0.01),
            "power_in": _q(power_in, 0.001),
            "heat_out": _q(heat_out, 0.001),
            "cop": _q(cop, 0.01),
            **{k: v.copy() for k, v in c.items()},
        }
        return out

    # --------------------------------------------------------------- generic
    def _generic_states(self, comp: np.ndarray) -> np.ndarray:
        rng, P = self.rng, self.f.n
        flips = rng.binomial(P, self.gs_flip)
        for i in np.nonzero(flips)[0]:
            idx = rng.integers(0, P, flips[i])
            self.gs[i, idx] = rng.integers(0, self.gs_card[i], flips[i], dtype=np.uint8)
        self.gs[self.gs_follow] = comp[None, :]
        return self.gs.copy()

    def _generic_measurements(self) -> np.ndarray:
        rng = self.rng
        n, P = self.gm_ar.shape
        out = np.empty((n, P), F32)
        for s in range(0, n, CHUNK):
            e = min(s + CHUNK, n)
            ar = self.gm_ar[s:e]
            ar *= 0.97
            ar += rng.standard_normal((e - s, P), dtype=F32) * (0.25 * self.gm_noise[s:e])
            x = out[s:e]
            np.multiply(self.gm_spread[s:e], self.pump_factor, out=x)
            x += self.gm_base[s:e]
            x += self.gm_comp[s:e] * self._comp_load
            x += self.gm_out[s:e] * self._t_out
            x += ar
            res = self.gm_res[s:e]
            np.divide(x, res, out=x)
            np.round(x, out=x)
            x *= res
        return out

    def _missing(self) -> np.ndarray:
        """(n_generic, n_pumps) mask of generic values NOT reported this minute."""
        P = self.f.n
        n = self.report_p.shape[0]
        out = np.empty((n, P), bool)
        for s in range(0, n, CHUNK):
            e = min(s + CHUNK, n)
            out[s:e] = self.rng.random((e - s, P), dtype=F32) >= self.report_p[s:e][:, self.f.model_idx]
        # enforce the ceiling: drop random extra values from the (few) rows above it
        excess = (n - out.sum(axis=0)) - self.max_generic
        for p in np.nonzero(excess > 0)[0]:
            drop = self.rng.choice(np.nonzero(~out[:, p])[0], excess[p], replace=False)
            out[drop, p] = True
        return out

    # ------------------------------------------------------------------ tick
    def tick(self, minute: int) -> pa.Table:
        core = self._core(minute)
        # The underlying signals evolve every minute; the mask only decides what was sent.
        gs = self._generic_states(core["compressor_on"].astype(bool))
        gm = self._generic_measurements()
        missing = self._missing()
        ns = gs.shape[0]
        ts = pa.array(minute + self.f.report_offset_s, type=pa.timestamp("s"))
        arrays = [pa.array(self.f.pump_id), ts]
        arrays += [pa.array(core[v.name]) for v in CORE_STATES]
        arrays += [pa.array(core[v.name]) for v in CORE_MEASUREMENTS]
        arrays += [pa.array(gs[i], mask=missing[i]) for i in range(ns)]
        arrays += [pa.array(gm[i], mask=missing[ns + i]) for i in range(gm.shape[0])]
        arrays += [pa.array(self._brine[v.name], mask=~self.f.ground) for v in SOURCE_MEASUREMENTS]
        return pa.Table.from_arrays(arrays, names=self.names)
