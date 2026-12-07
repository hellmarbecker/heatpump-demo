"""Copy the heatpump database from another service to the one in the repo .env, server to server.

    uv run --project generator python tools/copy_database.py --from-env /path/to/old.env

The target service (repo .env) pulls from the source with remoteSecure(), so the data never passes
through this machine. --from-env is a .env-style file with the source's CLICKHOUSE_HOST /
USERNAME / PASSWORD. Resumable: each time slice is skipped when its row count already matches,
otherwise deleted and copied again. Prints no secrets.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from _ch import REPO

import clickhouse_connect  # noqa: E402
from hpgen.config import _read_dotenv  # noqa: E402
from hpgen.schema import all_ddl  # noqa: E402

# Settings travel to the source service: read single-threaded, no prefetch (1,800 column buffers).
SETTINGS = {
    "telemetry": {"max_block_size": 1024, "max_threads": 1, "max_insert_threads": 1,
                  "allow_prefetched_read_pool_for_remote_filesystem": 0, "remote_filesystem_read_prefetch": 0,
                  "max_read_buffer_size": 262144, "min_insert_block_size_rows": 50_000},
    "telemetry_narrow": {"max_threads": 4, "max_insert_threads": 2,
                         "min_insert_block_size_rows": 10_000_000, "min_insert_block_size_bytes": 512 << 20},
}
STEP = {"telemetry": timedelta(hours=2), "telemetry_narrow": timedelta(hours=3)}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from-env", required=True, type=Path)
    a = ap.parse_args()
    old, new = _read_dotenv(a.from_env), _read_dotenv(REPO / ".env")
    if old["CLICKHOUSE_HOST"] == new["CLICKHOUSE_HOST"]:
        sys.exit("source and target are the same service")

    def client(e):
        return clickhouse_connect.get_client(host=e["CLICKHOUSE_HOST"], port=8443, username=e["CLICKHOUSE_USERNAME"],
                                             password=e["CLICKHOUSE_PASSWORD"], secure=True,
                                             connect_timeout=60, send_receive_timeout=3600)

    src, dst = client(old), client(new)
    log = lambda m: print(f"[{datetime.now():%H:%M:%S}] {m}", flush=True)  # noqa: E731
    remote = lambda table: (f"remoteSecure('{old['CLICKHOUSE_HOST']}:9440', 'heatpump', '{table}', "  # noqa: E731
                            f"'{old['CLICKHOUSE_USERNAME']}', '{old['CLICKHOUSE_PASSWORD']}')")
    for ddl in all_ddl():
        dst.command(ddl)
    for t in ("pumps", "variables"):
        dst.command(f"TRUNCATE TABLE heatpump.{t}")
        dst.command(f"INSERT INTO heatpump.{t} SELECT * FROM {remote(t)}")
        log(f"{t}: {dst.command(f'SELECT count() FROM heatpump.{t}')} rows")

    for table in ("telemetry", "telemetry_narrow"):
        lo, hi = src.query(f"SELECT min(ts), max(ts) FROM heatpump.{table}").result_rows[0]
        t = lo.replace(minute=0, second=0, tzinfo=timezone.utc)
        hi = hi.replace(tzinfo=timezone.utc) + timedelta(seconds=1)
        while t < hi:
            e = min(t + STEP[table], hi)
            p = {"lo": t, "hi": e}
            where = "ts >= {lo:DateTime} AND ts < {hi:DateTime}"
            count = lambda c: c.query(f"SELECT count() FROM heatpump.{table} WHERE {where}", parameters=p).result_rows[0][0]  # noqa: E731
            want, have = count(src), count(dst)
            for attempt in range(8):
                if have == want:
                    break
                if have:
                    dst.command(f"DELETE FROM heatpump.{table} WHERE {where}", parameters=p)
                try:
                    dst.command(f"INSERT INTO heatpump.{table} SELECT * FROM {remote(table)} WHERE {where}",
                                parameters=p, settings=SETTINGS[table])
                except Exception as ex:  # noqa: BLE001  (a shared source service's memory comes and goes)
                    log(f"{table} {t:%m-%d %H:%M}: attempt {attempt + 1} failed: {str(ex)[:120]}")
                    time.sleep(20 * (attempt + 1))
                have = count(dst)
            if have != want:
                sys.exit(f"MISMATCH in {table} {t}")
            log(f"{table} {t:%m-%d %H:%M}: {have:,} rows")
            t = e
    for table in ("pumps", "variables", "telemetry", "telemetry_narrow"):
        x, y = src.command(f"SELECT count() FROM heatpump.{table}"), dst.command(f"SELECT count() FROM heatpump.{table}")
        log(f"VERIFY {table}: source {x:,} target {y:,} {'OK' if x == y else 'MISMATCH'}")


if __name__ == "__main__":
    main()
