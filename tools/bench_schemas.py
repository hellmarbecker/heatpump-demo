"""Benchmark the six Schemas-tab scenarios on the wide, the narrow and the map tables.

Same SQL as dashboard/src/source.ts and pages/Schemas.tsx. Each query runs once cold and three
times warm; time, rows, bytes and memory come from the query summary (wait_end_of_query=1), the
projection used from system.query_log. Every table's results are compared with the first's.

    uv run --project generator python tools/bench_schemas.py                    # last 24 h, heatpump
    uv run --project generator python tools/bench_schemas.py --db heatpump_load --hours 1
    uv run --project generator python tools/bench_schemas.py --tables wide narrow narrow_pk

`map` / `map_b` are the hybrid Map tables (core variables as columns, sparse ones as map keys)
with basic and with_buckets serialization; build them with tools/map_table.py [--buckets]. Only
one table is streamed at a time (since 2026-12-08: map_b), so the window ends at the oldest max(ts)
of the wide/map tables compared.

`narrow_pk` is the (pump_id, ts)-ordered experiment table (README: "Experiment: narrow ordered
by (pump_id, ts)"); it no longer exists, recreate it with tools/narrow_pk.py first.
"""

from __future__ import annotations

import argparse
import math
import time
import uuid

from _ch import client
from hpgen.catalog import CATALOG

CORE = {v.name for v in CATALOG if v.core}
TIME = "ts >= {from:DateTime} AND ts < {to:DateTime}"
PF = f"pump_id = 1 AND {TIME}"
KIND = {v.name: v.kind for v in CATALOG}
MAP_OF = {"state": "states", "measurement": "measurements"}
TABLES = {"wide": "telemetry", "narrow": "telemetry_narrow", "narrow_pk": "telemetry_narrow_pk",
          "map": "telemetry_map", "map_b": "telemetry_map_b"}


def source(db: str, table: str, vs: list[str], pre: str) -> str:
    if table == "wide":
        return f"{db}.telemetry"
    t = f"{db}.{TABLES[table]}"
    if table.startswith("map"):  # core = column; sparse = map key, absent key = NULL as in the wide table
        cols = ", ".join(v if v in CORE else f"{MAP_OF[KIND[v]]}['{v}'] AS {v}"
                         for v in vs)
        return f"(SELECT pump_id, ts, {cols} FROM {t} WHERE {pre})"
    inl = "[" + ",".join(f"'{v}'" for v in vs) + "]"
    if len(vs) == 1:
        return f"(SELECT pump_id, ts, value AS {vs[0]} FROM {t} WHERE var IN {inl} AND {pre})"
    cols = ", ".join(f"anyIf(value, var = '{v}') AS {v}" if v in CORE else f"anyIf(toNullable(value), var = '{v}') AS {v}"
                     for v in vs)
    return f"(SELECT pump_id, ts, {cols} FROM {t} WHERE var IN {inl} AND {pre} GROUP BY pump_id, ts)"


def scenarios(db: str) -> dict:
    s = lambda t, vs, pre=TIME: source(db, t, vs, pre)  # noqa: E731
    return {
        "core": lambda t: f"SELECT toStartOfInterval(ts, INTERVAL 15 MINUTE) AS t, avg(cop) FROM {s(t, ['cop', 'compressor_on', 'defrost_active'])} WHERE {TIME} AND compressor_on = 1 AND defrost_active = 0 GROUP BY t ORDER BY t",
        "pump": lambda t: f"SELECT toStartOfInterval(ts, INTERVAL 15 MINUTE) AS t, avg(t_outdoor), avg(t_flow), avg(t_return), avg(t_dhw), avg(power_in), avg(heat_out), avgIf(cop, compressor_on = 1) FROM {s(t, ['t_outdoor', 't_flow', 't_return', 't_dhw', 'power_in', 'heat_out', 'cop', 'compressor_on'], PF)} WHERE {PF} GROUP BY t ORDER BY t",
        "fleet": lambda t: f"SELECT p.firmware, 100 * sumIf(defrost_active, compressor_on = 1) / countIf(compressor_on = 1) FROM {s(t, ['defrost_active', 'compressor_on'])} AS t INNER JOIN {db}.pumps AS p ON p.pump_id = t.pump_id WHERE t.ts >= {{from:DateTime}} AND t.ts < {{to:DateTime}} GROUP BY p.firmware ORDER BY p.firmware",
        "sparse": lambda t: f"SELECT toStartOfInterval(ts, INTERVAL 15 MINUTE) AS t, avg(m_sensor_0008) FROM {s(t, ['m_sensor_0008', 'compressor_on'])} WHERE {TIME} AND compressor_on = 1 GROUP BY t ORDER BY t",
        "sparse1": lambda t: f"SELECT toStartOfHour(ts) AS t, avg(m_sensor_0008) FROM {s(t, ['m_sensor_0008'])} WHERE {TIME} GROUP BY t ORDER BY t",
        "one": lambda t: f"SELECT toStartOfHour(ts) AS t, avg(t_outdoor) FROM {s(t, ['t_outdoor'])} WHERE {TIME} GROUP BY t ORDER BY t",
    }


def same(x, y) -> bool:
    def eq(u, v):
        if isinstance(u, float) and isinstance(v, float):
            return (math.isnan(u) and math.isnan(v)) or abs(u - v) < 1e-6 * max(1, abs(u))
        return u == v
    return len(x) == len(y) and all(all(eq(u, v) for u, v in zip(r1, r2)) for r1, r2 in zip(x, y))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default="heatpump")
    ap.add_argument("--hours", type=float, default=24, help="window length, ending 2 minutes ago")
    ap.add_argument("--tables", nargs="+", default=["wide", "narrow"], choices=list(TABLES))
    a = ap.parse_args()
    c = client()
    newest = ", ".join(f"(SELECT max(ts) + 1 FROM {a.db}.{TABLES[t]})" for t in a.tables if not t.startswith("narrow"))
    p = {"to": c.command(f"SELECT least(toStartOfMinute(now()) - INTERVAL 2 MINUTE, {newest or 'now()'})")}
    p["from"] = c.command(f"SELECT toDateTime({{t:DateTime}}) - {int(a.hours * 3600)}", parameters={"t": p["to"]})
    print("window", p["from"], "-", p["to"], flush=True)
    sc = scenarios(a.db)
    ids, stats, results = [], {}, {}
    for k, f in sc.items():
        for t in a.tables:
            sql = f(t)
            c.query(sql, parameters=p)  # cold
            for _ in range(3):
                q = str(uuid.uuid4())
                r = c.query(sql, parameters=p, settings={"query_id": q, "wait_end_of_query": 1, "use_query_cache": 0})
                ids.append((k, t, q))
                sm = r.summary
                stats[q] = (int(sm["elapsed_ns"]) / 1e6, int(sm["read_rows"]), int(sm["read_bytes"]), int(sm.get("memory_usage", 0)))
                results[(k, t)] = r.result_rows
        base = results[(k, a.tables[0])]
        print(k, "results match:", all(same(base, results[(k, t)]) for t in a.tables[1:]), flush=True)
    # query_log is flushed asynchronously; wait for the last query before reading projections
    for _ in range(12):
        if c.command(f"SELECT count() FROM clusterAllReplicas('default', system.query_log) WHERE type = 'QueryFinish' AND query_id = '{ids[-1][2]}'"):
            break
        time.sleep(15)
    qid = "[" + ",".join(f"'{q}'" for *_, q in ids) + "]"
    proj = {r[0]: r[1] for r in c.query(f"SELECT query_id, projections FROM clusterAllReplicas('default', system.query_log) "
                                        f"WHERE type = 'QueryFinish' AND query_id IN {qid}").result_rows}
    print("\nscenario | table | ms (3 warm) | rows read | MB read | MB peak memory | projections")
    for k in sc:
        for t in a.tables:
            xs = [stats[q] + (proj.get(q, "?"),) for kk, tt, q in ids if kk == k and tt == t]
            ms = sorted(round(x[0]) for x in xs)
            print(f"{k} | {t} | {ms[0]}–{ms[-1]} | {xs[0][1]:,} | {xs[0][2] / 1e6:.1f} | {max(x[3] for x in xs) / 1e6:.1f} | {xs[0][4]}")


if __name__ == "__main__":
    main()
