"""hpgen: create the schema and feed simulated heat pump telemetry into ClickHouse.

  hpgen init --pumps 1000            create tables, load catalog + fleet
  hpgen ddl                          print the generated DDL
  hpgen backfill --days 3            load history (batch mode)
  hpgen stream                       live data, one insert per minute
  hpgen stream --flush-every 15      live data, uploaded in 15-minute batches
  hpgen stream --speedup 60          simulated clock runs 60x faster than real time
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timezone

import clickhouse_connect
import numpy as np
import pyarrow as pa

from .fleet import build_fleet
from .schema import DB, all_ddl, variable_rows
from .sim import Simulator

COUNTER_COLS = ["energy_in_wh", "heat_out_wh", "compressor_starts", "compressor_run_min", "defrost_count"]


def connect():
    return clickhouse_connect.get_client(
        host=os.getenv("CH_HOST", "localhost"),
        port=int(os.getenv("CH_PORT", "8123")),
        username=os.getenv("CH_USER", "default"),
        password=os.getenv("CH_PASSWORD", "heatpump"),
        secure=os.getenv("CH_SECURE", "0") == "1",
        compress="lz4",
        send_receive_timeout=600,
    )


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


def last_counters(client, n: int, before: int) -> dict | None:
    """Continue cumulative counters from the data already in ClickHouse."""
    cols = ", ".join(f"argMax({c}, ts)" for c in COUNTER_COLS)
    rows = client.query(
        f"SELECT pump_id, {cols} FROM {DB}.telemetry "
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


def insert(client, tables: list[pa.Table]) -> None:
    t = pa.concat_tables(tables)
    t0 = time.time()
    client.insert_arrow(f"{DB}.telemetry", t, settings={"max_insert_threads": 4})
    log(f"  inserted {t.num_rows:,} rows x {t.num_columns} cols in {time.time() - t0:.1f}s")


# ------------------------------------------------------------------ commands
def cmd_ddl(args) -> None:
    print(";\n\n".join(all_ddl()) + ";")


def cmd_init(args) -> None:
    client = connect()
    if args.drop:
        for t in ("telemetry", "pumps", "variables"):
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
        realtime: bool, speedup: float) -> None:
    n = fleet_size(client)
    fleet = build_fleet(n)
    counters = last_counters(client, n, start)
    log(f"fleet: {n:,} pumps; counters {'continued from ClickHouse' if counters else 'initialised'}")
    sim = Simulator(fleet, start, counters=counters)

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
            insert(client, buf)
            buf, buf_rows = [], 0
    if buf:
        insert(client, buf)


def cmd_backfill(args) -> None:
    client = connect()
    end = parse_time(args.end)
    start = parse_time(args.start) if args.start else end - int(args.days * 86400)
    log(f"backfill {datetime.fromtimestamp(start, timezone.utc)} -> {datetime.fromtimestamp(end, timezone.utc)}")
    t0 = time.time()
    run(client, start, end, args.batch_rows, 1, realtime=False, speedup=1)
    log(f"done in {time.time() - t0:.0f}s")


def cmd_stream(args) -> None:
    client = connect()
    if args.start:
        start = parse_time(args.start)
    else:
        last = client.query(f"SELECT max(ts) FROM {DB}.telemetry").result_rows[0][0]
        last_min = int(last.replace(tzinfo=timezone.utc).timestamp()) // 60 * 60 if last else 0
        now = parse_time("now")
        # resume right after existing data if it is recent, otherwise start now
        start = last_min + 60 if now - 6 * 3600 < last_min < now else now
    log(f"streaming from {datetime.fromtimestamp(start, timezone.utc)} "
        f"(flush every {args.flush_every} min, speedup {args.speedup}x) - Ctrl+C to stop")
    try:
        run(client, start, None, 0, args.flush_every, realtime=True, speedup=args.speedup)
    except KeyboardInterrupt:
        log("stopped")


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
    s.add_argument("--batch-rows", type=int, default=100_000, help="rows per INSERT")
    s.set_defaults(fn=cmd_backfill)

    s = sub.add_parser("stream", help="generate data continuously")
    s.add_argument("--flush-every", type=int, default=1, help="minutes of data per INSERT (1 = continuous)")
    s.add_argument("--speedup", type=float, default=1.0, help="simulated minutes per real minute")
    s.add_argument("--start", help="ISO time (UTC) of the first simulated minute")
    s.set_defaults(fn=cmd_stream)

    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
