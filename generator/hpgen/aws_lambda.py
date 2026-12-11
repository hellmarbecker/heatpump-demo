"""AWS Lambda entry point: `hpgen stream --schema map`, one invocation per minute.

EventBridge Scheduler calls `handler` once a minute (see deploy/). Each run:

1. reads the ClickHouse coordinates from Secrets Manager (JSON with host, port, username,
   password, secure; ARN in CH_SECRET_ARN),
2. finds the newest minute in heatpump.telemetry_map_b,
3. loads the pickled Simulator from S3 (STATE_BUCKET / STATE_KEY) if it continues exactly that
   minute, else builds a new one the way `hpgen stream` does (counters continued from ClickHouse),
4. generates every complete minute since then (at most MAX_CATCHUP_MIN per run, so a long gap is
   filled over several runs), inserts them, and saves the simulator back to S3.

Saving the state is what keeps the data seamless: a new Simulator restarts weather noise, heating
cycles and borehole drawdown, which shows as a step in the data. A gap of more than
MAX_GAP_DAYS is not filled; the run starts at the current minute instead.

Run locally (uses .env, state in a local file instead of S3):
    uv run python -m hpgen.aws_lambda --local-state /tmp/hpgen-state.pkl.gz
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import pickle
import time
from datetime import datetime, timezone

from .cli import TABLE, build_fleet, connect, fleet_size, insert, last_counters, log, max_ts
from .sim import Simulator

MAX_CATCHUP_MIN = int(os.environ.get("MAX_CATCHUP_MIN", "180"))
MAX_GAP_DAYS = 7
FLUSH_MIN = 30  # insert in chunks of this many minutes while catching up


def _load_secret() -> None:
    arn = os.environ.get("CH_SECRET_ARN")
    if not arn:
        return
    import boto3

    s = json.loads(boto3.client("secretsmanager").get_secret_value(SecretId=arn)["SecretString"])
    for k in ("host", "port", "username", "password", "secure"):
        if k in s:
            os.environ[f"CLICKHOUSE_{k.upper()}"] = str(s[k])


class _S3State:
    def __init__(self, bucket: str, key: str):
        import boto3

        self.s3, self.bucket, self.key = boto3.client("s3"), bucket, key

    def load(self) -> dict | None:
        try:
            body = self.s3.get_object(Bucket=self.bucket, Key=self.key)["Body"].read()
        except self.s3.exceptions.NoSuchKey:
            return None
        return pickle.loads(gzip.decompress(body))

    def save(self, state: dict) -> None:
        self.s3.put_object(Bucket=self.bucket, Key=self.key,
                           Body=gzip.compress(pickle.dumps(state, protocol=5), compresslevel=1))


class _FileState:
    def __init__(self, path: str):
        self.path = path

    def load(self) -> dict | None:
        try:
            with open(self.path, "rb") as f:
                return pickle.loads(gzip.decompress(f.read()))
        except FileNotFoundError:
            return None

    def save(self, state: dict) -> None:
        with open(self.path, "wb") as f:
            f.write(gzip.compress(pickle.dumps(state, protocol=5), compresslevel=1))


def step(store, now: int | None = None) -> dict:
    """Write every complete minute since the newest row (bounded); return a summary."""
    client = connect()
    table = TABLE["map"]
    now = (now or int(time.time())) // 60 * 60  # start of the current, still running minute
    last = max_ts(client, table)
    start = last + 60 if last and now - last <= MAX_GAP_DAYS * 86400 else now - 60
    if start >= now:
        return {"written_minutes": 0, "next": start}
    end = min(now, start + MAX_CATCHUP_MIN * 60)

    n = fleet_size(client)
    state = store.load()
    if state and state.get("next_minute") == start and state.get("pumps") == n:
        sim, how = state["sim"], "continued from saved state"
    else:
        counters = last_counters(client, n, start, table)
        sim, how = Simulator(build_fleet(n), start, counters=counters), "new simulator"
    log(f"{datetime.fromtimestamp(start, timezone.utc):%Y-%m-%d %H:%M} -> "
        f"{datetime.fromtimestamp(end, timezone.utc):%H:%M} UTC, {n:,} pumps, {how}")

    buf, minute = [], start
    while minute < end:
        buf.append(sim.tick(minute))
        minute += 60
        if len(buf) >= FLUSH_MIN or minute >= end:
            insert(client, buf, ["map"])
            buf = []
            # save after every insert, so a timeout loses at most one chunk and the next run
            # still finds a state that matches the newest row
            store.save({"next_minute": minute, "pumps": n, "sim": sim})
    return {"written_minutes": (end - start) // 60, "next": end, "behind_minutes": (now - end) // 60, "how": how}


def handler(event, context):  # noqa: ARG001 - Lambda signature
    _load_secret()
    store = _S3State(os.environ["STATE_BUCKET"], os.environ.get("STATE_KEY", "hpgen/state.pkl.gz"))
    result = step(store)
    log(json.dumps(result))
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Run one Lambda step locally")
    p.add_argument("--local-state", required=True, help="file to keep the simulator state in")
    log(json.dumps(step(_FileState(p.parse_args().local_state))))
