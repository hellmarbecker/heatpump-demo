"""Build the Map-attributes variant of the telemetry table (README: "3. Map attributes").

Hybrid layout: the 38 core variables (reported by every pump) stay typed top-level columns,
copied from heatpump.telemetry with the same type, codec and comment. The ~1,760 sparse variables
go into two maps keyed by variable name, holding only what a pump reported (NULL in the wide
table = no key):

    states       Map(LowCardinality(String), Nullable(UInt8))     -- 288 sparse states
    measurements Map(LowCardinality(String), Nullable(Float32))   -- 1,474 sparse measurements

The values are Nullable so that `measurements['m_sensor_0008']` returns NULL for a missing key, as
the wide table does (a plain value type returns 0). That keeps a key lookup a pure subcolumn read;
`mapContains` would read all keys of every row.

    uv run --project generator python tools/map_table.py                 # heatpump.telemetry_map (basic)
    uv run --project generator python tools/map_table.py --buckets       # heatpump.telemetry_map_b (with_buckets)
    uv run --project generator python tools/map_table.py --drop          # recreate

The table is filled server-side from heatpump.telemetry, one day partition at a time, up to the
last full minute when the script starts. Run again without --drop to catch up from where the
table ends (e.g. before switching the stream to it: `hpgen stream --schema map` writes
telemetry_map_b directly). `--buckets` sets map_serialization_version = 'with_buckets' (also for insert-level
parts), which splits each map into key buckets so that reading one key does not decompress the
whole map. Parts are forced to the Wide format (min_bytes_for_wide_part = 0): these parts are
~200 MB and would otherwise be Compact, unlike the wide table's or any production-size part.
Prints rows, parts and sizes at the end.
"""

from __future__ import annotations

import argparse
import time

from _ch import client
from hpgen.catalog import CATALOG

CORE = [v.name for v in CATALOG if v.core]
MAPS = {  # map column -> (catalog kind of the sparse variables, value type)
    "states": ("state", "UInt8"),
    "measurements": ("measurement", "Float32"),
}


def ddl(c, db: str, table: str, buckets: bool) -> str:
    rows = c.query("SELECT name, type, compression_codec, comment FROM system.columns "
                   "WHERE database = {db:String} AND table = 'telemetry' AND name IN {n:Array(String)} ORDER BY position",
                   parameters={"db": db, "n": ["pump_id", "ts", *CORE]}).result_rows
    cols = [f"{n} {t} {codec}" + (f" COMMENT '{cm}'" if cm else "") for n, t, codec, cm in rows]
    cols += [f"{m} Map(LowCardinality(String), Nullable({t})) CODEC(ZSTD(1))" for m, (_, t) in MAPS.items()]
    settings = "index_granularity = 8192, min_bytes_for_wide_part = 0"  # Wide parts, as at production size
    if buckets:
        settings += (", map_serialization_version = 'with_buckets'"
                     ", map_serialization_version_for_zero_level_parts = 'with_buckets'")
    body = ",\n  ".join(cols)
    return f"""CREATE TABLE IF NOT EXISTS {db}.{table} (
  {body},
  INDEX idx_mkeys mapKeys(measurements) TYPE bloom_filter GRANULARITY 1
) ENGINE = MergeTree
PARTITION BY toYYYYMMDD(ts)
ORDER BY (pump_id, ts)
TTL ts + INTERVAL 180 DAY
SETTINGS {settings}
COMMENT 'Hybrid map variant of telemetry: core variables as columns, sparse ones as map keys (benchmark)'"""


def map_expr(kind: str, vtype: str) -> str:
    args = ", ".join(f"'{v.name}', {v.name}" for v in CATALOG if v.kind == kind and not v.core)
    return f"CAST(mapFilter((k, v) -> v IS NOT NULL, map({args})), 'Map(LowCardinality(String), Nullable({vtype}))')"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default="heatpump")
    ap.add_argument("--buckets", action="store_true", help="with_buckets map serialization (table telemetry_map_b)")
    ap.add_argument("--drop", action="store_true", help="drop and recreate the table")
    a = ap.parse_args()
    table = "telemetry_map_b" if a.buckets else "telemetry_map"
    c = client()
    if a.drop:
        c.command(f"DROP TABLE IF EXISTS {a.db}.{table} SYNC")
    c.command(ddl(c, a.db, table, a.buckets))
    end = c.command(f"SELECT toStartOfMinute(max(ts)) FROM {a.db}.telemetry")
    start = c.command(f"SELECT if(count() = 0, toDateTime(0), max(ts) + 1) FROM {a.db}.{table}")
    print(f"{a.db}.{table}: filling {start} .. {end}", flush=True)
    cols = ", ".join(["pump_id", "ts", *CORE, *MAPS])
    sel = ", ".join(["pump_id", "ts", *CORE] + [f"{map_expr(k, t)} AS {m}" for m, (k, t) in MAPS.items()])
    days = [r[0] for r in c.query(f"SELECT DISTINCT toDate(ts) AS d FROM {a.db}.telemetry "
                                  f"WHERE ts >= {{s:DateTime}} AND ts < {{e:DateTime}} ORDER BY d",
                                  parameters={"s": start, "e": end}).result_rows]
    for d in days:
        t0 = time.time()
        c.command(f"INSERT INTO {a.db}.{table} ({cols}) SELECT {sel} FROM {a.db}.telemetry "
                  f"WHERE toDate(ts) = {{d:Date}} AND ts >= {{s:DateTime}} AND ts < {{e:DateTime}}",
                  parameters={"d": d, "s": start, "e": end},
                  settings={"max_block_size": 8192, "max_insert_block_size": 262144, "max_execution_time": 3600})
        print(f"  {d}: {time.time() - t0:.0f} s", flush=True)
    r = c.query(f"SELECT sum(rows), count(), formatReadableSize(sum(data_compressed_bytes)), "
                f"formatReadableSize(sum(data_uncompressed_bytes)) FROM system.parts "
                f"WHERE database = '{a.db}' AND table = '{table}' AND active").result_rows[0]
    print(f"rows {r[0]:,}, parts {r[1]}, compressed {r[2]}, uncompressed {r[3]}, snapshot end {end}")


if __name__ == "__main__":
    main()
