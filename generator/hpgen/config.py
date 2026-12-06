"""Connection settings: real environment variables win over the repo's .env file.

Recognised keys (CLICKHOUSE_* as in .env, CH_* as short overrides):
  CLICKHOUSE_HOST / CH_HOST            default localhost
  CLICKHOUSE_PORT / CH_PORT            default 8123 (8443 for Cloud)
  CLICKHOUSE_USERNAME / CH_USER        default "default"
  CLICKHOUSE_PASSWORD / CH_PASSWORD    default "heatpump" (local docker-compose)
  CLICKHOUSE_SECURE / CH_SECURE        true/1 for HTTPS
CLICKHOUSE_DATABASE is ignored on purpose: the demo always uses the `heatpump` database.
"""

from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _read_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
            val = val[1:-1]
        values[key.strip()] = val
    return values


def settings() -> dict:
    env = {**_read_dotenv(REPO_ROOT / ".env"), **os.environ}
    get = lambda short, long, default: env.get(short) or env.get(long) or default  # noqa: E731
    secure = get("CH_SECURE", "CLICKHOUSE_SECURE", "false").lower() in ("1", "true", "yes")
    return {
        "host": get("CH_HOST", "CLICKHOUSE_HOST", "localhost"),
        "port": int(get("CH_PORT", "CLICKHOUSE_PORT", "8443" if secure else "8123")),
        "username": get("CH_USER", "CLICKHOUSE_USERNAME", "default"),
        "password": get("CH_PASSWORD", "CLICKHOUSE_PASSWORD", "heatpump"),
        "secure": secure,
    }
