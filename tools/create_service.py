"""Create a ClickHouse Cloud service for the demo via the Cloud API and point the repo .env at it.

    uv run --project generator python tools/create_service.py [--name heatpump-demo] [--region eu-central-1]

Needs in the repo .env (or the environment): CLICKHOUSE_CLOUD_ORG_ID, CLICKHOUSE_CLOUD_KEY_ID and
CLICKHOUSE_CLOUD_KEY_SECRET (an API key with admin rights on the org). Defaults match the service
the README numbers were measured on: AWS, 2 replicas x 16 GiB (4 vCPU each), idle scaling after
15 min, open IP access list.

The new connection is appended to .env; existing CLICKHOUSE_* connection lines are kept but
commented out. Prints no secrets. The service takes a few minutes to become reachable.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import urllib.error
import urllib.request

from _ch import REPO

sys.path.insert(0, str(REPO / "generator"))
from hpgen.config import _read_dotenv  # noqa: E402

ENV = REPO / ".env"
CONN_KEYS = ("CLICKHOUSE_HOST", "CLICKHOUSE_PASSWORD", "CLICKHOUSE_USERNAME", "CLICKHOUSE_PORT", "CLICKHOUSE_SECURE")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", default="heatpump-demo")
    ap.add_argument("--provider", default="aws")
    ap.add_argument("--region", default="eu-central-1")
    ap.add_argument("--replicas", type=int, default=2)
    ap.add_argument("--memory-gb", type=int, default=16, help="per replica (16 GiB = 4 vCPU)")
    a = ap.parse_args()

    env = {**_read_dotenv(ENV), **os.environ}
    missing = [k for k in ("CLICKHOUSE_CLOUD_ORG_ID", "CLICKHOUSE_CLOUD_KEY_ID", "CLICKHOUSE_CLOUD_KEY_SECRET") if not env.get(k)]
    if missing:
        sys.exit(f"missing in .env: {', '.join(missing)}")
    auth = base64.b64encode(f"{env['CLICKHOUSE_CLOUD_KEY_ID']}:{env['CLICKHOUSE_CLOUD_KEY_SECRET']}".encode()).decode()
    body = {
        "name": a.name, "provider": a.provider, "region": a.region,
        "numReplicas": a.replicas, "minReplicaMemoryGb": a.memory_gb, "maxReplicaMemoryGb": a.memory_gb,
        "idleScaling": True, "idleTimeoutMinutes": 15, "releaseChannel": "fast",
        "ipAccessList": [{"source": "0.0.0.0/0", "description": "Anywhere"}],
    }
    req = urllib.request.Request(
        f"https://api.clickhouse.cloud/v1/organizations/{env['CLICKHOUSE_CLOUD_ORG_ID']}/services",
        data=json.dumps(body).encode(), method="POST",
        headers={"Authorization": f"Basic {auth}", "Content-Type": "application/json"},
    )
    try:
        res = json.load(urllib.request.urlopen(req))["result"]
    except urllib.error.HTTPError as e:
        sys.exit(f"API error {e.code}: {e.read().decode()[:500]}")
    svc, password = res["service"], res["password"]
    host = next(e["host"] for e in svc["endpoints"] if e["protocol"] == "https")

    lines = ENV.read_text().splitlines() if ENV.exists() else []
    out = [f"# previous: {ln}" if ln.partition("=")[0].strip() in CONN_KEYS else ln for ln in lines]
    out += ["", f"# {a.name} (service id {svc['id']}), created via the Cloud API",
            f"HEATPUMP_SERVICE_ID={svc['id']}", f"CLICKHOUSE_HOST={host}", "CLICKHOUSE_PORT=8443",
            "CLICKHOUSE_USERNAME=default", f"CLICKHOUSE_PASSWORD={password}", "CLICKHOUSE_SECURE=true"]
    ENV.write_text("\n".join(out) + "\n")
    ENV.chmod(0o600)
    print(json.dumps({"id": svc["id"], "state": svc["state"], "host": host}))


if __name__ == "__main__":
    main()
