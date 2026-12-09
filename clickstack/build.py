"""Generate ClickStack dashboard files that mirror the React dashboard's four pages.

    python clickstack/build.py        # writes clickstack/dashboards/*.json

Import each file in ClickStack: Dashboards > Import. Every tile is a raw SQL tile on the
"heatpump-demo" connection; the source "Heat pump telemetry (map)" (heatpump.telemetry_map_b,
timestamp column ts) must exist first.

The dashboards read the hybrid map table, which `hpgen stream --schema map` writes: core
variables are columns, the sparse ones are keys of the `measurements` / `states` maps
(Nullable values, so a missing key is NULL). The Schemas dashboard compares it with the wide
and the narrow table, which are no longer streamed.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

CONNECTION = "heatpump-demo"
SOURCE = "Heat pump telemetry (map)"
TABLE = "heatpump.telemetry_map_b"
# Core measurements and counters (hpgen.catalog, core=True, kind != state): columns of the map table.
# Every other measurement is a key of the `measurements` map.
CORE_MEASUREMENTS = [
    "t_outdoor", "t_flow", "t_return", "t_flow_setpoint", "t_dhw", "t_room", "t_suction", "t_discharge",
    "t_evaporator", "p_high", "p_low", "compressor_freq", "fan_speed", "flow_rate", "eev_position",
    "inverter_temp", "supply_voltage", "current", "power_in", "heat_out", "cop", "energy_in_wh",
    "heat_out_wh", "compressor_starts", "compressor_run_min", "defrost_count"]
CORE = set(CORE_MEASUREMENTS) | {"op_mode", "compressor_on", "defrost_active", "dhw_active", "backup_heater_on",
                                  "circ_pump_on", "fan_on", "error_code", "alarm_active", "sg_ready_state",
                                  "silent_mode", "four_way_valve"}
OUT = Path(__file__).parent / "dashboards"

# The "last 10 minutes" the React app's KPI tiles use: relative to the newest data, not the clock.
LAST10 = f"ts >= (SELECT max(ts) FROM {TABLE}) - INTERVAL 10 MINUTE"
OP_MODE_LABEL = "transform(op_mode, [0, 1, 2, 3], ['standby', 'heating', 'dhw', 'cooling'], toString(op_mode))"
ERROR_LABEL = ("transform(error_code, [0, 101, 202, 303, 404, 505], ['none', 'high pressure trip', 'low pressure trip', "
               "'flow sensor fault', 'communication fault', 'inverter overtemperature'], 'unknown')")


PUMP_DASHBOARD = "Heat pumps · Pump detail"
# Row click on a table with a Pump column: open the Pump detail dashboard for that pump (same time range).
OPEN_PUMP = {"type": "dashboard", "target": {"mode": "template", "template": PUMP_DASHBOARD}, "whereLanguage": "sql",
             "filters": [{"kind": "variableTemplate", "variableName": "pump", "template": "{{Pump}}"}]}


def tile(name: str, display: str, sql: str, x: int, y: int, w: int, h: int, description: str = "",
         on_click: dict | None = None) -> dict:
    cfg = {
        "displayType": display,
        "granularity": "auto",
        "alignDateRangeToGranularity": True,
        "configType": "sql",
        "sqlTemplate": sql.strip(),
        "connection": CONNECTION,
        "source": SOURCE,
        "name": name,
    }
    if description:
        cfg["description"] = description
    if on_click:
        cfg["onClick"] = on_click
    return {"id": uuid.uuid4().hex[:22], "x": x, "y": y, "w": w, "h": h, "config": cfg}


def static(name: str, var: str, options: list[str], single: bool = True) -> dict:
    f = {"id": str(uuid.uuid4()), "name": name, "variableName": var, "type": "STATIC_LIST",
         "options": options, "isBroadcastEnabled": False, "isVariableEnabled": True}
    if single:
        f["maxSelections"] = 1
    return f


def sql_query(name: str, var: str, sql: str, single: bool = True) -> dict:
    """Dropdown filled by a query on the connection (no source, no time filter)."""
    f = {"id": str(uuid.uuid4()), "name": name, "variableName": var, "type": "SQL_QUERY", "connection": CONNECTION,
         "sqlTemplate": sql, "isBroadcastEnabled": False, "isVariableEnabled": True}
    if single:
        f["maxSelections"] = 1
    return f


def expression(name: str, var: str, expr: str, single: bool = True) -> dict:
    f = {"id": str(uuid.uuid4()), "name": name, "variableName": var, "type": "QUERY_EXPRESSION",
         "expression": expr, "source": SOURCE, "isBroadcastEnabled": False, "isVariableEnabled": True}
    if single:
        f["maxSelections"] = 1
    return f


def dashboard(name: str, tiles: list[dict], filters: list[dict]) -> dict:
    return {"version": "0.1.0", "name": name, "tiles": tiles, "filters": filters, "containers": []}


# ---------------------------------------------------------------- Fleet overview (Fleet.tsx)

METRICS = {
    "Defrost share of run time (%)": "100 * sumIf(t.defrost_active, t.compressor_on = 1) / countIf(t.compressor_on = 1)",
    "Heating COP": "avgIf(t.cop, t.op_mode = 1 AND t.defrost_active = 0)",
    "Time in alarm (%)": "100 * avg(t.alarm_active)",
    "Low-side pressure while running (bar)": "avgIf(t.p_low, t.compressor_on = 1)",
}


def multi_if(var_alias: str, cases: dict[str, str]) -> str:
    """multiIf over a variable's value; the first case is the default (variable not set)."""
    items = list(cases.items())
    parts = [f"{var_alias} = '{k}', {v}" for k, v in items[1:]]
    return f"multiIf({', '.join(parts)}, {items[0][1]})"


def fleet() -> dict:
    kpi = lambda expr: f"SELECT {expr} AS value\nFROM {TABLE}\nWHERE {LAST10}"  # noqa: E731
    tiles = [
        tile("Pumps reporting (last 10 min)", "number", kpi("uniq(pump_id)"), 0, 0, 5, 5),
        tile("Compressors running (%)", "number", kpi("round(100 * avg(compressor_on), 1)"), 5, 0, 5, 5),
        tile("Avg heating COP", "number", kpi("round(avgIf(cop, op_mode = 1 AND defrost_active = 0), 2)"), 10, 0, 5, 5),
        tile("Fleet electrical load (MW)", "number", kpi("round(sum(power_in) / 10 / 1000, 2)"), 15, 0, 5, 5),
        tile("Pumps in alarm", "number", kpi("uniqIf(pump_id, alarm_active = 1)"), 20, 0, 4, 5),
        tile("Fleet electrical load vs. heat delivered (kW)", "line", f"""
SELECT $__timeInterval(ts) AS t,
       round(avg(power_in) * uniq(pump_id)) AS `Electrical input (kW)`,
       round(avg(heat_out) * uniq(pump_id)) AS `Heat output (kW)`
FROM {TABLE}
WHERE $__timeFilter(ts)
GROUP BY t ORDER BY t""", 0, 5, 24, 11, "Average per pump × pumps reporting, per bucket."),
        tile("Fleet KPI by pump attribute", "bar", f"""
WITH coalesce($metric, 'Defrost share of run time (%)') AS m,
     coalesce($dim, 'firmware') AS d
SELECT multiIf(d = 'model', p.model, d = 'country', p.country, d = 'source', p.source, p.firmware) AS grp,
       round({multi_if('m', METRICS)}, 3) AS v
FROM {TABLE} AS t
INNER JOIN heatpump.pumps AS p ON p.pump_id = t.pump_id
WHERE $__timeFilter(t.ts)
GROUP BY grp ORDER BY grp""", 0, 16, 12, 12, "Pick the metric and the pump attribute with the Metric and By filters above."),
        tile("Active alarms", "table", f"""
SELECT a.pump_id AS Pump,
       concat(toString(a.code), ' · ', a.label) AS Error,
       s.since AS `First error (24 h)`,
       p.model AS Model, p.firmware AS Firmware, p.country AS Country
FROM (
  SELECT pump_id, argMax(error_code, ts) AS code, argMax({ERROR_LABEL}, ts) AS label
  FROM {TABLE}
  WHERE {LAST10}
  GROUP BY pump_id HAVING code != 0
) AS a
LEFT JOIN (
  SELECT pump_id, min(ts) AS since
  FROM {TABLE}
  WHERE ts >= (SELECT max(ts) FROM {TABLE}) - INTERVAL 1 DAY - INTERVAL 10 MINUTE AND error_code != 0
  GROUP BY pump_id
) AS s ON s.pump_id = a.pump_id
LEFT JOIN heatpump.pumps AS p ON p.pump_id = a.pump_id
ORDER BY a.code, a.pump_id
LIMIT 50""", 12, 16, 12, 12, "Pumps whose latest report in the last 10 minutes carries an error code. Click a row to open the pump.",
             on_click=OPEN_PUMP),
    ]
    filters = [
        static("Metric", "metric", list(METRICS)),
        static("By", "dim", ["firmware", "source", "model", "country"]),
    ]
    return dashboard("Heat pumps · Fleet overview", tiles, filters)


# ---------------------------------------------------------------- Explorer (Explorer.tsx)

# Measurement dropdown: every measurement in the catalog (heatpump.variables), searchable, as in the React app.
MEASUREMENTS_SQL = "SELECT name FROM heatpump.variables FINAL WHERE kind = 'measurement' ORDER BY name"
AGGS = {"Average": "avg(n.value)", "Minimum": "min(n.value)", "Maximum": "max(n.value)",
        "95th percentile": "quantile(0.95)(n.value)", "Sum": "sum(n.value)"}
GROUPS = {"op_mode": "n.op_mode_label", "source": "p.source", "model": "p.model", "firmware": "p.firmware", "country": "p.country",
          "compressor_on": "n.compressor_label", "defrost_active": "n.defrost_label",
          "alarm_active": "n.alarm_label", "error_code": "n.error_label"}
MODELS = ["AW-12", "AW-16 Pro", "AW-6", "AW-9", "BW-10", "BW-14", "BW-6", "HX-12 Hybrid", "HX-8 Hybrid"]
SOURCES = ["air", "ground"]
FIRMWARES = ["4.2.1", "4.3.0", "5.0.2"]
COUNTRIES = ["AT", "CH", "DE", "DK", "FR", "IT", "NL", "NO", "PL", "SE"]

# The measurement is picked by name: a core column, else measurements[name]. mv is a constant, so
# the map read is one with_buckets bucket; a pump-minute without that key gives NULL.
MEASURE_VALUE = "multiIf({}, toFloat64(measurements[mv]))".format(
    ", ".join(f"mv = '{m}', toFloat64({m})" for m in CORE_MEASUREMENTS))
# One table: the state filters, the pump selection and the measurement come from the same row.
EXPLORER_FROM = f"""
FROM (
  WITH coalesce($measure, 'cop') AS mv
  SELECT pump_id, ts, leftPad(toString(pump_id), 4, '0') AS pump_s,
         {MEASURE_VALUE} AS value,
         {OP_MODE_LABEL} AS op_mode_label,
         if(compressor_on = 1, 'on', 'off') AS compressor_label,
         if(defrost_active = 1, 'on', 'off') AS defrost_label,
         if(alarm_active = 1, 'on', 'off') AS alarm_label,
         {ERROR_LABEL} AS error_label
  FROM {TABLE}
  WHERE $__timeFilter(ts)
    AND $__filter(op_mode_label, $op_mode)
    AND $__filter(compressor_label, $compressor_on)
    AND $__filter(defrost_label, $defrost_active)
    AND $__filter(alarm_label, $alarm_active)
    AND $__filter(pump_s, $pump)
    AND pump_id IN (SELECT pump_id FROM heatpump.pumps
                    WHERE $__filter(source, $source) AND $__filter(model, $model) AND $__filter(firmware, $firmware) AND $__filter(country, $country))
) AS n"""
EXPLORER_WITH = "WITH coalesce($measure, 'cop') AS mv, coalesce($agg, 'Average') AS ag"
EXPLORER_WHERE = "WHERE n.value IS NOT NULL"
AGG = multi_if("ag", AGGS)


def explorer() -> dict:
    top = lambda direction: f"""
{EXPLORER_WITH}
SELECT x.pump_id AS Pump, p.model AS Model, p.firmware AS Firmware, p.country AS Country,
       round(x.v, 2) AS Value, x.samples AS Samples
FROM (
  SELECT n.pump_id AS pump_id, {AGG} AS v, count() AS samples
  {EXPLORER_FROM.strip()}
  {EXPLORER_WHERE}
  GROUP BY n.pump_id
  ORDER BY v {direction} LIMIT 15
) AS x
LEFT JOIN heatpump.pumps AS p ON p.pump_id = x.pump_id
ORDER BY x.v {direction}"""  # noqa: E731
    tiles = [
        tile("Measurement over time", "line", f"""
{EXPLORER_WITH}
SELECT $__timeInterval(n.ts) AS t, mv AS measurement, round({AGG}, 3) AS v
{EXPLORER_FROM.strip()}
{EXPLORER_WHERE}
GROUP BY t, measurement ORDER BY t""", 0, 0, 24, 11,
             "Rows (pump-minutes) that match the state filters and the pump selection; aggregation per time bucket."),
        tile("Measurement by group", "bar", f"""
{EXPLORER_WITH}, coalesce($group_by, 'op_mode') AS g
SELECT {multi_if('g', GROUPS)} AS grp, round({AGG}, 3) AS v
{EXPLORER_FROM.strip()}
INNER JOIN heatpump.pumps AS p ON p.pump_id = n.pump_id
{EXPLORER_WHERE}
GROUP BY grp ORDER BY grp""", 0, 11, 8, 12, "Grouped by the Group by filter: a pump attribute or a core state."),
        tile("Lowest 15 pumps", "table", top("ASC"), 8, 11, 8, 12,
             "Under-performers are where the service team looks first. Click a row to open the pump.", on_click=OPEN_PUMP),
        tile("Highest 15 pumps", "table", top("DESC"), 16, 11, 8, 12, "Click a row to open the pump.", on_click=OPEN_PUMP),
    ]
    filters = [
        sql_query("Measurement", "measure", MEASUREMENTS_SQL),
        static("Aggregation", "agg", list(AGGS)),
        static("Group by", "group_by", list(GROUPS)),
        static("op_mode", "op_mode", ["standby", "heating", "dhw", "cooling"], single=False),
        static("compressor_on", "compressor_on", ["on", "off"], single=False),
        static("defrost_active", "defrost_active", ["on", "off"], single=False),
        static("alarm_active", "alarm_active", ["on", "off"], single=False),
        static("Source", "source", SOURCES, single=False),
        static("Model", "model", MODELS, single=False),
        static("Firmware", "firmware", FIRMWARES, single=False),
        static("Country", "country", COUNTRIES, single=False),
        expression("Pumps", "pump", "leftPad(toString(pump_id), 4, '0')", single=False),
    ]
    return dashboard("Heat pumps · State × measurement explorer", tiles, filters)


# ---------------------------------------------------------------- Pump detail (Pump.tsx)

PUMP = "pump_id = toUInt32(ifNull($pump, '1'))"


def pump() -> dict:
    counter = lambda expr: f"SELECT {expr} AS value\nFROM {TABLE}\nWHERE {PUMP} AND $__timeFilter(ts)"  # noqa: E731
    series = lambda cols: f"SELECT $__timeInterval(ts) AS t,\n       {cols}\nFROM {TABLE}\nWHERE {PUMP} AND $__timeFilter(ts)\nGROUP BY t ORDER BY t"  # noqa: E731
    tiles = [
        tile("Pump", "table", f"""
SELECT pump_id AS Pump, serial AS Serial, model AS Model, rated_kw AS `Rated kW`, source AS Source, firmware AS Firmware,
       country AS Country, install_date AS Installed
FROM heatpump.pumps FINAL
WHERE {PUMP}""", 0, 0, 8, 5, "Pick the pump with the Pump filter (default #1)."),
        tile("Electricity in range (kWh)", "number", counter("round((max(energy_in_wh) - min(energy_in_wh)) / 1000, 1)"), 8, 0, 4, 5),
        tile("Seasonal performance (heat ÷ electricity)", "number",
             counter("round((max(heat_out_wh) - min(heat_out_wh)) / nullIf(max(energy_in_wh) - min(energy_in_wh), 0), 2)"), 12, 0, 4, 5),
        tile("Compressor starts", "number", counter("max(compressor_starts) - min(compressor_starts)"), 16, 0, 4, 5),
        tile("Defrosts", "number", counter("max(defrost_count) - min(defrost_count)"), 20, 0, 4, 5),
        tile("Operating mode (minutes per bucket)", "stacked_bar", f"""
SELECT $__timeInterval(ts) AS t, {OP_MODE_LABEL} AS mode, count() AS minutes
FROM {TABLE}
WHERE {PUMP} AND $__timeFilter(ts)
GROUP BY t, mode ORDER BY t""", 0, 5, 24, 7),
        tile("Temperatures (°C)", "line", series(
            "round(avg(t_outdoor), 1) AS Outdoor, round(avg(t_flow), 1) AS Flow, "
            "round(avg(t_return), 1) AS Return, round(avg(t_dhw), 1) AS `Hot water tank`"), 0, 12, 12, 10),
        tile("Power (kW)", "line", series(
            "round(avg(power_in), 2) AS `Electrical input`, round(avg(heat_out), 2) AS `Heat output`"), 12, 12, 12, 10),
        tile("COP while running", "line", series("round(avgIf(cop, compressor_on = 1), 2) AS COP"), 0, 22, 12, 10),
    ]
    # ClickStack sorts the dropdown values as strings; zero-padding makes that order numeric (toUInt32 drops the zeros).
    filters = [expression("Pump", "pump", "leftPad(toString(pump_id), 4, '0')")]
    return dashboard(PUMP_DASHBOARD, tiles, filters)


# ---------------------------------------------------------------- Schemas (Schemas.tsx)

def narrow_source(vars_: list[str], prefilter: str) -> str:
    """Same as dashboard/src/source.ts: pivot only the requested variables back to one row per pump-minute."""
    core = {"cop", "compressor_on", "defrost_active", "t_outdoor", "t_flow", "t_return", "t_dhw", "power_in", "heat_out"}
    in_list = ", ".join(f"'{v}'" for v in vars_)
    if len(vars_) == 1:
        return (f"(SELECT pump_id, ts, value AS {vars_[0]} FROM heatpump.telemetry_narrow "
                f"WHERE var IN ({in_list}) AND {prefilter})")
    cols = ",\n         ".join(
        f"anyIf(value, var = '{v}') AS {v}" if v in core else f"anyIf(toNullable(value), var = '{v}') AS {v}"
        for v in vars_)
    return (f"(\n  SELECT pump_id, ts,\n         {cols}\n  FROM heatpump.telemetry_narrow\n"
            f"  WHERE var IN ({in_list}) AND {prefilter}\n  GROUP BY pump_id, ts\n)")


def map_source(vars_: list[str], prefilter: str) -> str:
    """Same as dashboard/src/source.ts: core variables as columns, sparse ones as map keys."""
    cols = ", ".join(v if v in CORE else f"measurements['{v}'] AS {v}" for v in vars_)
    return f"(SELECT pump_id, ts, {cols} FROM {TABLE} WHERE {prefilter})"


SCHEMA_SOURCE = {
    "wide": lambda vars_, prefilter: "heatpump.telemetry",
    "narrow": narrow_source,
    "map": map_source,
}
TIME = "$__timeFilter(ts)"
SCENARIOS = [
    ("core", "State filter + measurement, all pumps", "line", ["cop", "compressor_on", "defrost_active"], TIME,
     lambda src: f"SELECT $__timeInterval(ts) AS t, avg(cop) AS v\nFROM {src}\nWHERE {TIME} AND compressor_on = 1 AND defrost_active = 0\nGROUP BY t ORDER BY t"),
    ("pump", "One pump, 8 variables", "line",
     ["t_outdoor", "t_flow", "t_return", "t_dhw", "power_in", "heat_out", "cop", "compressor_on"], f"pump_id = 1 AND {TIME}",
     lambda src: (f"SELECT $__timeInterval(ts) AS t, avg(t_outdoor), avg(t_flow), avg(t_return), avg(t_dhw), "
                  f"avg(power_in), avg(heat_out), avgIf(cop, compressor_on = 1)\nFROM {src}\nWHERE pump_id = 1 AND {TIME}\nGROUP BY t ORDER BY t")),
    ("fleet", "Fleet KPI by firmware (join)", "bar", ["defrost_active", "compressor_on"], TIME,
     lambda src: (f"SELECT p.firmware AS firmware, 100 * sumIf(defrost_active, compressor_on = 1) / countIf(compressor_on = 1) AS v\n"
                  f"FROM {src} AS t\nINNER JOIN heatpump.pumps AS p ON p.pump_id = t.pump_id\n"
                  f"WHERE $__timeFilter(t.ts)\nGROUP BY p.firmware ORDER BY p.firmware")),
    ("sparse", "Sparse measurement + state filter", "line", ["m_sensor_0008", "compressor_on"], TIME,
     lambda src: f"SELECT $__timeInterval(ts) AS t, avg(m_sensor_0008) AS v\nFROM {src}\nWHERE {TIME} AND compressor_on = 1\nGROUP BY t ORDER BY t"),
    ("sparse1", "One sparse variable, all pumps", "line", ["m_sensor_0008"], TIME,
     lambda src: f"SELECT toStartOfHour(ts) AS t, avg(m_sensor_0008) AS v\nFROM {src}\nWHERE {TIME}\nGROUP BY t ORDER BY t"),
    ("one", "One variable, all pumps", "line", ["t_outdoor"], TIME,
     lambda src: f"SELECT toStartOfHour(ts) AS t, avg(t_outdoor) AS v\nFROM {src}\nWHERE {TIME}\nGROUP BY t ORDER BY t"),
]


def schemas() -> dict:
    tiles = [
        tile("Storage", "table", """
SELECT table AS Table, sum(rows) AS Rows,
       formatReadableSize(sum(data_compressed_bytes)) AS Compressed,
       formatReadableSize(sum(data_uncompressed_bytes)) AS Uncompressed,
       round(sum(data_uncompressed_bytes) / sum(data_compressed_bytes), 1) AS Ratio,
       count() AS Parts
FROM system.parts
WHERE database = 'heatpump' AND table IN ('telemetry', 'telemetry_narrow', 'telemetry_map_b') AND active
GROUP BY table ORDER BY table""", 0, 0, 12, 6,
             "The same simulated data in three layouts. Only telemetry_map_b is streamed; wide and narrow end where the stream was switched."),
        tile("Query cost per scenario (last hour, from query_log)", "table", """
SELECT extract(query, 'hp:([a-z0-9]+):') AS Scenario,
       extract(query, 'hp:[a-z0-9]+:([a-z]+)') AS Schema,
       count() AS Runs,
       round(avg(query_duration_ms)) AS `Avg ms`,
       formatReadableQuantity(avg(read_rows)) AS `Rows read`,
       formatReadableSize(avg(read_bytes)) AS `Bytes read`,
       formatReadableSize(avg(memory_usage)) AS `Peak memory`
FROM clusterAllReplicas('default', system.query_log)
WHERE event_time > now() - INTERVAL 1 HOUR AND type = 'QueryFinish'
  AND query LIKE '%/* hp:%' AND query NOT LIKE '%system.query_log%'
GROUP BY Scenario, Schema ORDER BY Scenario, Schema""", 12, 0, 12, 6,
             "Timings of the scenario tiles below. Refresh the dashboard, then this tile, to compare the schemas."),
    ]
    y = 6
    for key, title, display, vars_, prefilter, build in SCENARIOS:
        for i, (schema, make_source) in enumerate(SCHEMA_SOURCE.items()):
            sql = f"/* hp:{key}:{schema} */\n" + build(make_source(vars_, prefilter))
            tiles.append(tile(f"{title} · {schema}", display, sql, 8 * i, y, 8, 8))
        y += 8
    return dashboard("Heat pumps · Schemas", tiles, [])


# ---------------------------------------------------------------- Legacy View
# The fleet overview as a fixed daily report: nothing after the end of the previous day (midnight
# UTC, the server's time zone) and every metric in fixed 5-minute buckets, whatever the time range
# and ClickStack's auto granularity. The KPI tiles show the day's last bucket (23:55-24:00).

CUTOFF = "toStartOfDay(now())"
BUCKET5 = "toStartOfFiveMinutes(ts)"
UNTIL_CUTOFF = f"$__timeFilter(ts) AND ts < {CUTOFF}"
LAST_BUCKET = f"ts >= {CUTOFF} - INTERVAL 5 MINUTE AND ts < {CUTOFF}"


def legacy() -> dict:
    kpi = lambda expr: f"SELECT {expr} AS value\nFROM {TABLE}\nWHERE {LAST_BUCKET}"  # noqa: E731
    last = "Last 5 minutes of the previous day (23:55-24:00 UTC)."
    tiles = [
        tile("Pumps reporting", "number", kpi("uniq(pump_id)"), 0, 0, 5, 5, last),
        tile("Compressors running (%)", "number", kpi("round(100 * avg(compressor_on), 1)"), 5, 0, 5, 5, last),
        tile("Avg heating COP", "number", kpi("round(avgIf(cop, op_mode = 1 AND defrost_active = 0), 2)"), 10, 0, 5, 5,
             last),
        tile("Fleet electrical load (MW)", "number", kpi("round(sum(power_in) / 5 / 1000, 2)"), 15, 0, 5, 5,
             last + " Sum over the pumps, averaged over the 5 one-minute reports."),
        tile("Pumps in alarm", "number", kpi("uniqIf(pump_id, alarm_active = 1)"), 20, 0, 4, 5, last),
        tile("Fleet electrical load vs. heat delivered (kW, 5 min)", "line", f"""
SELECT {BUCKET5} AS t,
       round(avg(power_in) * uniq(pump_id)) AS `Electrical input (kW)`,
       round(avg(heat_out) * uniq(pump_id)) AS `Heat output (kW)`
FROM {TABLE}
WHERE {UNTIL_CUTOFF}
GROUP BY t ORDER BY t""", 0, 5, 24, 10, "Average per pump × pumps reporting, per 5-minute bucket, up to the end of the previous day."),
        tile("Fleet KPI by pump attribute (5 min)", "line", f"""
WITH coalesce($metric, 'Defrost share of run time (%)') AS m,
     coalesce($dim, 'firmware') AS d
SELECT toStartOfFiveMinutes(t.ts) AS bucket,
       multiIf(d = 'model', p.model, d = 'country', p.country, d = 'source', p.source, p.firmware) AS grp,
       round({multi_if('m', METRICS)}, 3) AS v
FROM {TABLE} AS t
INNER JOIN heatpump.pumps AS p ON p.pump_id = t.pump_id
WHERE $__timeFilter(t.ts) AND t.ts < {CUTOFF}
GROUP BY bucket, grp ORDER BY bucket, grp""", 0, 15, 12, 12,
             "One line per value of the pump attribute. Pick the metric and the attribute with the Metric and By filters."),
        tile("Fleet state (%, 5 min)", "line", f"""
SELECT {BUCKET5} AS t,
       round(100 * avg(compressor_on), 1) AS `Compressor on`,
       round(100 * avg(defrost_active), 1) AS `Defrost`,
       round(100 * avg(dhw_active), 1) AS `Hot water`,
       round(100 * avg(backup_heater_on), 1) AS `Backup heater`,
       round(100 * avg(alarm_active), 1) AS `In alarm`
FROM {TABLE}
WHERE {UNTIL_CUTOFF}
GROUP BY t ORDER BY t""", 12, 15, 12, 12, "Share of pump-minutes in each state, per 5-minute bucket."),
        tile("Alarms at the end of the previous day", "table", f"""
SELECT a.pump_id AS Pump,
       concat(toString(a.code), ' · ', a.label) AS Error,
       s.since AS `First error (that day)`,
       p.model AS Model, p.firmware AS Firmware, p.country AS Country
FROM (
  SELECT pump_id, argMax(error_code, ts) AS code, argMax({ERROR_LABEL}, ts) AS label
  FROM {TABLE}
  WHERE {LAST_BUCKET}
  GROUP BY pump_id HAVING code != 0
) AS a
LEFT JOIN (
  SELECT pump_id, min(ts) AS since
  FROM {TABLE}
  WHERE ts >= {CUTOFF} - INTERVAL 1 DAY AND ts < {CUTOFF} AND error_code != 0
  GROUP BY pump_id
) AS s ON s.pump_id = a.pump_id
LEFT JOIN heatpump.pumps AS p ON p.pump_id = a.pump_id
ORDER BY a.code, a.pump_id
LIMIT 50""", 0, 27, 24, 10, "Pumps whose last report before midnight UTC carries an error code. Click a row to open the pump.",
             on_click=OPEN_PUMP),
    ]
    filters = [
        static("Metric", "metric", list(METRICS)),
        static("By", "dim", ["firmware", "source", "model", "country"]),
    ]
    return dashboard("Legacy View", tiles, filters)


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for slug, d in [("1-fleet", fleet()), ("2-explorer", explorer()), ("3-pump", pump()), ("4-schemas", schemas()),
                    ("5-legacy", legacy())]:
        (OUT / f"{slug}.json").write_text(json.dumps(d, indent=2, ensure_ascii=False) + "\n")
        print(f"{slug}.json: {len(d['tiles'])} tiles, {len(d['filters'])} filters")
