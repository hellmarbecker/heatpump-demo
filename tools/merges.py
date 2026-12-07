"""Background merge cost of the wide and the narrow table, from system.part_log.

    uv run --project generator python tools/merges.py [--db heatpump] [--minutes 30]

Prints totals per table and merge algorithm over the tables' lifetime, the last N minutes as a
steady-state check, the current parts, and the merge settings that matter (README: "Background
merges"). OSCPUVirtualTimeMicroseconds is the CPU time; peak_memory_usage the merge's peak.
"""

from __future__ import annotations

import argparse

from _ch import client, show


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default="heatpump")
    ap.add_argument("--minutes", type=int, default=30)
    a = ap.parse_args()
    c = client()
    p = {"db": a.db, "m": a.minutes}
    tables = "table IN ('telemetry', 'telemetry_narrow')"
    show(c, f"""
SELECT table, merge_algorithm, count() AS n, round(sum(duration_ms) / 1000) AS dur_s,
       round(sum(ProfileEvents['OSCPUVirtualTimeMicroseconds']) / 1e6) AS cpu_s,
       formatReadableSize(max(peak_memory_usage)) AS peak_mem, formatReadableSize(avg(peak_memory_usage)) AS avg_mem,
       formatReadableSize(sum(read_bytes)) AS read_uncompressed, formatReadableSize(sum(size_in_bytes)) AS written,
       sum(read_rows) AS read_rows, sum(rows) AS out_rows
FROM clusterAllReplicas('default', system.part_log)
WHERE database = {{db:String}} AND {tables} AND event_type = 'MergeParts'
GROUP BY table, merge_algorithm ORDER BY table, merge_algorithm""", "Merges over the tables' lifetime", parameters=p)
    show(c, f"""
SELECT table, count() AS merges, round(sum(duration_ms) / 1000, 1) AS dur_s,
       round(sum(ProfileEvents['OSCPUVirtualTimeMicroseconds']) / 1e6, 1) AS cpu_s,
       round(sum(ProfileEvents['OSCPUVirtualTimeMicroseconds']) / 1e6 / ({{m:UInt32}} * 60), 3) AS avg_cores,
       formatReadableSize(max(peak_memory_usage)) AS peak_mem, sum(read_rows) AS rows
FROM clusterAllReplicas('default', system.part_log)
WHERE database = {{db:String}} AND {tables} AND event_type = 'MergeParts' AND event_time > now() - INTERVAL {{m:UInt32}} MINUTE
GROUP BY table""", f"Last {a.minutes} minutes (steady state)", parameters=p)
    show(c, f"""
SELECT table, count() AS parts, sum(rows) AS rows, formatReadableSize(sum(bytes_on_disk)) AS disk,
       min(level), max(level), formatReadableSize(max(bytes_on_disk)) AS biggest
FROM system.parts WHERE database = {{db:String}} AND active AND {tables} GROUP BY table""", "Active parts", parameters=p)
    show(c, """
SELECT name, value FROM system.merge_tree_settings
WHERE name IN ('vertical_merge_algorithm_min_rows_to_activate', 'vertical_merge_algorithm_min_columns_to_activate',
               'max_bytes_to_merge_at_max_space_in_pool', 'min_bytes_for_wide_part')""", "Server defaults")


if __name__ == "__main__":
    main()
