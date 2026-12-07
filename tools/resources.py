"""Service sizing check: CPU and memory per replica, and where the CPU goes.

    uv run --project generator python tools/resources.py [--hours 4]

Uses system.metric_log and system.query_log on all replicas (clusterAllReplicas). "cores" is
OSCPUVirtualTimeMicroseconds per second, i.e. average cores busy in that second.
"""

from __future__ import annotations

import argparse

from _ch import client, show


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hours", type=int, default=4)
    a = ap.parse_args()
    c = client()
    p = {"h": a.hours}
    show(c, """
SELECT hostname() AS h, metric, value FROM clusterAllReplicas('default', system.asynchronous_metrics)
WHERE metric IN ('CGroupMaxCPU', 'CGroupMemoryTotal', 'CGroupMemoryUsed') ORDER BY h, metric""", "Replica size")
    show(c, """
SELECT h, round(avg(cpu), 2) AS avg_cores, round(quantile(0.99)(cpu), 2) AS p99_cores, round(max(cpu), 2) AS max_cores,
       formatReadableSize(avg(mem)) AS avg_mem, formatReadableSize(max(mem)) AS max_mem
FROM (SELECT hostname() AS h, ProfileEvent_OSCPUVirtualTimeMicroseconds / 1e6 AS cpu, CurrentMetric_MemoryTracking AS mem
      FROM clusterAllReplicas('default', system.metric_log) WHERE event_time > now() - INTERVAL {h:UInt32} HOUR)
GROUP BY h ORDER BY h""", f"Per replica, last {a.hours} h", parameters=p)
    show(c, """
SELECT toStartOfTenMinutes(event_time) AS t, round(sum(cpu) / 600, 2) AS avg_cores_all_replicas,
       formatReadableSize(max(mem)) AS max_mem_one_replica, max(merges) AS max_merges
FROM (SELECT event_time, ProfileEvent_OSCPUVirtualTimeMicroseconds / 1e6 AS cpu, CurrentMetric_MemoryTracking AS mem,
             CurrentMetric_Merge AS merges
      FROM clusterAllReplicas('default', system.metric_log) WHERE event_time > now() - INTERVAL {h:UInt32} HOUR)
GROUP BY t ORDER BY t""", "Per 10 minutes", parameters=p)
    show(c, """
SELECT query_kind, count() AS n, round(avg(query_duration_ms)) AS avg_ms, formatReadableSize(max(memory_usage)) AS max_mem,
       round(sum(ProfileEvents['OSCPUVirtualTimeMicroseconds']) / 1e6) AS cpu_s
FROM clusterAllReplicas('default', system.query_log)
WHERE type = 'QueryFinish' AND event_time > now() - INTERVAL {h:UInt32} HOUR
GROUP BY query_kind ORDER BY cpu_s DESC""", "Queries by kind", parameters=p)


if __name__ == "__main__":
    main()
