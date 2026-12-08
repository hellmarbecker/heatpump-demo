"""Variable catalog: the 1,800 data points a heat pump can report once a minute.

The first few dozen variables are "core" variables with physically plausible
behaviour (see sim.py). The rest are generic per-subsystem states and
measurements, which is what a real controller's long tail of registers looks
like. A few named "source" variables are only reported by pumps with that heat source (the
brine temperatures of ground-source pumps): sparse, but not random. Only the core variables are in every report; a generic one is only
present when the pump's model has it and it was sent that minute (see sim.py,
`fill`), so most of a row is NULL. The catalog is deterministic, so DDL, generator and dashboard always agree.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

TOTAL_VARIABLES = 1800
TOTAL_STATES = 300  # everything else is a measurement (incl. counters)

SUBSYSTEMS = [
    "compressor", "refrigerant", "hydraulic", "dhw", "fan", "inverter",
    "electrical", "controller", "sensor", "safety", "valve", "network",
]


@dataclass
class Variable:
    name: str
    kind: str  # 'state' | 'measurement' | 'counter'
    ch_type: str
    subsystem: str
    unit: str = ""
    description: str = ""
    labels: dict[int, str] = field(default_factory=dict)
    core: bool = False
    source: str = ""  # reported every minute, but only by pumps with this heat source (fleet.MODELS)
    # generic-variable simulation parameters
    cardinality: int = 2
    flip_prob: float = 0.0
    follows_compressor: bool = False
    base: float = 0.0
    pump_spread: float = 0.0
    comp_coupling: float = 0.0
    outdoor_coupling: float = 0.0
    noise: float = 0.0
    resolution: float = 0.1

    @property
    def column_type(self) -> str:
        """Core variables are in every report; all others only when the pump sent them."""
        return self.ch_type if self.core else f"Nullable({self.ch_type})"

    @property
    def codec(self) -> str:
        if self.kind == "counter":
            return "CODEC(DoubleDelta, ZSTD(1))"
        if self.kind == "measurement":
            # Measured on simulated data: Delta+ZSTD beats Gorilla for quantised sensor floats
            return "CODEC(Delta, ZSTD(1))"
        return "CODEC(ZSTD(1))"


OP_MODE = {0: "standby", 1: "heating", 2: "dhw", 3: "cooling"}
ERROR_CODES = {
    0: "none", 101: "high pressure trip", 202: "low pressure trip",
    303: "flow sensor fault", 404: "communication fault", 505: "inverter overtemperature",
}
SG_READY = {1: "blocked", 2: "normal", 3: "recommended on", 4: "forced on"}
ON_OFF = {0: "off", 1: "on"}


def _core_states() -> list[Variable]:
    s = lambda n, sub, d, labels, t="UInt8": Variable(n, "state", t, sub, "", d, labels, core=True)  # noqa: E731
    return [
        s("op_mode", "controller", "Operating mode", OP_MODE),
        s("compressor_on", "compressor", "Compressor running", ON_OFF),
        s("defrost_active", "refrigerant", "Defrost cycle active", ON_OFF),
        s("dhw_active", "dhw", "Domestic hot water charging", ON_OFF),
        s("backup_heater_on", "electrical", "Electric backup heater on", ON_OFF),
        s("circ_pump_on", "hydraulic", "Circulation pump running", ON_OFF),
        s("fan_on", "fan", "Outdoor fan running", ON_OFF),
        s("error_code", "safety", "Active error code", ERROR_CODES, "UInt16"),
        s("alarm_active", "safety", "Any alarm active", ON_OFF),
        s("sg_ready_state", "controller", "SG Ready grid signal", SG_READY),
        s("silent_mode", "fan", "Night silent mode", ON_OFF),
        s("four_way_valve", "valve", "4-way valve reversed (cooling/defrost)", ON_OFF),
    ]


def _core_measurements() -> list[Variable]:
    m = lambda n, sub, unit, d: Variable(n, "measurement", "Float32", sub, unit, d, core=True)  # noqa: E731
    c = lambda n, sub, unit, d, t="UInt64": Variable(n, "counter", t, sub, unit, d, core=True)  # noqa: E731
    return [
        m("t_outdoor", "sensor", "°C", "Outdoor air temperature"),
        m("t_flow", "hydraulic", "°C", "Flow (supply) water temperature"),
        m("t_return", "hydraulic", "°C", "Return water temperature"),
        m("t_flow_setpoint", "controller", "°C", "Flow temperature setpoint"),
        m("t_dhw", "dhw", "°C", "Hot water tank temperature"),
        m("t_room", "sensor", "°C", "Room temperature"),
        m("t_suction", "refrigerant", "°C", "Compressor suction temperature"),
        m("t_discharge", "refrigerant", "°C", "Compressor discharge temperature"),
        m("t_evaporator", "refrigerant", "°C", "Evaporator temperature"),
        m("p_high", "refrigerant", "bar", "High-side refrigerant pressure"),
        m("p_low", "refrigerant", "bar", "Low-side refrigerant pressure"),
        m("compressor_freq", "compressor", "Hz", "Compressor frequency"),
        m("fan_speed", "fan", "rpm", "Outdoor fan speed"),
        m("flow_rate", "hydraulic", "l/min", "Water flow rate"),
        m("eev_position", "valve", "%", "Electronic expansion valve opening"),
        m("inverter_temp", "inverter", "°C", "Inverter heatsink temperature"),
        m("supply_voltage", "electrical", "V", "Supply voltage"),
        m("current", "electrical", "A", "Input current"),
        m("power_in", "electrical", "kW", "Electrical input power"),
        m("heat_out", "hydraulic", "kW", "Thermal output power"),
        m("cop", "controller", "", "Instantaneous coefficient of performance"),
        c("energy_in_wh", "electrical", "Wh", "Cumulative electrical energy"),
        c("heat_out_wh", "hydraulic", "Wh", "Cumulative thermal energy"),
        c("compressor_starts", "compressor", "", "Cumulative compressor starts", "UInt32"),
        c("compressor_run_min", "compressor", "min", "Cumulative compressor run time", "UInt32"),
        c("defrost_count", "refrigerant", "", "Cumulative defrost cycles", "UInt32"),
    ]


def _source_measurements() -> list[Variable]:
    m = lambda n, unit, d: Variable(n, "measurement", "Float32", "brine", unit, d, source="ground")  # noqa: E731
    return [
        m("t_brine_in", "°C", "Brine temperature from the borehole (ground source only)"),
        m("t_brine_out", "°C", "Brine temperature back to the borehole (ground source only)"),
    ]


GENERIC_UNITS = ["°C", "bar", "%", "V", "A", "Hz", "rpm", "kW", "l/min", ""]
# The generic variables are drawn as if there were this many, and the source variables take the
# last slots (they replaced m_sensor_1472 and m_safety_1473), so every other generic variable keeps
# its name, parameters and report rate.
GENERIC_DRAWS = TOTAL_VARIABLES - len(_core_states()) - len(_core_measurements())


def build_catalog(seed: int = 42) -> list[Variable]:
    rng = np.random.default_rng(seed)
    core_s, core_m = _core_states(), _core_measurements()
    variables: list[Variable] = [*core_s, *core_m]

    for i in range(TOTAL_STATES - len(core_s)):
        sub = SUBSYSTEMS[i % len(SUBSYSTEMS)]
        card = int(rng.choice([2, 2, 2, 3, 4, 8]))
        variables.append(Variable(
            name=f"st_{sub}_{i:03d}", kind="state", ch_type="UInt8", subsystem=sub,
            description=f"Generic {sub} status register {i}",
            labels={v: f"value {v}" for v in range(card)},
            cardinality=card,
            flip_prob=float(rng.choice([1e-4, 1e-3, 1e-2])),
            follows_compressor=bool(rng.random() < 0.2) and card == 2,
        ))

    source_m = _source_measurements()
    n_generic_m = TOTAL_VARIABLES - len(variables) - len(source_m)
    for i in range(n_generic_m):
        sub = SUBSYSTEMS[i % len(SUBSYSTEMS)]
        unit = str(rng.choice(GENERIC_UNITS))
        base = float(rng.uniform(-10, 100))
        variables.append(Variable(
            name=f"m_{sub}_{i:04d}", kind="measurement", ch_type="Float32", subsystem=sub,
            unit=unit, description=f"Generic {sub} measurement {i}",
            base=base,
            pump_spread=float(abs(base) * rng.uniform(0.01, 0.1)),
            comp_coupling=float(rng.choice([0.0, 0.0, rng.uniform(-20, 40)])),
            outdoor_coupling=float(rng.choice([0.0, 0.0, rng.uniform(-1, 1)])),
            noise=float(rng.uniform(0.05, 2.0)),
            resolution=float(rng.choice([0.01, 0.1, 0.1, 1.0])),
        ))

    variables += source_m
    assert len(variables) == TOTAL_VARIABLES
    assert sum(v.kind == "state" for v in variables) == TOTAL_STATES
    return variables


CATALOG = build_catalog()
CORE_STATES = [v for v in CATALOG if v.core and v.kind == "state"]
CORE_MEASUREMENTS = [v for v in CATALOG if v.core and v.kind != "state"]
GENERIC_STATES = [v for v in CATALOG if not v.core and not v.source and v.kind == "state"]
GENERIC_MEASUREMENTS = [v for v in CATALOG if not v.core and not v.source and v.kind == "measurement"]
SOURCE_MEASUREMENTS = [v for v in CATALOG if v.source]
