"""hpgen: create the schema and feed simulated heat pump telemetry into ClickHouse.

  hpgen init --pumps 1000            create tables, load catalog + fleet
  hpgen ddl                          print the generated DDL
  hpgen backfill --days 3            load history (batch mode)
  hpgen stream                       live data, one insert per minute
  hpgen stream --flush-every 15      live data, uploaded in 15-minute batches
  hpgen stream --speedup 60          simulated clock runs 60x faster than real time
  hpgen derive-narrow                fill the narrow table from the wide one (server-side)
  hpgen stream --schema both         write every batch to the wide and the narrow table
  hpgen stream --schema map          write to the hybrid map table telemetry_map_b only
  hpgen backfill --fill 0.05         sparser reports: at most 5% of the 1,800 variables per row
"""

from __future__ import annotations

import argparse

import sys
import time
from datetime import datetime, timezone

import clickhouse_connect
from clickhouse_connect.driver.exceptions import DatabaseError, OperationalError
import numpy as np
import pyarrow as pa

from .catalog import CATALOG
from .config import settings
from .fleet import build_fleet
from .schema import DB, all_ddl, unpivot_select, variable_rows
from .sim import DEFAULT_FILL, Simulator

COUNTER_COLS = ["energy_in_wh", "heat_out_wh", "compressor_starts", "compressor_run_min", "defrost_count"]


def connect():
    s = settings()
    log(f"ClickHouse: {'https' if s['secure'] else 'http'}://{s['host']}:{s['port']} as {s['username']}")
    # Inserts carry their own zstd compression (see insert), so no HTTP compression.
    # connect_timeout also bounds socket writes, so it must cover uploading a batch.
    return clickhouse_connect.get_client(**s, compress=False, connect_timeout=300, send_receive_timeout=600)


def is_remote() -> bool:
    return settings()["host"] not in ("localhost", "127.0.0.1", "::1")


def default_batch_rows() -> int:
    # Remote/Cloud services are often small and shared: keep each INSERT around 350 MB of
    # server memory (1,800 columns x 10k rows) instead of ~2 GB.
    return 10_000 if is_remote() else 100_000


FILL_HELP = (f"maximum share of the 1,800 variables present in one report, 0-1 (default {DEFAULT_FILL}); "
             "rows average 90%% of it; the 38 core variables are always present")
SCHEMA_HELP = ("target table(s); auto = wide, plus narrow once telemetry_narrow has data; "
               "map = telemetry_map_b only (create it with tools/map_table.py --buckets)")
SCHEMAS = ["auto", "wide", "narrow", "both", "map"]
TABLE = {"wide": "telemetry", "narrow": "telemetry_narrow", "map": "telemetry_map_b"}
# hybrid map table: core variables as columns, the sparse ones as keys of one map per kind
MAP_CORE = [v.name for v in CATALOG if v.core]
MAP_COLUMNS = {m: [v.name for v in CATALOG if v.kind == k and not v.core]
               for m, k in (("states", "state"), ("measurements", "measurement"))}
MAP_VALUE = {"states": np.uint8, "measurements": np.float32}  # Map(LowCardinality(String), Nullable(...))
RETRYABLE_CODES = ("Code: 241", "Code: 202", "Code: 252")  # memory limit, too many queries/parts


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def parse_time(s: str) -> int:
    if s == "now":
        return int(time.time()) // 60 * 60
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp()) // 60 * 60


def fleet_size(client) -> int:
    n = client.query(f"SELECT count() FROM {DB}.pumps").result_rows[0][0]
    if not n:
        sys.exit("No pumps found - run `hpgen init` first.")
    return int(n)


def last_counters(client, n: int, before: int, table: str = "telemetry") -> dict | None:
    """Continue cumulative counters from the data already in ClickHouse."""
    cols = ", ".join(f"argMax({c}, ts)" for c in COUNTER_COLS)
    rows = client.query(
        f"SELECT pump_id, {cols} FROM {DB}.{table} "
        f"WHERE ts >= {{lo:DateTime}} AND ts < {{hi:DateTime}} GROUP BY pump_id",
        parameters={"lo": before - 3 * 3600, "hi": before},
    ).result_rows
    if len(rows) < n:
        return None
    arr = np.array(rows, dtype=np.uint64)
    order = np.argsort(arr[:, 0])
    arr = arr[order]
    return {
        c: arr[:, i + 1].astype(np.uint64 if c.endswith("_wh") else np.uint32)
        for i, c in enumerate(COUNTER_COLS)
    }


def with_retry(what: str, fn) -> float:
    """Run fn() with backoff on transient errors; returns the duration of the successful try."""
    for attempt in range(1, 7):
        t0 = time.time()
        try:
            fn()
            return time.time() - t0
        except (DatabaseError, OperationalError) as e:
            msg = str(e)
            if attempt == 6 or not (isinstance(e, OperationalError) or any(c in msg for c in RETRYABLE_CODES)):
                raise
            wait = min(10 * 2 ** (attempt - 1), 120)
            log(f"  {what} failed ({msg.split('DB::Exception:')[-1][:80].strip()}); retry {attempt} in {wait}s")
            time.sleep(wait)
    raise AssertionError("unreachable")


def upload(client, table: str, t: pa.Table) -> None:
    """INSERT an Arrow table as an Arrow stream with zstd-compressed buffers.

    A failed INSERT of a single stream commits nothing, so retrying cannot duplicate rows.
    """
    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, t.schema, options=pa.ipc.IpcWriteOptions(compression="zstd")) as w:
        w.write_table(t)
    payload = sink.getvalue().to_pybytes()
    settings_ = {"max_insert_threads": 1 if is_remote() else 4}
    dt = with_retry(f"insert into {table}", lambda: client.raw_insert(
        f"{DB}.{table}", t.column_names, payload, settings=settings_, fmt="ArrowStream"))
    log(f"  {table}: inserted {t.num_rows:,} rows x {t.num_columns} cols ({len(payload) / 1e6:.0f} MB) "
        f"in {dt:.1f}s ({len(payload) / 1e6 / max(dt, 1e-3):.1f} MB/s)")


def to_narrow(t: pa.Table) -> pa.Table:
    """Unpivot a wide batch into (var, pump_id, ts, value): one row per reported data point.

    NULLs (not reported) produce no row.
    """
    t = t.combine_chunks()
    names = t.column_names[2:]
    n, k = t.num_rows, len(names)
    cols = [t.column(c).chunk(0) for c in names]
    present = np.concatenate([
        np.ones(n, bool) if a.null_count == 0 else a.is_valid().to_numpy(zero_copy_only=False) for a in cols])
    value = np.concatenate([a.to_numpy(zero_copy_only=False).astype(np.float64) for a in cols])[present]
    pump = np.tile(t.column("pump_id").to_numpy(), k)[present]
    ts = np.tile(t.column("ts").to_numpy(), k)[present]
    var = pa.DictionaryArray.from_arrays(
        pa.array(np.repeat(np.arange(k, dtype=np.int16), n)[present]), pa.array(names))
    return pa.table({"var": var, "pump_id": pump, "ts": pa.array(ts, type=pa.timestamp("s")), "value": value})


def to_map(t: pa.Table) -> pa.Table:
    """Turn a wide batch into the hybrid map layout of telemetry_map_b.

    Core columns are kept; every other reported (non-NULL) value becomes one key of the
    `states` or `measurements` map. NULLs (not reported) produce no key.
    """
    t = t.combine_chunks()
    n = t.num_rows
    out = {c: t.column(c) for c in ["pump_id", "ts", *MAP_CORE]}
    for m, names in MAP_COLUMNS.items():
        cols = [t.column(c).chunk(0) for c in names]
        present = np.stack([np.ones(n, bool) if a.null_count == 0 else a.is_valid().to_numpy(zero_copy_only=False)
                            for a in cols], axis=1)  # rows x variables
        values = np.stack([a.to_numpy(zero_copy_only=False) for a in cols], axis=1)
        rows, idx = np.nonzero(present)  # row-major: the keys of row 0 first
        offsets = np.zeros(n + 1, np.int32)
        np.cumsum(np.bincount(rows, minlength=n), out=offsets[1:])
        keys = pa.array(names).take(pa.array(idx.astype(np.int32)))
        items = pa.array(values[rows, idx].astype(MAP_VALUE[m]))
        out[m] = pa.MapArray.from_arrays(pa.array(offsets), keys, items)
    return pa.table(out)


def insert(client, tables: list[pa.Table], targets: list[str]) -> None:
    """Write one batch of simulated pump-minutes to the wide, narrow and/or map table.

    Rows are sorted by (pump_id, ts) first: neighbouring values are then similar, so zstd
    shrinks the payload ~3x (vs ~1.5x for LZ4 on time-major batches).
    """
    t = pa.concat_tables(tables).sort_by([("pump_id", "ascending"), ("ts", "ascending")])
    if "wide" in targets:
        upload(client, "telemetry", t)
    if "narrow" in targets:
        upload(client, "telemetry_narrow", to_narrow(t))
    if "map" in targets:
        upload(client, TABLE["map"], to_map(t))


def resolve_targets(client, schema: str) -> list[str]:
    if schema == "both":
        return ["wide", "narrow"]
    if schema in ("wide", "narrow", "map"):
        return [schema]
    # auto: always wide; narrow too once it has been populated (e.g. by derive-narrow)
    has_narrow = client.query(
        f"SELECT count() > 0 FROM system.parts WHERE database = '{DB}' AND table = 'telemetry_narrow' AND active"
    ).result_rows[0][0]
    return ["wide", "narrow"] if has_narrow else ["wide"]


def primary_table(targets: list[str]) -> str:
    """The table that resuming and counter continuation read from."""
    return TABLE["wide"] if "wide" in targets else TABLE["map"] if "map" in targets else TABLE["narrow"]


def max_ts(client, table: str) -> int | None:
    last = client.query(f"SELECT max(ts) FROM {DB}.{table}").result_rows[0][0]
    if not last or last.year < 2000:
        return None
    return int(last.replace(tzinfo=timezone.utc).timestamp()) // 60 * 60


# ------------------------------------------------------------------ commands
def cmd_ddl(args) -> None:
    print(";\n\n".join(all_ddl()) + ";")


def cmd_init(args) -> None:
    client = connect()
    if args.drop:
        for t in ("telemetry", "telemetry_narrow", "pumps", "variables"):
            client.command(f"DROP TABLE IF EXISTS {DB}.{t}")
        log("dropped existing tables")
    for ddl in all_ddl():
        client.command(ddl)
    client.command(f"TRUNCATE TABLE {DB}.variables")
    client.insert(f"{DB}.variables", variable_rows(),
                  column_names=["position", "name", "kind", "ch_type", "subsystem", "unit",
                                "description", "core", "value_labels"])
    fleet = build_fleet(args.pumps)
    rows = fleet.pump_rows()
    client.command(f"TRUNCATE TABLE {DB}.pumps")
    client.insert(f"{DB}.pumps", list(rows.values()), column_names=list(rows.keys()), column_oriented=True)
    log(f"created schema, 1800 variables, {args.pumps:,} pumps")


def run(client, start: int, end: int | None, flush_rows: int, flush_every: int,
        realtime: bool, speedup: float, targets: list[str], fill: float = DEFAULT_FILL) -> None:
    n = fleet_size(client)
    log(f"writing to: {', '.join(targets)}")
    fleet = build_fleet(n)
    # narrow rows carry no counter columns, so a narrow-only run continues from the wide table
    counters = last_counters(client, n, start, TABLE["map"] if targets == ["map"] else TABLE["wide"])
    log(f"fleet: {n:,} pumps; counters {'continued from ClickHouse' if counters else 'initialised'}")
    sim = Simulator(fleet, start, counters=counters, fill=fill)
    log(f"fill: at most {fill:.0%} of the 1,800 variables per report (core variables always)")

    minute, buf, buf_rows, ticks = start, [], 0, 0
    t_start = time.time()
    while end is None or minute < end:
        if realtime:
            # wait until the minute is over (scaled by speedup); catch up without sleeping
            due = t_start + (minute + 60 - start) / speedup if speedup != 1 else minute + 60
            delay = due - time.time()
            if delay > 0:
                time.sleep(delay)
        t0 = time.time()
        buf.append(sim.tick(minute))
        buf_rows += n
        ticks += 1
        gen_s = time.time() - t0
        minute += 60
        if (realtime and ticks % flush_every == 0) or (not realtime and buf_rows >= flush_rows):
            log(f"{datetime.fromtimestamp(minute - 60, timezone.utc):%Y-%m-%d %H:%M} UTC "
                f"(generated last tick in {gen_s:.2f}s)")
            insert(client, buf, targets)
            buf, buf_rows = [], 0
    if buf:
        insert(client, buf, targets)


def cmd_backfill(args) -> None:
    client = connect()
    end = parse_time(args.end)
    targets = resolve_targets(client, args.schema)
    if args.resume:
        last = max_ts(client, primary_table(targets))
        if last is None:
            sys.exit("--resume: no telemetry yet")
        start = last + 60
    else:
        start = parse_time(args.start) if args.start else end - int(args.days * 86400)
    log(f"backfill {datetime.fromtimestamp(start, timezone.utc)} -> {datetime.fromtimestamp(end, timezone.utc)}")
    t0 = time.time()
    rows = args.batch_rows or default_batch_rows()
    run(client, start, end, rows, 1, realtime=False, speedup=1, targets=targets, fill=args.fill)
    log(f"done in {time.time() - t0:.0f}s")


def cmd_stream(args) -> None:
    client = connect()
    if args.start:
        start = parse_time(args.start)
    else:
        targets = resolve_targets(client, args.schema)
        last_min = max_ts(client, primary_table(targets)) or 0
        now = parse_time("now")
        # resume right after existing data if it is recent, otherwise start now
        start = last_min + 60 if now - 6 * 3600 < last_min < now else now
    log(f"streaming from {datetime.fromtimestamp(start, timezone.utc)} "
        f"(flush every {args.flush_every} min, speedup {args.speedup}x) - Ctrl+C to stop")
    try:
        run(client, start, None, 0, args.flush_every, realtime=True, speedup=args.speedup,
            targets=resolve_targets(client, args.schema), fill=args.fill)
    except KeyboardInterrupt:
        log("stopped")


def cmd_derive_narrow(args) -> None:
    """Fill telemetry_narrow from telemetry inside ClickHouse, one hour per INSERT ... SELECT.

    Nothing crosses the network, so this is much faster than uploading 1,800x the rows.
    Resumable: restarts at the last hour started and re-does it.
    """
    client = connect()
    lo, hi = max_ts(client, "telemetry"), None
    first = client.query(f"SELECT toUnixTimestamp(min(ts)) FROM {DB}.telemetry").result_rows[0][0]
    if lo is None:
        sys.exit("telemetry is empty - nothing to derive")
    hi = lo + 60
    lo = int(first) // 3600 * 3600
    if args.start:
        lo = parse_time(args.start) // 3600 * 3600
    done = max_ts(client, "telemetry_narrow")
    if done is not None and not args.start:
        lo = max(lo, done // 3600 * 3600)  # redo the last (possibly partial) hour
    if args.end:
        hi = parse_time(args.end)
    client.command(f"DELETE FROM {DB}.telemetry_narrow WHERE ts >= {{lo:DateTime}} AND ts < {{hi:DateTime}}",
                   parameters={"lo": lo, "hi": hi})
    sql = unpivot_select("ts >= {lo:DateTime} AND ts < {hi:DateTime}")
    insert_settings = {
        "max_block_size": 4096,            # 4k wide rows -> fill x 7M narrow rows per block
        "max_threads": 2,
        "max_insert_threads": 1,
        "min_insert_block_size_rows": 4_000_000,  # ~400 MB per block; fewer, bigger parts
        "min_insert_block_size_bytes": 256 * 1024 * 1024,
    }
    log(f"derive-narrow {datetime.fromtimestamp(lo, timezone.utc)} -> {datetime.fromtimestamp(hi, timezone.utc)}")
    t_all = time.time()
    for h in range(lo, hi, 3600):
        h_end = min(h + 3600, hi)
        params = {"lo": h, "hi": h_end}

        def one_hour():
            try:
                client.command(f"INSERT INTO {DB}.telemetry_narrow {sql}", parameters=params, settings=insert_settings)
            except Exception:
                # INSERT ... SELECT may have committed some blocks: clear the hour before retrying
                client.command(f"DELETE FROM {DB}.telemetry_narrow WHERE ts >= {{lo:DateTime}} AND ts < {{hi:DateTime}}",
                               parameters=params)
                raise

        dt = with_retry("derive", one_hour)
        log(f"  {datetime.fromtimestamp(h, timezone.utc):%Y-%m-%d %H:00} UTC done in {dt:.1f}s")
    log(f"done in {time.time() - t_all:.0f}s")


def main() -> None:
    p = argparse.ArgumentParser(prog="hpgen", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("ddl", help="print generated DDL").set_defaults(fn=cmd_ddl)

    s = sub.add_parser("init", help="create tables and load catalog + fleet")
    s.add_argument("--pumps", type=int, default=1000)
    s.add_argument("--drop", action="store_true", help="drop existing tables first")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("backfill", help="load historical data as fast as possible")
    s.add_argument("--days", type=float, default=1.0)
    s.add_argument("--start", help="ISO time (UTC); overrides --days")
    s.add_argument("--end", default="now", help="ISO time (UTC) or 'now'")
    s.add_argument("--resume", action="store_true", help="start right after the newest row already loaded")
    s.add_argument("--schema", choices=SCHEMAS, default="auto", help=SCHEMA_HELP)
    s.add_argument("--fill", type=float, default=DEFAULT_FILL, help=FILL_HELP)
    s.add_argument("--batch-rows", type=int, default=None,
                   help="rows per INSERT (default 100k local, 10k for remote/Cloud)")
    s.set_defaults(fn=cmd_backfill)

    s = sub.add_parser("stream", help="generate data continuously")
    s.add_argument("--flush-every", type=int, default=1, help="minutes of data per INSERT (1 = continuous)")
    s.add_argument("--speedup", type=float, default=1.0, help="simulated minutes per real minute")
    s.add_argument("--start", help="ISO time (UTC) of the first simulated minute")
    s.add_argument("--schema", choices=SCHEMAS, default="auto", help=SCHEMA_HELP)
    s.add_argument("--fill", type=float, default=DEFAULT_FILL, help=FILL_HELP)
    s.set_defaults(fn=cmd_stream)

    s = sub.add_parser("derive-narrow", help="fill telemetry_narrow from telemetry, server-side")
    s.add_argument("--start", help="ISO time (UTC); default: resume / start of wide data")
    s.add_argument("--end", help="ISO time (UTC); default: end of wide data")
    s.set_defaults(fn=cmd_derive_narrow)

    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
