"""Run every tile of clickstack/dashboards/*.json against ClickHouse before importing.

    uv run --project generator python tools/check_clickstack_tiles.py

ClickStack macros are expanded the way ClickStack does (last hour, 60 s buckets). Each tile runs
twice: with no dashboard variable selected ($var renders as NULL, $__filter as 1=1) and with the
sample values in VALS. SQL_QUERY filters (dropdowns filled by a query) are run too. Exit code 1
if anything fails.
"""

from __future__ import annotations

import json
import re
import sys
import time

from _ch import REPO, client

VALS = {"metric": "'Heating COP'", "dim": "'model'", "measure": "'t_flow'", "agg": "'95th percentile'",
        "group_by": "'compressor_on'", "op_mode": "'heating', 'dhw'", "compressor_on": "'on'", "pump": "'0007'"}


def expand(sql: str, with_vals: bool) -> str:
    sql = re.sub(r"\$__timeFilter\(([^)]*)\)", r"\1 >= now() - INTERVAL 1 HOUR AND \1 <= now()", sql)
    sql = re.sub(r"\$__timeInterval\(([^)]*)\)", r"toStartOfInterval(toDateTime(\1), INTERVAL 60 second)", sql)

    def filt(m):
        e, v = m.group(1).strip(), m.group(2)
        return f"{e} IN ({VALS[v]})" if with_vals and v in VALS else "1=1"

    sql = re.sub(r"\$__filter\(([^,]*),\s*\$(\w+)\)", filt, sql)
    return re.sub(r"\$(?!__)(\w+)", lambda m: VALS.get(m.group(1), "NULL") if with_vals else "NULL", sql)


def main() -> None:
    c = client()
    bad = 0
    for f in sorted((REPO / "clickstack" / "dashboards").glob("*.json")):
        d = json.loads(f.read_text())
        for flt in d["filters"]:
            if flt["type"] == "SQL_QUERY":  # dropdown values query
                t0 = time.time()
                try:
                    n = len(c.query(flt["sqlTemplate"]).result_rows)
                    print(f"OK  {f.stem:12} list {flt['name'][:45]:45} {n:5} rows {time.time() - t0:5.2f}s")
                except Exception as e:  # noqa: BLE001
                    bad += 1
                    print(f"ERR {f.stem:12} list {flt['name']}: {str(e)[:300]}")
        for t in d["tiles"]:
            for wv in (False, True):
                t0 = time.time()
                try:
                    r = c.query(expand(t["config"]["sqlTemplate"], wv))
                    print(f"OK  {f.stem:12} {'vars' if wv else 'none'} {t['config']['name'][:45]:45} "
                          f"{len(r.result_rows):5} rows {time.time() - t0:5.2f}s")
                except Exception as e:  # noqa: BLE001
                    bad += 1
                    print(f"ERR {f.stem:12} {'vars' if wv else 'none'} {t['config']['name']}: {str(e)[:300]}")
    print("errors:", bad)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
