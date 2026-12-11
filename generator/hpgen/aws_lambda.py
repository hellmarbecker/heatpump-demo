"""AWS Lambda entry point: `hpgen stream --schema map`, inserting every 15 seconds.

EventBridge Scheduler calls `handler` once a minute (see deploy/). Each run:

1. reads the ClickHouse coordinates from Secrets Manager (JSON with host, port, username,
   password, secure; ARN in CH_SECRET_ARN),
2. finds the newest minute in heatpump.telemetry_map_b,
3. loads the pickled Simulator from S3 (STATE_BUCKET / STATE_KEY) if it continues exactly that
   minute, else builds a new one the way `hpgen stream` does (counters continued from ClickHouse),
4. catches up every complete minute it is behind (at most MAX_CATCHUP_MIN per run, so a long gap
   is filled over several runs),
5. then stays alive for RUN_SECONDS and sends the current minute in 15-second slices: each pump
   still reports once a minute (at a jittered second), and right after every :00/:15/:30/:45
   the reports whose timestamps fall in the slice just ended are inserted. A run started at
   second ~25 covers the next four boundaries and ends before the next run starts.

The state (simulator, the current minute's generated reports, how far they were sent) is saved
to S3 after every insert. Saving it is what keeps the data seamless: a new Simulator restarts
weather noise, heating cycles and borehole drawdown, which shows as a step in the data. A gap of
more than MAX_GAP_DAYS is not filled; the run starts at the current minute instead.

Run locally (uses .env, state in a local file instead of S3):
    uv run python -m hpgen.aws_lambda --local-state /tmp/hpgen-state.pkl.gz [--run-for 55]
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import pickle
import time

import pyarrow as pa
from datetime import datetime, timezone

from .cli import TABLE, build_fleet, connect, fleet_size, insert, last_counters, log, max_ts
from .sim import Simulator

MAX_CATCHUP_MIN = int(os.environ.get("MAX_CATCHUP_MIN", "60"))
RUN_SECONDS = float(os.environ.get("RUN_SECONDS", "57"))  # live part of one Lambda run
SLICE = 15  # seconds: insert cadence within the minute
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


def _slice(t: pa.Table, lo: int, hi: int) -> pa.Table:
    """Reports of one generated minute with lo <= ts < hi (unix seconds)."""
    ts = t.column("ts").cast(pa.int64()).to_numpy()
    return t.filter(pa.array((ts >= lo) & (ts < hi)))


def step(store, run_for: float = 0.0) -> dict:
    """Catch up complete minutes, then send the current minute in 15 s slices for run_for seconds."""
    t_end = time.time() + run_for
    client = connect()
    table = TABLE["map"]
    now = int(time.time())
    last = max_ts(client, table)  # minute of the newest row
    n = fleet_size(client)

    state = store.load()
    # older states (one insert per minute) have no "written_minute": they end at next_minute - 60
    if state and state.get("pumps") == n and state.get("written_minute", state["next_minute"] - 60) == last:
        sim, nxt = state["sim"], state["next_minute"]
        pending, sent, how = state.get("pending"), state.get("sent", nxt), "continued from saved state"
    else:
        nxt = last + 60 if last and now - last <= MAX_GAP_DAYS * 86400 else now // 60 * 60 - 60
        counters = last_counters(client, n, nxt, table)
        sim, pending, sent, how = Simulator(build_fleet(n), nxt, counters=counters), None, nxt, "new simulator"
    written = last
    log(f"from {datetime.fromtimestamp(sent, timezone.utc):%Y-%m-%d %H:%M:%S} UTC, {n:,} pumps, {how}")

    def save():
        store.save({"next_minute": nxt, "pumps": n, "sim": sim, "pending": pending, "sent": sent,
                    "written_minute": written})

    inserts = rows = caught_up = 0
    while True:
        now = time.time()
        cur = int(now) // 60 * 60  # start of the running minute
        if pending is None and nxt < cur:  # behind by complete minutes: bulk catch-up
            if caught_up >= MAX_CATCHUP_MIN:
                break
            end = min(cur, nxt + (MAX_CATCHUP_MIN - caught_up) * 60, nxt + FLUSH_MIN * 60)
            buf = []
            while nxt < end:
                buf.append(sim.tick(nxt))
                nxt += 60
            insert(client, buf, ["map"])
            caught_up += len(buf)
            inserts, rows, sent, written = inserts + 1, rows + sum(b.num_rows for b in buf), nxt, nxt - 60
            save()
            continue
        if pending is None:  # nxt == cur: generate the running minute, send it slice by slice
            pending, sent = sim.tick(nxt), nxt
        boundary = min(nxt + 60, nxt + (int(now) - nxt) // SLICE * SLICE)
        if boundary > sent:
            part = _slice(pending, sent, boundary)
            if part.num_rows:
                insert(client, [part], ["map"])
                inserts, rows, written = inserts + 1, rows + part.num_rows, nxt
            sent = boundary
            if sent == nxt + 60:
                nxt, pending, sent = nxt + 60, None, nxt + 60
            save()
            continue
        wake = (int(now) // SLICE + 1) * SLICE + 0.2  # just after the next slice boundary
        if wake > t_end:
            break
        time.sleep(max(wake - time.time(), 0))
    behind = (int(time.time()) - sent) // 60
    return {"inserts": inserts, "rows": rows, "caught_up_minutes": caught_up, "sent_until":
            datetime.fromtimestamp(sent, timezone.utc).strftime("%H:%M:%S"), "behind_minutes": behind, "how": how}


def handler(event, context):  # noqa: ARG001 - Lambda signature
    _load_secret()
    store = _S3State(os.environ["STATE_BUCKET"], os.environ.get("STATE_KEY", "hpgen/state.pkl.gz"))
    # stop well before the next once-a-minute run (and the function timeout)
    run_for = min(RUN_SECONDS, context.get_remaining_time_in_millis() / 1000 - 20) if context else RUN_SECONDS
    result = step(store, run_for)
    log(json.dumps(result))
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Run one Lambda step locally")
    p.add_argument("--local-state", required=True, help="file to keep the simulator state in")
    p.add_argument("--run-for", type=float, default=0.0, help="seconds to keep sending 15 s slices")
    a = p.parse_args()
    log(json.dumps(step(_FileState(a.local_state), a.run_for)))
