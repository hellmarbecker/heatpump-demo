"""Report for a load test run with tools/hpgen_db.py (README: "Load test: 100k pumps").

    uv run --project generator python tools/load_report.py [--db heatpump_load]

Covers the time since the first INSERT into the database: CPU and memory per replica, server-side
insert cost, merges, parts and projection sizes, rows per minute, and then the six scenarios over
the whole test window (tools/bench_schemas.py does the same for a sliding window).
"""

from __future__ import annotations

import argparse

from _ch import client, show
from bench_schemas import scenarios


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default="heatpump_load")
    a = ap.parse_args()
    db = a.db
    c = client()
    lo = c.command(f"SELECT min(ts) FROM {db}.telemetry")
    hi = c.command(f"SELECT max(ts) + 1 FROM {db}.telemetry")
    start = c.command(f"SELECT min(event_time) FROM clusterAllReplicas('default', system.query_log) "
                      f"WHERE has(databases, '{db}') AND query_kind = 'Insert' AND event_date >= today() - 1")
    p = {"lo": start, "db": db}
    print("data", lo, "-", hi, "| load started", start)
    show(c, """
SELECT hostname() AS h, round(avg(cpu), 2) AS avg_cores, round(quantile(0.95)(cpu), 2) AS p95, round(quantile(0.99)(cpu), 2) AS p99,
       round(max(cpu), 2) AS max_cores, formatReadableSize(avg(mem)) AS avg_mem, formatReadableSize(max(mem)) AS max_mem,
       max(merges) AS max_merges
FROM (SELECT ProfileEvent_OSCPUVirtualTimeMicroseconds / 1e6 AS cpu, CurrentMetric_MemoryTracking AS mem, CurrentMetric_Merge AS merges
      FROM clusterAllReplicas('default', system.metric_log) WHERE event_time > {lo:DateTime} + 300)
GROUP BY h""", "CPU (cores busy) and memory per replica", parameters=p)
    show(c, """
SELECT toStartOfTenMinutes(event_time) AS t, round(sum(cpu) / 600, 2) AS avg_cores_all_replicas,
       formatReadableSize(max(mem)) AS max_mem_one_replica
FROM (SELECT event_time, ProfileEvent_OSCPUVirtualTimeMicroseconds / 1e6 AS cpu, CurrentMetric_MemoryTracking AS mem
      FROM clusterAllReplicas('default', system.metric_log) WHERE event_time > {lo:DateTime})
GROUP BY t ORDER BY t""", "Per 10 minutes", parameters=p)
    show(c, """
SELECT arrayStringConcat(tables, ',') AS tbl, count() AS n, round(avg(query_duration_ms)) AS avg_ms, max(query_duration_ms) AS max_ms,
       formatReadableSize(max(memory_usage)) AS max_mem,
       round(avg(ProfileEvents['OSCPUVirtualTimeMicroseconds']) / 1e6, 1) AS avg_cpu_s, round(avg(written_rows)) AS rows
FROM clusterAllReplicas('default', system.query_log)
WHERE type = 'QueryFinish' AND query_kind = 'Insert' AND has(databases, {db:String}) AND event_time > {lo:DateTime}
GROUP BY tbl""", "Inserts, server side (wall time includes the client upload)", parameters=p)
    show(c, """
SELECT table, count() AS n, round(sum(ProfileEvents['OSCPUVirtualTimeMicroseconds']) / 1e6) AS cpu_s,
       formatReadableSize(max(peak_memory_usage)) AS peak_mem, formatReadableSize(sum(size_in_bytes)) AS written
FROM clusterAllReplicas('default', system.part_log)
WHERE database = {db:String} AND event_type = 'MergeParts' AND event_time > {lo:DateTime}
GROUP BY table""", "Merges", parameters=p)
    show(c, """SELECT table, count() AS parts, max(level) AS max_level, sum(rows) AS rows, formatReadableSize(sum(bytes_on_disk)) AS disk
FROM system.parts WHERE database = {db:String} AND active GROUP BY table""", "Parts", parameters=p)
    show(c, """SELECT table, name, sum(rows) AS rows, formatReadableSize(sum(bytes_on_disk)) AS disk
FROM system.projection_parts WHERE database = {db:String} AND active GROUP BY table, name""", "Projections", parameters=p)
    show(c, f"""SELECT count() / uniqExact(toStartOfMinute(ts)) AS rows_per_minute, uniqExact(toStartOfMinute(ts)) AS minutes,
       uniqExact(pump_id) AS pumps FROM {db}.telemetry""", "Completeness")
    pp = {"from": lo, "to": hi}
    print(f"## Scenarios over {lo} - {hi} (3 warm runs)\nscenario | table | ms | rows read | MB read | MB memory")
    for k, f in scenarios(db).items():
        for t in ("wide", "narrow"):
            runs = []
            for _ in range(4):
                sm = c.query(f(t), parameters=pp, settings={"wait_end_of_query": 1}).summary
                runs.append((int(sm["elapsed_ns"]) / 1e6, int(sm["read_rows"]), int(sm["read_bytes"]), int(sm.get("memory_usage", 0))))
            w = runs[1:]
            ms = sorted(x[0] for x in w)
            print(f"{k} | {t} | {ms[0]:.0f}–{ms[-1]:.0f} | {w[0][1]:,} | {w[0][2] / 1e6:.1f} | {max(x[3] for x in w) / 1e6:.0f}")


if __name__ == "__main__":
    main()
