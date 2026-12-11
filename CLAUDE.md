# CLAUDE.md

Context for Claude sessions working on this repo. [README.md](README.md) is the user-facing
documentation and holds all measured results; this file covers how to work here, the state of
the environment, and what was learned along the way. Last updated 2026-12-11.

## What this is

Heat pump fleet telemetry demo on ClickHouse: a Python simulator (`generator/`, CLI `hpgen`) for
up to 100k pumps × 1,800 variables reporting once a minute, a wide table and a narrow (EAV)
table, a React/Vite/TS dashboard (`dashboard/`), and the same dashboard rebuilt in ClickStack
(`clickstack/`). Main question explored: wide vs. narrow schema for "filter by state, aggregate
measurements". README sections: *Schema design*, *Narrow alternative* (incl. background merges,
the (pump_id, ts) experiment, the `by_pump` projection), *Load test: 100k pumps*, *Dashboard*,
*The same dashboard in ClickStack*.

```
generator/   hpgen: catalog.py (1,800 variables), sim.py, fleet.py, schema.py (DDL), cli.py, config.py (.env), aws_lambda.py
dashboard/   React app; src/source.ts builds the wide/narrow FROM clause; Vite proxy adds credentials, forces readonly=2
clickstack/  build.py -> dashboards/*.json (ClickStack import files)
tools/       analysis scripts: benchmarks, merges, sizing, load test, Cloud service create/copy
schema/      ddl.sql, generated: `cd generator && uv run hpgen ddl > ../schema/ddl.sql`
clickhouse/  docker-compose config for a local server
deploy/      lambda/: Dockerfile, CloudFormation template, deploy.sh for the generator Lambda
```

## Commands

```bash
cd generator && uv sync                                   # once
uv run hpgen init --pumps 1000                            # tables + catalog + fleet (--drop to recreate)
uv run hpgen backfill --days 2                            # history
uv run hpgen stream --schema map                          # live into telemetry_map_b (the demo's setting); resumes if data < 6 h old
uv run hpgen backfill --schema map --resume && uv run hpgen stream --schema map   # after a longer stop: fill the gap, then stream
uv run hpgen derive-narrow                                # fill telemetry_narrow from telemetry server-side
cd dashboard && npm install && npm run dev                # http://localhost:5173
python3 clickstack/build.py                               # regenerate ClickStack JSON
uv run --project generator python tools/<script>.py -h    # from repo root; see tools/*.py docstrings
```

In the Claude desktop app, `.claude/launch.json` defines the `dashboard` preview server.

## Working agreements (from the user)

- **Secrets:** `.env` (repo root, gitignored) holds the ClickHouse password and a Cloud API key.
  Never commit it, never print its values (redact when inspecting: `sed 's/=.*/=<redacted>/' .env`),
  never put them in a URL or tool output. Leave `~/.env` alone entirely.
- **Git:** commit or push only when asked; the user usually says "Commit the working tree changes
  with a sensible message", then "push it" separately. Work directly on `master`.
  End commit messages with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- **README:** results go in the README with the measured numbers and how they were measured,
  plus caveats. When a later measurement contradicts an earlier statement, correct the old text
  rather than only adding the new one. Re-derive ratios from the data before writing them.
- **Scripts:** one-off analysis that proves useful goes into `tools/` with a docstring and
  repo-relative paths (`tools/_ch.py` gives a client from `.env`).
- Ask before destructive actions on the service (DROP, TRUNCATE, deleting dashboards).

## Environment (as of 2026-12-07)

- **ClickHouse Cloud service `heatpump-demo`**: AWS eu-central-1, 2 replicas × 4 vCPU / 16 GiB,
  version 26.8, idle scaling after 15 min, org "HB's Organization". The service id and host are
  in `.env` (`HEATPUMP_SERVICE_ID`, `CLICKHOUSE_HOST`) and in the Cloud console; they are kept
  out of git on purpose (the IP access list is open). Created with
  `tools/create_service.py`; data was copied from the older "Hellmar main" service with
  `tools/copy_database.py`.
- **Access from a new machine/account:** the credentials are only in the local `.env`. Copy
  that file over a secure channel, or reset the `default` password in the Cloud console, or
  create a fresh service with `tools/create_service.py` (needs `CLICKHOUSE_CLOUD_ORG_ID` and an
  API key, see `.env.example`) and rebuild data with `hpgen init` + `backfill`.
- **Data:** database `heatpump`, 1,000 pumps, sparse fill 10%, from 2026-12-04 16:56 UTC
  (~4.7 GiB, wide + narrow incl. projection).
- **Live table is `telemetry_map_b`** (since 2026-12-08 09:55 UTC). Since 2026-12-11 09:09 UTC it
  is written by the Lambda `heatpump-hpgen` (AWS account, CLI profile and SSO session in `.env`:
  `AWS_ACCOUNT_ID`, `AWS_PROFILE_NAME`, `AWS_SSO_SESSION`; kept out of git like the service id; eu-central-1; CloudFormation stack `heatpump-hpgen`, state in the stack's
  S3 bucket at `hpgen/state.pkl.gz`, secret `heatpump-demo/clickhouse`; see `deploy/lambda/` and
  README *Running the generator in AWS Lambda*). Since 10:43 UTC each run stays ~57 s and
  inserts the running minute in 15-second slices (state incl. the minute's pending reports in S3). Do not also run `hpgen stream` on the Mac: two
  writers duplicate rows. Pause with `deploy/lambda/deploy.sh --pause`; after code changes in
  `generator/hpgen/`, redeploy with `deploy/lambda/deploy.sh` (rebuilds the image; the saved
  state survives as long as the Simulator's pickled fields stay compatible, else delete the S3
  key and accept one seam). The Mac notes below still hold for local runs: `hpgen stream --schema map`
  writes only that table; when it stops, restarting
  within 6 h resumes without a gap, later starts at "now". After a longer stop, fill the gap first
  with `hpgen backfill --schema map --resume` (newest row → now, ~4 s per 10 min of data at 1,000
  pumps), then start the stream; done 2026-12-10 for 2026-12-09 20:45 → 2026-12-10 11:30 UTC
  (6 min). Each new simulator run restarts the borehole drawdown at 0, so brine temperatures jump
  ~2 °C at every backfill/stream seam (2026-12-08 20:50, 2026-12-09 20:45, 2026-12-10 ~11:30,
  2026-12-10 20:52, 2026-12-11 ~08:12 and 08:34 UTC; the Lambda cutover at 09:09 has none)
  and settle within ~1 h; outdoor temperature also steps slightly. The user chose to leave this. `telemetry` and `telemetry_narrow` end
  at 09:55 UTC and are kept for comparison. Both dashboards read map_b by default. Since 2026-12-08
  ~15:00 UTC, map_b holds its own history: it was truncated and regenerated with the ground-source
  model (again ~21:50 UTC, for the brine keys) (`hpgen backfill --schema map --start 2026-12-04T16:56:00`), so its values no longer match wide
  or narrow, and `bench_schemas.py` reports `results match: False` for it. Wide and narrow still
  simulate every pump as an air pump.
- **Map benchmark table:** `heatpump.telemetry_map` (basic serialization, ~1.4 GiB), a snapshot
  up to 2026-12-07 19:06; results in README section 3; it can be dropped (ask first).
- **Leftover:** database `heatpump_load` (~8.3 GiB) from the 100k-pump load test. Results are in
  the README; it can be dropped (ask first): `DROP DATABASE heatpump_load`.
- **ClickStack** is enabled on the service (Cloud console sidebar → *ClickStack*, opens
  hyperdx.clickhouse.cloud). The dashboards use the source *Heat pump telemetry (map)* (Logs
  type, `heatpump.telemetry_map_b`, timestamp `ts`); the older *Heat pump telemetry (wide)* on
  `heatpump.telemetry` still exists. Four imported "Heat pumps · …" dashboards (map versions with the source
  filters, re-imported 2026-12-08 evening; the older copies were deleted). A fifth dashboard, "Legacy View"
  (`5-legacy.json`, imported 2026-12-09), shows the fleet overview up to midnight UTC in fixed
  1-hour buckets; its saved default range is the last 2 days.
  Defaults saved in the UI, not in the JSON: every dashboard opens on the last 24 h; the explorer
  also with `compressor_on = on`, `defrost_active = off`.

## Schema facts that bite

- `heatpump.telemetry`: ORDER BY (pump_id, ts), daily partitions, TTL 180 d. Core variables are
  non-Nullable, the other ~1,760 columns are `Nullable` (NULL = not reported). Vertical merges
  are forced via table settings because a horizontal merge of 1,800 columns buffers all of them.
- `heatpump.telemetry_narrow`: (var, pump_id, ts, value Float64), ORDER BY (var, pump_id, ts),
  plus `PROJECTION by_pump (SELECT * ORDER BY pump_id, ts)` for one-pump queries. It needs
  `lightweight_mutation_projection_mode = 'rebuild'` because `derive-narrow` redoes a partial hour
  with a lightweight DELETE.
- `ts` carries seconds (reports are jittered); use `toStartOfMinute(ts)` when counting minutes.
- Map tables: values must be `Nullable` and sparse reads written as `m['key']` (NULL when
  missing); `mapContains` reads all keys, and on `with_buckets` it is slower than on `basic`.
- `pumps` is a ReplacingMergeTree; use `FINAL` where duplicates would matter. After re-inserting
  pump rows, `OPTIMIZE TABLE heatpump.pumps FINAL` (on Cloud it may take a second try) to drop the old ones.
- `pumps.source` (air / ground) was added 2026-12-08 with `ALTER TABLE … ADD COLUMN` and the rows were
  re-inserted. The fleet draws are
  stable: new models go at the end of `MODELS` with weight 0, and ground pumps are picked from their own
  rng stream, so air pumps keep their model and their sparse registers (`report_probabilities`
  draws the original 6 model columns first).
- Source variables (`Variable.source = "ground"`: `t_brine_in`, `t_brine_out`) are reported every
  minute by ground pumps only, so they are map keys only on ground rows. They took the last two
  generic slots (`GENERIC_DRAWS` keeps the generic draws at 1,762). `heatpump.variables` was updated
  by deleting the two old rows and inserting the new ones. The frozen wide/narrow tables still have
  the old two and no brine columns, so `schema/ddl.sql` no longer matches the live `telemetry` there.
- Narrow queries that combine variables of one pump-minute need the pivot in
  `dashboard/src/source.ts` (anyIf per variable, GROUP BY pump_id, ts). That GROUP BY is the
  narrow schema's inherent cost.

## Measuring

- Always `clusterAllReplicas('default', system.<log>)`: queries and merges land on either replica.
- `system.query_log` is flushed with a delay of up to ~15 s; for per-query stats use the query
  summary with `wait_end_of_query=1` (clickhouse-connect `r.summary`: elapsed_ns, read_rows,
  read_bytes, memory_usage), and query_log only for things like `projections`.
- CPU: `ProfileEvents['OSCPUVirtualTimeMicroseconds']` (part_log, query_log) or
  `ProfileEvent_OSCPUVirtualTimeMicroseconds` per second in metric_log = cores busy.
- Compact parts (below `min_bytes_for_wide_part`, 1 GiB) don't report per-column sizes.
- Comparing results: NaN != NaN, compare with a tolerance (see `tools/bench_schemas.py`).
- An alias equal to a column name inside an aggregate (`argMax(error_code, ts) AS error_code`,
  then `error_code` used again) causes ILLEGAL_AGGREGATION; use distinct aliases.

## ClickStack notes

- Workflow: edit `clickstack/build.py` → `python3 clickstack/build.py` →
  `uv run --project generator python tools/check_clickstack_tiles.py` (runs every tile with the
  macros expanded) → ClickStack *Dashboards › Import* (or *Import New Dashboard* from a dashboard's
  ⋮ menu). Import maps the `connection` and `source` by name. Re-importing creates a new
  dashboard; delete the old one and re-apply the UI defaults above.
- File format (version 0.1.0): `tiles[]` with `x, y, w, h` on a 24-column grid and `config`
  (`configType: "sql"`, `displayType`: number | line | stacked_bar | bar | table, `sqlTemplate`,
  `connection`, `source`, `name`, `description`); `filters[]` with `type` STATIC_LIST
  (`options`), QUERY_EXPRESSION (`expression`, `source`; values = distinct expr over the source in
  the time range) or SQL_QUERY (`connection`, `sqlTemplate`; any query, first column), `variableName`, `maxSelections: 1`
  for single select, `isVariableEnabled`, `isBroadcastEnabled`. Table row clicks: `config.onClick`
  = `{type: "dashboard", target: {mode: "template", template: "<dashboard name>"}, filters:
  [{kind: "variableTemplate", variableName, template: "{{Column}}"}]}` (`OPEN_PUMP` in build.py).
- Macros: `$__timeFilter(col)`, `$__timeInterval(col)` (time series only), `$__sourceTable`,
  `$__filters`, `$__filter(expr, $var)` → `expr IN (...)` or `1=1`. A bare `$var` renders as a
  quoted string, or `NULL` when nothing is selected; the dashboards use `coalesce($var, 'default')`.
  Keep `$__filter` arguments free of commas (use a column alias). A filter marked *Required*
  blocks its tiles until something is selected, so the dashboards avoid it.
- QUERY_EXPRESSION dropdowns are filled with `groupUniqArray` and sorted as strings, so numeric
  ids are zero-padded (`leftPad(toString(pump_id), 4, '0')`); the explorer's `pump_s` must match.
- Small edits (a filter, one tile's SQL) can be made in place in the UI instead of re-importing.
  In *Filters and Variables* the delete icon sits next to edit and deletes without confirmation:
  click by screenshot coordinates, not by a `find` ref.
- Browser automation: the 1Password extension's inline menu on ClickStack text fields makes the
  Claude in Chrome tools fail with "Cannot access a chrome-extension:// URL of different
  extension"; navigating the tab again recovers. Set plain inputs with `form_input`; typing into
  the SQL (CodeMirror) editors works. *Export Dashboard* is a data: URL download; it can be read
  in-page by overriding `HTMLAnchorElement.prototype.click` instead of downloading a file.

## Ideas not done yet

- Map table under live load: merges over days of streaming, and the 100k-pump scale.
