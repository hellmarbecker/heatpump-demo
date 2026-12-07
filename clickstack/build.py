"""Generate ClickStack dashboard files that mirror the React dashboard's four pages.

    python clickstack/build.py        # writes clickstack/dashboards/*.json

Import each file in ClickStack: Dashboards > Import. Every tile is a raw SQL tile on the
"heatpump-demo" connection; the source "Heat pump telemetry (wide)" (heatpump.telemetry,
timestamp column ts) must exist first.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

CONNECTION = "heatpump-demo"
SOURCE = "Heat pump telemetry (wide)"
OUT = Path(__file__).parent / "dashboards"

# The "last 10 minutes" the React app's KPI tiles use: relative to the newest data, not the clock.
LAST10 = "ts >= (SELECT max(ts) FROM heatpump.telemetry) - INTERVAL 10 MINUTE"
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
    kpi = lambda expr: f"SELECT {expr} AS value\nFROM heatpump.telemetry\nWHERE {LAST10}"  # noqa: E731
    tiles = [
        tile("Pumps reporting (last 10 min)", "number", kpi("uniq(pump_id)"), 0, 0, 5, 5),
        tile("Compressors running (%)", "number", kpi("round(100 * avg(compressor_on), 1)"), 5, 0, 5, 5),
        tile("Avg heating COP", "number", kpi("round(avgIf(cop, op_mode = 1 AND defrost_active = 0), 2)"), 10, 0, 5, 5),
        tile("Fleet electrical load (MW)", "number", kpi("round(sum(power_in) / 10 / 1000, 2)"), 15, 0, 5, 5),
        tile("Pumps in alarm", "number", kpi("uniqIf(pump_id, alarm_active = 1)"), 20, 0, 4, 5),
        tile("Fleet electrical load vs. heat delivered (kW)", "line", """
SELECT $__timeInterval(ts) AS t,
       round(avg(power_in) * uniq(pump_id)) AS `Electrical input (kW)`,
       round(avg(heat_out) * uniq(pump_id)) AS `Heat output (kW)`
FROM heatpump.telemetry
WHERE $__timeFilter(ts)
GROUP BY t ORDER BY t""", 0, 5, 24, 11, "Average per pump × pumps reporting, per bucket."),
        tile("Fleet KPI by pump attribute", "bar", f"""
WITH coalesce($metric, 'Defrost share of run time (%)') AS m,
     coalesce($dim, 'firmware') AS d
SELECT multiIf(d = 'model', p.model, d = 'country', p.country, p.firmware) AS grp,
       round({multi_if('m', METRICS)}, 3) AS v
FROM heatpump.telemetry AS t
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
  FROM heatpump.telemetry
  WHERE {LAST10}
  GROUP BY pump_id HAVING code != 0
) AS a
LEFT JOIN (
  SELECT pump_id, min(ts) AS since
  FROM heatpump.telemetry
  WHERE ts >= (SELECT max(ts) FROM heatpump.telemetry) - INTERVAL 1 DAY - INTERVAL 10 MINUTE AND error_code != 0
  GROUP BY pump_id
) AS s ON s.pump_id = a.pump_id
LEFT JOIN heatpump.pumps AS p ON p.pump_id = a.pump_id
ORDER BY a.code, a.pump_id
LIMIT 50""", 12, 16, 12, 12, "Pumps whose latest report in the last 10 minutes carries an error code. Click a row to open the pump.",
             on_click=OPEN_PUMP),
    ]
    filters = [
        static("Metric", "metric", list(METRICS)),
        static("By", "dim", ["firmware", "model", "country"]),
    ]
    return dashboard("Heat pumps · Fleet overview", tiles, filters)


# ---------------------------------------------------------------- Explorer (Explorer.tsx)

# Measurement dropdown: every measurement in the catalog (heatpump.variables), searchable, as in the React app.
MEASUREMENTS_SQL = "SELECT name FROM heatpump.variables FINAL WHERE kind = 'measurement' ORDER BY name"
AGGS = {"Average": "avg(n.value)", "Minimum": "min(n.value)", "Maximum": "max(n.value)",
        "95th percentile": "quantile(0.95)(n.value)", "Sum": "sum(n.value)"}
GROUPS = {"op_mode": "w.op_mode_label", "model": "p.model", "firmware": "p.firmware", "country": "p.country",
          "compressor_on": "w.compressor_label", "defrost_active": "w.defrost_label",
          "alarm_active": "w.alarm_label", "error_code": "w.error_label"}
MODELS = ["AW-12", "AW-16 Pro", "AW-6", "AW-9", "HX-12 Hybrid", "HX-8 Hybrid"]
FIRMWARES = ["4.2.1", "4.3.0", "5.0.2"]
COUNTRIES = ["AT", "CH", "DE", "DK", "FR", "IT", "NL", "NO", "PL", "SE"]

# The measurement comes from the narrow table (any variable by name); the state filters and the
# pump selection are applied on the wide table and joined on (pump_id, ts).
EXPLORER_FROM = f"""
FROM heatpump.telemetry_narrow AS n
INNER JOIN (
  SELECT pump_id, ts, leftPad(toString(pump_id), 4, '0') AS pump_s,
         {OP_MODE_LABEL} AS op_mode_label,
         if(compressor_on = 1, 'on', 'off') AS compressor_label,
         if(defrost_active = 1, 'on', 'off') AS defrost_label,
         if(alarm_active = 1, 'on', 'off') AS alarm_label,
         {ERROR_LABEL} AS error_label
  FROM heatpump.telemetry
  WHERE $__timeFilter(ts)
    AND $__filter(op_mode_label, $op_mode)
    AND $__filter(compressor_label, $compressor_on)
    AND $__filter(defrost_label, $defrost_active)
    AND $__filter(alarm_label, $alarm_active)
    AND $__filter(pump_s, $pump)
    AND pump_id IN (SELECT pump_id FROM heatpump.pumps
                    WHERE $__filter(model, $model) AND $__filter(firmware, $firmware) AND $__filter(country, $country))
) AS w ON w.pump_id = n.pump_id AND w.ts = n.ts"""
EXPLORER_WITH = "WITH coalesce($measure, 'cop') AS mv, coalesce($agg, 'Average') AS ag"
EXPLORER_WHERE = "WHERE n.var = mv AND $__timeFilter(n.ts)"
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
SELECT $__timeInterval(n.ts) AS t, n.var AS measurement, round({AGG}, 3) AS v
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
        static("Model", "model", MODELS, single=False),
        static("Firmware", "firmware", FIRMWARES, single=False),
        static("Country", "country", COUNTRIES, single=False),
        expression("Pumps", "pump", "leftPad(toString(pump_id), 4, '0')", single=False),
    ]
    return dashboard("Heat pumps · State × measurement explorer", tiles, filters)


# ---------------------------------------------------------------- Pump detail (Pump.tsx)

PUMP = "pump_id = toUInt32(ifNull($pump, '1'))"


def pump() -> dict:
    counter = lambda expr: f"SELECT {expr} AS value\nFROM heatpump.telemetry\nWHERE {PUMP} AND $__timeFilter(ts)"  # noqa: E731
    series = lambda cols: f"SELECT $__timeInterval(ts) AS t,\n       {cols}\nFROM heatpump.telemetry\nWHERE {PUMP} AND $__timeFilter(ts)\nGROUP BY t ORDER BY t"  # noqa: E731
    tiles = [
        tile("Pump", "table", f"""
SELECT pump_id AS Pump, serial AS Serial, model AS Model, rated_kw AS `Rated kW`, firmware AS Firmware,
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
FROM heatpump.telemetry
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
WHERE database = 'heatpump' AND table IN ('telemetry', 'telemetry_narrow') AND active
GROUP BY table ORDER BY table""", 0, 0, 12, 6, "The same simulated data in both layouts."),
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
             "Timings of the scenario tiles below. Refresh the dashboard, then this tile, to compare wide and narrow."),
    ]
    y = 6
    for key, title, display, vars_, prefilter, build in SCENARIOS:
        for i, schema in enumerate(("wide", "narrow")):
            src = "heatpump.telemetry" if schema == "wide" else narrow_source(vars_, prefilter)
            sql = f"/* hp:{key}:{schema} */\n" + build(src)
            tiles.append(tile(f"{title} · {schema}", display, sql, 12 * i, y, 12, 8))
        y += 8
    return dashboard("Heat pumps · Schemas", tiles, [])


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for slug, d in [("1-fleet", fleet()), ("2-explorer", explorer()), ("3-pump", pump()), ("4-schemas", schemas())]:
        (OUT / f"{slug}.json").write_text(json.dumps(d, indent=2, ensure_ascii=False) + "\n")
        print(f"{slug}.json: {len(d['tiles'])} tiles, {len(d['filters'])} filters")
