"""Recreate the experiment table telemetry_narrow_pk: telemetry_narrow ordered by (pump_id, ts).

    uv run --project generator python tools/narrow_pk.py
    uv run --project generator python tools/bench_schemas.py --tables wide narrow narrow_pk

Copies the narrow data server-side in 6-hour slices up to 2 minutes ago and checks the row count.
README "Experiment: narrow ordered by (pump_id, ts)" has the results; the table was dropped
afterwards in favour of the by_pump projection. Drop it again when done:
DROP TABLE heatpump.telemetry_narrow_pk.
"""

import time
from datetime import timedelta

from _ch import client
from hpgen.schema import narrow_ddl

c = client(timeout=3600)
ddl = (narrow_ddl().replace("heatpump.telemetry_narrow", "heatpump.telemetry_narrow_pk")
       .replace("ORDER BY (var, pump_id, ts)", "ORDER BY (pump_id, ts)"))
# the experiment had no projection; the base order is already by pump
ddl = "\n".join(ln for ln in ddl.splitlines()
                if not any(s in ln for s in ("PROJECTION by_pump", "this copy ordered by pump", "rebuild the projection",
                                             "lightweight_mutation_projection_mode")))
ddl = ddl.replace("COMMENT 'States, counters and measurements all as Float64',", "COMMENT 'States, counters and measurements all as Float64'")
assert "ORDER BY (pump_id, ts)" in ddl
c.command(ddl)
c.command("TRUNCATE TABLE heatpump.telemetry_narrow_pk")
lo = c.command("SELECT min(ts) FROM heatpump.telemetry_narrow")
hi = c.query("SELECT toStartOfMinute(now()) - INTERVAL 2 MINUTE").result_rows[0][0]
t = lo.replace(minute=0, second=0)
t0 = time.time()
while t < hi:
    e = min(t + timedelta(hours=6), hi)
    c.command("INSERT INTO heatpump.telemetry_narrow_pk SELECT * FROM heatpump.telemetry_narrow WHERE ts >= {lo:DateTime} AND ts < {hi:DateTime}",
              parameters={"lo": t, "hi": e}, settings={"max_insert_threads": 4, "max_threads": 8})
    print(f"{t} - {e}", flush=True)
    t = e
a = c.command("SELECT count() FROM heatpump.telemetry_narrow WHERE ts < {hi:DateTime}", parameters={"hi": hi})
b = c.command("SELECT count() FROM heatpump.telemetry_narrow_pk")
print(f"done in {time.time() - t0:.0f}s: narrow {a:,} narrow_pk {b:,} {'OK' if a == b else 'MISMATCH'}")
