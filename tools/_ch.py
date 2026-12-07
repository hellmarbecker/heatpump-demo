"""Shared helpers for the analysis scripts in tools/: a ClickHouse client from the repo .env.

Run the scripts with the generator's environment, from the repo root:

    uv run --project generator python tools/<script>.py [--help]
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "generator"))

import clickhouse_connect  # noqa: E402
from hpgen.config import settings  # noqa: E402


def client(timeout: int = 600):
    s = settings()
    return clickhouse_connect.get_client(
        **{k: v for k, v in s.items() if k in ("host", "port", "username", "password", "secure")},
        send_receive_timeout=timeout,
    )


def show(c, sql: str, title: str | None = None, **kw) -> None:
    """Print a query result as a pipe-separated table."""
    r = c.query(sql, **kw)
    if title:
        print(f"\n## {title}")
    print(" | ".join(r.column_names))
    for row in r.result_rows:
        print(" | ".join(str(x) for x in row))
    print()
