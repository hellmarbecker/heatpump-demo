# Heat pump fleet telemetry on ClickHouse

A simulator and dashboard for a heat pump manufacturer: up to **100,000 heat pumps**, each
reporting once a minute from a catalog of **1,800 data points** (300 states, 1,500 measurements
and counters), stored in ClickHouse and explored through a React + Vite + TypeScript dashboard.
Reports are **sparse**: at most 10% of the 1,800 variables are present in any one report
(configurable with `--fill`), the rest are missing.

```
generator/  Python simulator (numpy + pyarrow + clickhouse-connect) → INSERT … FORMAT Arrow
clickhouse/ docker-compose config: database + read-only `dashboard` user
schema/     generated DDL (ddl.sql) for reference
dashboard/  React + Vite + TS app, talks to ClickHouse HTTP through the Vite proxy
clickstack/ the same dashboard as ClickStack import files (see below)
tools/      benchmark, merge, sizing and load-test scripts behind the numbers below
```

Working on this with Claude Code? [CLAUDE.md](CLAUDE.md) has the project state and conventions.

## Quick start

```bash
docker compose up -d
```

```bash
cd generator && uv sync && uv run hpgen init --pumps 1000
```

```bash
uv run hpgen backfill --days 2
```

```bash
cd dashboard && npm install && npm run dev
```

`--fill 0.05` (on `backfill` and `stream`) sets the maximum share of the 1,800 variables in one
report; the default is `0.1`. Then open http://localhost:5173. To keep data flowing while you demo:

```bash
uv run hpgen stream                    # continuous: one INSERT per minute, wall-clock aligned
uv run hpgen stream --flush-every 15   # batch: devices buffer and upload every 15 minutes
uv run hpgen stream --speedup 60       # one simulated hour per real minute
```

`stream` resumes right after existing data (and continues the cumulative counters from
ClickHouse) if that data is less than 6 hours old; otherwise it starts at "now".

`--schema` picks the target table(s): `auto` (wide, plus narrow once it has data), `wide`,
`narrow`, `both`, or `map` for the hybrid map table `telemetry_map_b` only (create it first
with `tools/map_table.py --buckets`, see [Map attributes](#3-map-attributes-otellog-style-hybrid-measured)).
The demo service streams with `--schema map` since 2026-12-08 09:55 UTC (from AWS Lambda since 2026-12-11, see below); the wide and narrow
tables end there and are kept for comparison. Since the ground-source rebuild (2026-12-08),
`telemetry_map_b` holds its own simulated history rather than a copy of the wide data, so the
values in the tables no longer agree.

**Full scale:** `hpgen init --pumps 100000 --drop`. One tick (100k rows × 1,802 columns)
generates in ~1.7–2.1 s, so live mode keeps up with real time (see [Load test](#load-test-100k-pumps)).
The simulator holds ~0.6 GB of state per 100k pumps. For long backfills at full scale, run
several `backfill` processes on disjoint `--start/--end` windows.

**ClickHouse Cloud (or any remote server):** put the connection in a repo-root `.env`
(gitignored). Both the generator and the dashboard read it:

```
CLICKHOUSE_HOST=<service>.<region>.aws.clickhouse.cloud
CLICKHOUSE_PORT=8443
CLICKHOUSE_USERNAME=default
CLICKHOUSE_PASSWORD=...
CLICKHOUSE_SECURE=true
```

The demo always uses its own `heatpump` database (`CLICKHOUSE_DATABASE` is ignored).
Inserts are sent as Arrow streams sorted by `(pump_id, ts)` with zstd-compressed buffers,
which is ~300 bytes per pump-minute on the wire at 10% fill (~460 bytes as narrow rows).
1,000 pumps need ~0.3 MB per minute live, a 2-day backfill is ~0.9 GB (6.5 min to a dedicated
Cloud service). Streaming 100k pumps live needs ~0.7 MB/s upstream for wide only, ~1.9 MB/s
for wide + narrow (measured: 43 + 69 MB per minute).
Real environment variables override `.env`, and `CH_HOST` / `CH_PORT` / `CH_USER` /
`CH_PASSWORD` / `CH_SECURE` are short aliases. Without a `.env`, everything targets the local
docker-compose server. The Vite proxy injects the credentials on the server side and forces
`readonly=2` on every query, so the browser can never write, even when the configured user
can. For a shared deployment, create a dedicated read-only user and set `CH_USER` /
`CH_PASSWORD` for the dashboard.

**Running the generator in AWS Lambda:** [`deploy/lambda/`](deploy/lambda/) runs the map stream
as a Lambda that EventBridge Scheduler invokes once a minute. Each run stays alive for ~57 s and
inserts every 15 seconds. This is how the demo service has been fed since 2026-12-11 09:09 UTC
(15-second inserts since 10:43 UTC), in AWS eu-central-1, next to the ClickHouse service.

```bash
deploy/lambda/deploy.sh                       # secret, ECR image, CloudFormation stack "heatpump-hpgen"
deploy/lambda/deploy.sh --pause               # schedule off; --resume switches it on and catches up
aws logs tail /aws/lambda/heatpump-hpgen --follow
```

A Lambda run lasts at most 15 minutes, but the simulator keeps its state (weather noise, heating
cycles, borehole drawdown, counters) in memory, and a fresh simulator shows as a step in the
data. So each run ([`hpgen/aws_lambda.py`](generator/hpgen/aws_lambda.py)) loads the pickled
simulator from S3 (~5.7 MB gzipped for 1,000 pumps), catches up every complete minute since the
newest row in `telemetry_map_b`, and then sends the running minute in 15-second slices. Each
pump still reports once a minute, at a jittered second; the run generates the minute's 1,000
reports at its start and, right after each :00/:15/:30/:45, inserts those whose `ts` falls in the
slice just ended (~250 rows, ~0.2 s), so the newest data is at most ~15 s old. The state,
including the minute's reports and how far they were sent, is saved after every insert. A saved
state that does not continue exactly the newest row (or a missing one) gives a new simulator
with the counters continued from ClickHouse, as `hpgen stream` does. After a pause a run catches
up at most 60 minutes (`MAX_CATCHUP_MIN`), so a long gap is filled over several runs; gaps longer
than 7 days are not filled.

Scheduler invokes at most once a minute, so the loop has to run inside the invocation.
`RUN_SECONDS` (57) ends each run just after its fourth slice boundary and a few seconds before
the next run starts; the schedule fires at a fixed second within the minute (it changed from
:25 to :04 on a redeploy), and the run covers the four boundaries after its start either way.
There is never a second writer: reserved concurrency 1, no retries on the schedule, and an
event that finds the function still busy is dropped after 60 s instead of queued (the next run
catches up). The ClickHouse coordinates are in Secrets Manager (`heatpump-demo/clickhouse`),
readable only by the function's role. The image is a 1.1 GB arm64 container (numpy and pyarrow
exceed the zip limit). `python -m hpgen.aws_lambda --local-state FILE [--run-for 50]` runs one
step locally; `deploy.sh --disabled --seed-state FILE` then deploys with the schedule off and
uploads that state, so the Lambda continues a local run without a seam.

Measured (1,000 pumps): with one insert a minute (1,024 MB), a warm run took ~1.3 s and ~280 MB.
With 15-second slices (512 MB) a run lasts ~57 s and uses ~280–315 MB, and each slice lands within ~0.2 s of its boundary; a cold start at 512 MB
hits Lambda's 10 s init limit while loading numpy and pyarrow and is repeated inside the first
run, which only delays that run's first insert. That is about 1.2M GB-s a month (~$11 above the
free tier of 400,000 GB-s), ~220,000 S3 PUTs for the state (~$1.20), and ~$0.40 for the secret.

## The simulation

Every pump gets a model (6–16 kW), a heat source, firmware, country and climate. Each minute:
outdoor temperature (season + day/night + weather) → heating demand → an operating-mode state
machine (standby / heating / DHW / cooling, defrost, backup heater, SG-Ready blocking, night
silent mode, faults) → compressor frequency, flow/return temperatures, refrigerant pressures,
power, heat and COP, and monotonic counters (Wh, starts, run minutes). The other ~1,760
variables are per-subsystem status registers and sensor channels that are coupled to compressor
load and outdoor temperature.

**Air and ground source.** About 80% of the pumps are air-to-water (models AW-6 … AW-16 Pro and
the HX hybrids); about 20% are ground-source brine-to-water pumps (BW-6, BW-10, BW-14) on a
borehole. The share depends on the country, from 55% in Sweden to 5% in Italy, and the hybrids are
always air. `pumps.source` is `air` or `ground`. A ground-source pump's evaporator sees the brine,
not the outdoor air. The brine runs at the ground temperature (annual mean + 1 K, with a damped
seasonal swing about six weeks behind the air), minus up to ~4 K of borehole drawdown while the
compressor runs. These pumps have no outdoor fan (`fan_speed` = 0), never defrost, don't switch
on the backup heater in a cold spell, and cool into the ground. `t_outdoor` is still reported
because it drives the heating curve. Ground pumps also report `t_brine_in` (from the borehole) and
`t_brine_out` (back to it, ~3 K colder at full load) every minute. Air pumps never report them, so
these two are sparse in a different way from the generic registers. They follow the heat source,
not chance: in the map table they are `measurements` keys that only ground-source rows carry, and
they read as NULL for air pumps. To keep the catalog at 1,800 variables, they took the last two
generic slots (`m_sensor_1472`, `m_safety_1473`). Every other generic variable keeps its name,
parameters and report rate. On a December day in the simulation, compressors running:
evaporator −7.6 °C (air) vs. 1.8 °C (ground), COP 2.7 vs. 3.2, defrost 5% vs. 0% of run time.
`telemetry_map_b` was regenerated with this model on 2026-12-08 (`hpgen backfill --schema map
--start 2026-12-04T16:56:00`), so its whole history has the ground-source pumps and the brine
keys. `telemetry` and `telemetry_narrow` are older: they still simulate every pump as an air
pump, and the 199 pumps that are BW models today were AW models there. They also still have
`m_sensor_1472` / `m_safety_1473` and no brine columns, unlike `schema/ddl.sql`, which is
generated from the current catalog.

**Sparsity.** The 38 core variables are in every report. A generic variable is only present if
the pump's model has that register (a fixed subset per model) and it was sent that minute (each
register has its own rate, like report-on-change or every n minutes). Both are drawn from a fixed
seed, so the same model always reports the same registers. Rows average 90% of `--fill` and never
exceed it: at the default 10% that is ~162 of 1,800 values per pump-minute (7.6–10.0%). Missing
values are `NULL` in the wide table and absent rows in the narrow one.

Planted stories to find in the dashboard:

| Story | Where to see it |
|---|---|
| Firmware 5.0.2 triggers ~2.5× more defrost cycles | Fleet overview → *Defrost share* by firmware |
| ~1% of pumps have a slow refrigerant leak (low `p_low`, low COP) | Explorer → lowest pumps by `cop`; Fleet → *Low-side pressure* |
| Faults force the compressor off and the backup heater on (COP ≈ 1) | Fleet → *Active alarms* → click a pump |
| SG-Ready participants are blocked by the utility 17:00–19:00 | Explorer → filter `sg_ready_state = 1` |
| Ground-source pumps: higher winter COP, no defrost, no fan | Fleet → compare by *source*; Explorer → group by `source` |

## Schema design: wide vs. narrow vs. map

The workload decides it. The access pattern is *"filter by a state column, aggregate one or a
few measurements, over one pump or a set of pumps, over a time range"*. The catalog changes
rarely (firmware releases). A report holds the core variables plus a sparse, model-dependent
subset of the rest: at most 10% of the 1,800.

**Volume:** 100,000 pumps × 1/min = 1,667 rows/s = **144 M rows/day** in a wide table;
× at most 180 values = **≤ 300 k values/s = ≤ 26 B values/day** (259 B if every slot were filled).

### 1. Wide table — one column per variable (chosen)

```sql
SELECT toStartOfHour(ts) AS t, avg(cop)
FROM telemetry
WHERE compressor_on = 1 AND defrost_active = 0 AND pump_id IN (…) AND ts >= …
GROUP BY t
```

**Pros**
- The core use case is a plain `WHERE state = x` + `avg(measurement)` on the same row.
  No join, no pivot.
- Columnar storage means the query reads only the columns it names: 3 of 1,802 columns.
  The dashboard shows the bytes read under every chart.
- Each column gets the right type and codec: `UInt8` states compress 15–30×,
  counters use `DoubleDelta`, and measurements use `Float32` with `Delta + ZSTD`.
- 144 M rows/day is trivial for ClickHouse. `ORDER BY (pump_id, ts)` makes single-pump and
  pump-set queries hit a handful of granules.
- Typed and self-documenting: `COMMENT` on every column, plus the `variables` catalog table.

**Cons and how they are handled**
- **Schema evolution:** a new firmware variable requires `ALTER TABLE ADD COLUMN`.
  This is cheap in ClickHouse (metadata-only, old parts return the default), but it is a
  deployment step. Generate the DDL from the catalog, as `hpgen` does.
- **Inserts are wide:** every insert writes ~3,600 files per part. Insert in big batches
  (≥ 10k rows, one per minute or per batch flush), not row by row. Use async inserts if
  devices push directly.
- **Sparse variables:** the 1,762 non-core columns are `Nullable`, because "not reported" must
  differ from a real 0 (binary states are 0 half the time) and `avg()` must skip it. Measured at
  8% fill on 26.8 (500k rows × 200 columns):

  | Layout | Compressed | Read for one column | Correct `avg`? |
  |---|---|---|---|
  | `Nullable(Float32)`, Delta + ZSTD (used) | 33.9 MB | 2.5 MB | yes |
  | `Nullable(Float32)`, ZSTD | 31.3 MB | 2.5 MB | yes |
  | `Float32`, 0 = missing | 23.3 MB | 2.0 MB | no |
  | `Float32`, 0 = missing, sparse serialization | **11.4 MB** | **0.3 MB** | no |
  | `JSON` (only present paths) | 22–27 MB | 4.8 MB | yes |

  ClickHouse's sparse serialization (only non-default values stored) halves storage and reads
  9× less, but only for non-`Nullable` columns and only when the column's share of defaults is
  above `ratio_of_defaults_for_sparse_serialization` (0.9375 by default, so lower it for 8–10%
  fill). It is worth it for registers where 0 really means "nothing" (counters of rare events,
  error registers). A `Nullable` stores a 0 under every NULL, which breaks the Delta sequence:
  plain `ZSTD` is ~8% smaller for these columns.
- **`SELECT *` is expensive** (1,800 columns), so list your columns.
- **Avoid classic mutations.** `ALTER TABLE … DELETE/UPDATE` rewrites parts with all 1,800
  columns at once. In testing it hit a 12 GB memory limit on a 3 M-row table. Use
  lightweight `DELETE FROM` (instant), `DROP PARTITION`, or TTL instead.
- Practical ceiling: thousands of columns are fine; tens of thousands become painful
  (metadata, merges, memory per insert).

### 2. Narrow / EAV — one row per (pump, ts, variable, value)

```sql
CREATE TABLE telemetry_narrow (pump_id UInt32, ts DateTime, var LowCardinality(String), value Float64)
ORDER BY (var, pump_id, ts)
```

**Pros**
- Fully schema-less: new variables need no DDL.
- Sparse data costs nothing (absent = no row). At 10% fill it is smaller than the wide table.
- "One variable over all pumps" is a contiguous range scan, and for a sparse variable it reads
  only the rows that exist.

**Cons**
- **~160× the rows** at 10% fill (1,800× if dense): up to 26 B rows/day. `pump_id`, `ts` and
  `var` are repeated for every value. Sorted columns compress well, but row count drives CPU for
  inserts, merges and every aggregation.
- **The core use case needs a pivot.** "measurement where state = x" means correlating two
  rows: `GROUP BY pump_id, ts` with `anyIf(value, var = 'compressor_on')` and
  `avgIf(value, var = 'cop')`, or a self-join. Both read and shuffle far more data than the
  wide table, and get worse with every extra state filter.
- **One value type for everything:** you get `Float64` for states and counters too, or
  several value columns (`value_int`, `value_float`, `value_str`), which loses the per-column
  codecs.

**Use it when** the variable set is open-ended (thousands of optional, model-specific
points), queries mostly touch one variable at a time, or as a secondary table for rarely used
diagnostics.

**Try it:** this repo also implements the narrow schema (`heatpump.telemetry_narrow`, same
data) as an alternative. Switch the dashboard header to *Narrow*, and every panel runs the
same question against the narrow table. The *Schemas* tab compares storage and runs six
reference queries on wide, narrow and map. See [Narrow alternative](#narrow-alternative) below.

### 3. Map attributes ("OTel/log style"): hybrid, measured

Benchmarked as a hybrid: the 38 core variables that every pump reports stay typed columns, and
only the sparse long tail goes into maps, one key per reported value. A missing key means "not
reported", which is what NULL means in the wide table.

```sql
CREATE TABLE heatpump.telemetry_map_b (
  pump_id UInt32, ts DateTime, cop Float32, compressor_on UInt8, …,   -- 38 core columns, as in telemetry
  states       Map(LowCardinality(String), Nullable(UInt8))   CODEC(ZSTD(1)),  -- 288 sparse states
  measurements Map(LowCardinality(String), Nullable(Float32)) CODEC(ZSTD(1)),  -- 1,474 sparse measurements
  INDEX idx_mkeys mapKeys(measurements) TYPE bloom_filter GRANULARITY 1
) ENGINE = MergeTree PARTITION BY toYYYYMMDD(ts) ORDER BY (pump_id, ts)
SETTINGS map_serialization_version = 'with_buckets',
         map_serialization_version_for_zero_level_parts = 'with_buckets'
```

The full DDL of both tables is in [schema/map_ddl.sql](schema/map_ddl.sql).
`tools/map_table.py` builds it from `telemetry` server-side, one day per INSERT (~3 min for
4.45 M rows). It builds two variants: `telemetry_map` (default `basic` map serialization) and,
with `--buckets`, `telemetry_map_b` (`with_buckets`). With `with_buckets` each map is split into
buckets by key hash, so reading one key reads only its bucket. A query reads a sparse variable
as `measurements['m_sensor_0008']`; the benchmark rewrites the wide query that way
(`tools/bench_schemas.py --tables wide narrow map map_b`).

**Two details decide whether this works:**
- **Nullable values.** With a plain `Float32` value type, `m['k']` returns 0 for a missing key,
  so `avg` comes out wrong: 1.69 instead of 31.69 for `m_sensor_0008`, because 95% of the rows
  don't report it. The way around that, `if(mapContains(m, 'k'), m['k'], NULL)`, reads every key
  of every row. On `with_buckets` it is slower than on `basic`: 4.2 s and 1.57 GB for one sparse
  variable over 24 h. With `Nullable` values, `m['k']` returns NULL for a missing key and stays
  a read of one bucket.
- **Wide parts.** The map tables' parts (~90 MB each, 16 per table) fall below
  `min_bytes_for_wide_part` (1 GiB) and would be Compact, unlike any part at production size.
  The tables force `min_bytes_for_wide_part = 0`.

**Measured** on the same service, data and method as the
[narrow benchmark](#narrow-alternative): 1,000 pumps, 10% fill, the six reference queries over
the 24 h up to the map tables' snapshot (2026-12-06 19:06 to 2026-12-07 19:06 UTC). All results matched the wide
table's. At that time `telemetry_map_b` was a copy of `telemetry` made with `tools/map_table.py
--buckets`. Since the ground-source rebuild it holds different simulated values, so rerunning
the benchmark reports `results match: False` for map_b. The timings and bytes read are
unaffected; for a value check, rebuild it from `telemetry` with `tools/map_table.py --buckets
--drop`.

| Query (24 h) | Wide | Narrow | Map, basic | Map, with_buckets |
|---|---|---|---|---|
| core: COP while heating, all pumps | 85 ms, 14 MB | 132–146 ms, 86 MB | 29–34 ms, 24 MB | **30–31 ms**, 24 MB |
| pump: one pump, 3 variables | 76–78 ms, 0.6 MB | 29–30 ms, 6 MB | **24 ms**, 0.3 MB | 24–25 ms, 0.3 MB |
| fleet: 3 core variables by model | 87–93 ms, 14 MB | 124–125 ms, 58 MB | **39–41 ms**, 24 MB | 39–44 ms, 24 MB |
| sparse: sparse measurement, filtered by state | **74–77 ms**, 16 MB | 83 ms, 32 MB | 790–818 ms, 1,889 MB | 99 ms, 26 MB |
| sparse1: one sparse measurement | 65–67 ms, 14 MB | **29 ms**, 2.5 MB | 763–790 ms, 1,887 MB | 91–92 ms, 23 MB |
| one: one core measurement | 62–69 ms, 13 MB | 39–44 ms, 24 MB | **20–21 ms**, 21 MB | 20–21 ms, 21 MB |

What this shows:
- **`basic` maps read the whole map.** One sparse key costs 1.9 GB and ~0.8 s, 10–12× the wide
  table. **`with_buckets` fixes that:** 23–26 MB and ~95 ms, 1.3–1.4× the wide table. Narrow
  still wins a single sparse variable (sparse1).
- **Queries on core columns are 2–3× faster than on the wide table** even though they read more
  rows. The map tables' rows are ~1 KB raw against ~8 KB in the wide table, so adaptive
  granularity gives them full 8,192-row granules and coarser pruning (2.59 M rows read against
  1.57 M). The time goes elsewhere. On a fully merged day (2026-12-05) both tables read exactly
  the same 1.44 M rows and 11.5 MB for `avg(t_outdoor)`, and the wide table still takes 44 ms
  against 17 ms. That is the per-query overhead of a part with 1,802 columns. In the 24 h window
  the live wide table also has unmerged Compact parts, which is where its 130–170 MB peak memory
  comes from (10–30 MB for the map tables).
- **Storage is about the same as wide.** Compared on merged Wide parts:

  | Bytes per pump-minute | Wide | Map, basic | Map, with_buckets |
  |---|---|---|---|
  | 38 core columns | 24.9 | 24.9 | 25.0 |
  | 288 sparse states | 13.4 | 15.8 | 15.7 |
  | 1,474 sparse measurements | 275.7 | 298.2 | 293.9 |
  | **Total** compressed (raw) | **314** (8,080) | 339 (925) | 335 (997) |

  The maps are 7% larger than the wide table's sparse columns. Raw, a map stores only reported
  values (102 measurements and 21 states per row on average), so it is 8× smaller than the
  wide table's value slots plus NULL maps. It compresses less (3× against 26×), because keys and
  values of different variables are interleaved. Keys cost little, being LowCardinality.
- The bloom-filter index on `mapKeys` is not used by any of these queries. It only helps find
  rows that contain a key (needle-in-haystack, as in logs), not aggregate a key over everything.

**Pros:** one row per pump-minute, so a state filter and a measurement stay on the same row
with no pivot. New variables need no DDL (this is what the OpenTelemetry schema does with
`LogAttributes`). A table of 40 columns instead of 1,802 is faster to query and lighter to
merge.

**Cons:** it needs the `with_buckets` map serialization of a recent ClickHouse (measured on 26.8) and `Nullable` map values, or
sparse reads fall back to whole-map reads or wrong averages. The value type is one per map, so
states and measurements need a map each, and integer counters would need another. Sparse
variables carry no type, codec or comment of their own. Not measured yet: merges under live
load and the 100k-pump scale.

**Live:** since 2026-12-08 the demo streams into `telemetry_map_b` (`hpgen stream --schema
map`), and both dashboards read it by default. The generator builds the two maps from each
batch on the client (`to_map` in `generator/hpgen/cli.py`). One minute of 1,000 pumps is a
~1 MB Arrow upload with 42 columns that inserts in ~0.4 s, against ~0.8 s for the same batch
as 1,802 wide columns.

### 4. Worth knowing: the `JSON` type

ClickHouse's native `JSON` column type (GA since 25.3) stores each path as its own subcolumn.
That gives map-like flexibility with wide-table-like reads of a single path, and an absent path
costs nothing. With sparse reports it becomes a real contender: in the test above it was as
small as the zero-default wide table and correct about missing values, at the cost of ~2× the
bytes read per path and more insert-time parsing. With 1,800 possible paths raise
`max_dynamic_paths` (default 1024), or declare the frequently queried ones as typed hints.

### Recommendation

**Wide table for the known catalog** (this repo), with `Nullable` columns for the sparse part.
The core use case combines variables of the same pump-minute, and the wide table does that
without a pivot. Sparsity narrows the gap: at 10% fill the narrow table is 18% smaller and wins
single sparse-variable scans. **The hybrid map table is a close alternative**: core variables
as columns plus `with_buckets` maps with `Nullable` values. It stores 7% more and reads a sparse
variable at 1.3–1.4× the wide table's time, but it answers core queries 2–3× faster and needs
no DDL for new variables. It is the better fit if the long tail grows or becomes open-ended;
its merge behaviour under live load is not measured yet. A `JSON` column or a narrow
side table are the other options for the long tail.

### Measured on the simulated data

2 days × 1,000 pumps = 2.88 M rows at 10% fill: **883 MB compressed / 22 GB raw (25×),
~320 bytes per pump-minute** (the earlier dense run was 1.6 KB). By group: 38 core columns
66 MB (4.8×), 288 generic states 36 MB (43×), 1,474 generic measurements 741 MB (27×). At 100k
pumps that extrapolates to ~45 GB/day; the 1-hour load test measured ~57 GiB/day before merges
had finished. The generic sensor channels carry synthetic random noise,
so real data with sample-and-hold registers would compress better. Codec choice (measured on
the dense data): on quantised floats `Delta + ZSTD` beat `Gorilla` (3.6× vs 2.1×) and plain
ZSTD (3.0×). A typical explorer query over 24 h (3 of 1,802 columns) runs in ~50 ms and reads
~21 MB.

### What else is in the schema

- `pumps`: master data (model, heat source, firmware, country, …), used for pump-set filters via
  `pump_id IN (SELECT pump_id FROM pumps WHERE …)`, which prunes on the primary key.
- `variables`: the catalog (kind = state / measurement / counter, unit, value labels). The
  dashboard builds its pickers and labels from it.
- `telemetry`: `PARTITION BY toYYYYMMDD(ts)`, `ORDER BY (pump_id, ts)`, `TTL 180 days`.

Likely next steps at full scale: a materialized view into an hourly `AggregatingMergeTree`
for the fleet overview tiles, a projection ordered by `ts` if fleet-wide "last N minutes"
queries dominate, and `Decimal`/scaled-integer storage with `T64` for measurements with a fixed
resolution.

## Narrow alternative

`telemetry_narrow` holds the same data as `telemetry`, one row per value a pump reported
(NULLs in the wide table have no row):

```sql
CREATE TABLE heatpump.telemetry_narrow (
    var LowCardinality(String), pump_id UInt32, ts DateTime CODEC(Delta, ZSTD(1)),
    value Float64 CODEC(Delta, ZSTD(1)),
    PROJECTION by_pump (SELECT * ORDER BY pump_id, ts)  -- for one-pump queries, see below
) ENGINE = MergeTree PARTITION BY toYYYYMMDD(ts) ORDER BY (var, pump_id, ts)
SETTINGS lightweight_mutation_projection_mode = 'rebuild'  -- derive-narrow's DELETE + re-do
```

Filling it:

```bash
uv run hpgen derive-narrow           # history: unpivot telemetry -> telemetry_narrow inside ClickHouse
uv run hpgen stream                  # live: writes to both tables once telemetry_narrow has data
uv run hpgen backfill --schema both  # or narrow-only: --schema narrow
```

`derive-narrow` runs `INSERT INTO telemetry_narrow SELECT … FROM telemetry ARRAY JOIN … WHERE
value IS NOT NULL` one hour at a time, so nothing crosses the network. It is resumable (it re-does
the last hour started) and retries on transient memory errors. On a dedicated 2 × 16 GB Cloud
service it takes 8–18 s per hour of data for 1,000 pumps (15 min for 2 days).

**How the dashboard queries it.** In narrow mode every panel gets its rows from a pivot that
rebuilds only the variables the panel needs as columns:

```sql
SELECT … FROM (
  SELECT pump_id, ts,
         anyIf(value, var = 'cop')                        AS cop,
         anyIf(value, var = 'compressor_on')              AS compressor_on,
         anyIf(toNullable(value), var = 'm_sensor_0008')  AS m_sensor_0008
  FROM heatpump.telemetry_narrow
  WHERE var IN ['cop', 'compressor_on', 'm_sensor_0008'] AND ts >= … AND ts < …
  GROUP BY pump_id, ts
) WHERE compressor_on = 1 …
```

The outer query is identical to the wide one (see `dashboard/src/source.ts`). Non-core
variables go through `toNullable`, so a pump-minute without that value yields `NULL` (as in the
wide table) instead of `anyIf`'s default 0. A panel that needs a single variable skips the GROUP
BY: that is the narrow schema's best case.

**Measured** on a dedicated ClickHouse Cloud service (2 × 16 GB replicas, 26.8, no other
workloads, no live inserts), 1,000 pumps, 2 days at 10% fill in both tables (2.88 M wide rows,
466.5 M narrow rows = the wide table's non-NULL values), queries over the last 24 h. Rows, bytes
and memory come from ClickHouse's own statistics and are the same on every run. Times are the
range of three warm runs (the first, cold run was up to 6× slower). Rerun them in the dashboard's
*Schemas* tab.

| | Wide | Narrow |
|---|---|---|
| Storage | 883 MB, 321 bytes per pump-minute (22 GB raw, 25×) | **725 MB, 264 bytes** per pump-minute (11 GB raw, 15×), 162 rows per pump-minute |
| State filter + measurement, all pumps (core) | 2.4 M rows, 21 MB, 17 MB memory, 52–54 ms | 2.6× rows, 4.7× bytes, **10–11× memory**, 150–170 ms |
| One pump, 8 core variables | 7.8 k rows, 0.2 MB, 34 MB memory, 33–61 ms | 89–93× rows, 62–64× bytes, 1.6–1.8× memory, 30–330 ms |
| Fleet KPI by firmware (join) | 2.5 M rows, 21 MB, 12 MB memory, 58–76 ms | 1.7× rows, 3.1× bytes, **10–11× memory**, 126–130 ms |
| Sparse measurement + state filter | 2.4 M rows, 22 MB, 12 MB memory, 38–39 ms | 0.9× rows, 1.6× bytes, **10–12× memory**, 94–165 ms |
| One sparse variable, all pumps (no pivot) | 2.5 M rows, 21 MB, 11 MB memory, 33–44 ms | **0.1× rows, 0.1× bytes**, 5× memory, 18–37 ms |
| One core variable, all pumps (no pivot) | 2.5 M rows, 19 MB, 15 MB memory, 35–38 ms | 0.8× rows, 1.4× bytes, 4× memory, 33–36 ms |

`m_sensor_0008`, the sparse measurement, is in ~5% of reports.

What sparsity changes, compared with the earlier dense run (shared 3 × 7 GB service, 1,800 values
per pump-minute):

- **Storage flips.** Dense, narrow was 30% larger than wide (6.0 vs 4.6 GB). At 10% fill it is
  18% smaller, because the wide table still stores a value slot and a NULL-map byte for every
  missing value.
- **Narrow wins the single sparse variable**: it reads only the ~5% of rows that exist, while
  the wide `Nullable` column is read in full (values + NULL map). Time is about equal at this
  size, both around 20–40 ms.
- **The pivot still costs the core use case.** Any query that combines variables of one
  pump-minute (state filter + measurement, the join KPI) needs `GROUP BY pump_id, ts`: 10–12× the
  memory and 2–4× the time of the wide query. On the dedicated service the memory ratio fell from
  31× to ~10×, but it still grows with pumps × minutes in the window.
- **One pump stays worst for narrow in bytes:** `ORDER BY (var, pump_id, ts)` spreads one pump's
  values over one key range per variable, so it reads ~90× the rows. At this data size it is
  still fast. (Measured before the `by_pump` projection; see below for the effect.)

Loading: the wide backfill took 6.5 min for 2 days (30k rows per insert, ~3.3 s each), and
`derive-narrow` 15 min with no retries. Live, each minute of 1,000 pumps costs ~0.3 MB upload for
wide and ~0.46 MB for narrow.

**Background merges.** Measured from `system.part_log` on the same service, over every merge of
both tables since creation (backfill, `derive-narrow` and ~2 h of streaming). Both tables hold the
same 2.98 M pump-minutes.

| | Wide | Narrow | Wide / narrow |
|---|---|---|---|
| Merges | 41 | 43 | |
| Merge time | 1,073 s | 188 s | 5.7× |
| CPU | 1,035 s (~350 µs per pump-minute) | 170 s (~57 µs per pump-minute) | 6.1× |
| Read (uncompressed) | 44.9 GiB | 18.4 GiB | 2.4× |
| Written (compressed) | 3.7 GiB (~4× table size) | 1.3 GiB (~1.7× table size) | 2.9× |
| Peak memory per merge | 537 MiB (avg 152 MiB) | 169 MiB (avg 119 MiB) | 3.2× |

The ratio holds in steady-state streaming: over 30 minutes, wide merges took ~260 µs of CPU per
pump-minute and narrow ~48 µs, so it isn't an effect of the initial load.

- **Why wide costs more:** each wide part has ~3,600 column streams (1,762 `Nullable` columns
  plus their NULL maps). Every merge decompresses, merges and recompresses all of them, even when
  90% are NULL. Narrow parts have four columns.
- **Memory depends on the merge algorithm.** Horizontal merges keep a buffer per stream open at
  once and peak at 537 MiB on the wide table. Vertical merges (one column at a time) peak at
  ~140 MiB but took 95% of the wide merge time. Narrow merges need ~170 MiB either way. Keep
  vertical merges enabled for the wide table (the default).
- **Write amplification:** wide parts were rewritten ~4× their final size, narrow ~1.7×. Part of
  this is how the data was loaded (245 small wide backfill parts, large `derive-narrow` blocks),
  but the steady-state gap is the same.
- **At full scale** (100k pumps, 100k pump-minutes per minute), extrapolating these per
  pump-minute rates: wide merges need ~0.6–1 core continuously, narrow ~0.1–0.2 core, rising
  somewhat as parts reach higher merge levels. Wide merges peak at ~0.5 GiB each, so several
  concurrent merges take a few GiB of a 16 GiB replica; narrow stays under 200 MiB per merge.

Merges are the narrow schema's clearest advantage, but they cost the wide table less than one
core at this scale, while the pivot costs every core-use-case query 10× the memory. So the
recommendation stays: wide, with merge capacity planned for it, and a narrow side table if the
long tail of rare variables grows.

**Experiment: narrow ordered by `(pump_id, ts)`.** Why `var` comes first in the narrow key: a
copy of `telemetry_narrow` that differs only in `ORDER BY (pump_id, ts)` (`telemetry_narrow_pk`,
492.6 M rows copied server-side, row counts identical), run through the same six scenarios over
the same fixed 24 h window. Times are three warm runs after one cold run. Rows, bytes and memory
come from `system.query_log`, so memory reads higher than in the table above. Compare within this
table only. All three tables return the same results.

| Scenario | Wide | Narrow `(var, pump_id, ts)` | Narrow `(pump_id, ts)` |
|---|---|---|---|
| State filter + measurement (core) | 62–66 ms, 1.5 M rows, 14 MB, 81 MB mem | 104–142 ms, 4.7 M, 80 MB, 187 MB | **2.1–3.3 s**, 210 M, 3.7 GB, 238 MB |
| One pump, 8 variables | 61 ms, 14 k rows, 0.4 MB, 90 MB mem | 29–92 ms, 688 k, 12 MB, 64 MB | **22–23 ms**, 279 k, 5 MB, 53 MB |
| Fleet KPI by firmware (join) | 69–71 ms, 1.5 M, 14 MB, 77 MB | 97–100 ms, 3.1 M, 54 MB, 130 MB | **2.5–2.6 s**, 253 M, 4.3 GB, 243 MB |
| Sparse measurement + state filter | 57–61 ms, 1.5 M, 15 MB, 60 MB | 76–110 ms, 1.7 M, 30 MB, 107 MB | **2.1–2.2 s**, 204 M, 3.6 GB, 238 MB |
| One sparse variable | 50–52 ms, 1.5 M, 14 MB, 44 MB | 16–17 ms, 172 k, 2.3 MB, 40 MB | 457–473 ms, 52 M, 715 MB, 229 MB |
| One core variable | 50–61 ms, 1.5 M, 12 MB, 46 MB | 29–31 ms, 1.6 M, 22 MB, 51 MB | **1.3 s**, 167 M, 2.4 GB, 233 MB |

The "one core variable" figures for the `(pump_id, ts)` table come from the server's per-query
summary instead of the query log.

- **Faster only for one pump:** 22 ms, ahead of both wide and the `var`-first narrow table,
  because all of a pump's values are in one key range instead of one per variable.
- **8–37× slower for every fleet-wide query**, at about 2× the memory. Without `var` in the key,
  a query over all pumps reads every variable's rows in the window (up to 4.3 GB to use 2–3 of
  the ~162 variables per pump-minute). With `pump_id` first, a time filter only prunes by daily
  partition. The core use case goes from ~0.1 s to 2–3 s, about 40× wide.
- **3.2× the storage:** 2.74 GB instead of 0.85 GB, 5.6 instead of 1.6–2.0 bytes per row.
  Neighbouring rows now belong to different variables, so `value` with its `Delta` codec takes
  3.4 instead of 1.0 bytes per row, `var` 0.49 instead of 0.002, and the hidden `_block_offset`
  column 1.76 instead of 0.24.

At 100k pumps the fleet queries would read ~100× more, roughly 400 GB per 24 h query, so this key
is out for the core use case.

**The `by_pump` projection** gets the one-pump speed without that cost. `telemetry_narrow` now
carries `PROJECTION by_pump (SELECT * ORDER BY pump_id, ts)`. Materializing it on the existing 609 M
rows took 76 s. Rerunning the six scenarios (24 h window ending Dec 7 07:36 UTC, three warm runs,
stats from the server's per-query summary):

- **The optimizer uses it only for the one-pump query** (`system.query_log.projections`). Every
  fleet-wide query still reads the `var`-first base table.
- **One pump, 8 variables: 28–29 ms** reading 344 k rows (6.5 MB), against 75–77 ms for wide. Without
  the projection it read ~2× the rows and took 29–92 ms.
- **The other five scenarios are unchanged** relative to wide: core 155–163 ms (wide 89–94),
  join KPI 119–125 ms (110–113), sparse + filter 91–98 ms (76), one sparse variable 30–31 ms (70–78),
  one core variable 41 ms (71–75). Absolute times are ~1.4× higher than the runs above on both
  schemas, so the service was slower that morning; compare within the run.
- **Cost:** the projection takes 1.84 GB next to the base table's 1.23 GB, so the narrow table
  is 2.5× larger (3.07 GB on disk). That's the same poor compression as the `(pump_id, ts)` table,
  for the same reason. Average narrow insert time went from 147 ms to 193 ms. Lightweight deletes
  now rebuild the projection for the affected parts.

With the projection, narrow on disk is 2.3× the wide table (3.07 vs 1.35 GB for the same
pump-minutes), which undoes the storage advantage sparsity gave it.

## Load test: 100k pumps

One hour of live streaming at full scale (Dec 7, 11:42–12:42 UTC) on the dedicated 2 × 16 GB
service, into a separate `heatpump_load` database with the same schema (incl. the `by_pump`
projection) and `hpgen init --pumps 100000`. Both tables were written every minute
(`--schema both`). The 1,000-pump demo stream kept running alongside (~1% of the service). All 60
minutes arrived: 100,000 wide rows and ~16.2 M narrow rows per minute, no errors or retries.

| | Measured |
|---|---|
| CPU, both replicas | 0.4–1.5 cores per 10 min, ~1 core on average (of 8) |
| Memory | at most 4.5 / 4.0 GiB per replica (of 16) |
| Insert, server CPU | wide 0.2 s per 100k rows, narrow 0.3 s per 16.2 M rows |
| Insert, wall time | wide 13.6 s, narrow 18.8 s per minute, almost all of it waiting on the upload |
| Merges, wide | 10 merges, 1,451 CPU-s (~0.4 core), peak 47 MiB (all vertical), 3.9 GiB written |
| Merges, narrow + projection | 9 merges, 612 CPU-s (~0.17 core), peak 283 MiB, 8.0 GiB written |
| Storage after 1 h | wide 2.4 GiB (8 parts, level ≤ 2); narrow 6.5 GiB, of which `by_pump` 2.9 GiB |

The generator took 1.7–2.1 s per tick, and each minute's inserts took ~32 s of the 60 because
one laptop uploaded 112 MB per minute at 3–4 MB/s. The service itself was not the bottleneck.
Real devices arriving over many connections would not hit that limit. Merges cost wide less than
the earlier extrapolation (0.6–1 core), but they had only reached level 2 after an hour. They will
grow as parts approach day-sized merges (the longest so far took 247 s).

Queries over the hour of 100k-pump data, three warm runs during ingest (stats from the server's
per-query summary):

| Scenario | Wide | Narrow |
|---|---|---|
| State filter + measurement (core) | 119–180 ms, 6.0 M rows, 54 MB, 205 MB mem | 587–611 ms, 18.4 M rows, 313 MB, 642 MB mem |
| One pump, 8 variables | 45–46 ms, 10 k rows, 84 MB mem | **19–20 ms**, 98 k rows, 58 MB mem (`by_pump`) |
| Fleet KPI by firmware (join) | 185–192 ms, 6.1 M rows, 214 MB mem | 414–433 ms, 12.4 M rows, 439 MB mem |
| Sparse measurement + state filter | 82–84 ms, 6.0 M rows, 192 MB mem | 198–239 ms, 6.6 M rows, 338 MB mem |
| One sparse variable | 64–68 ms, 6.0 M rows, 135 MB mem | **17–18 ms**, 426 k rows, 46 MB mem |
| One core variable | 65–67 ms, 6.0 M rows, 136 MB mem | 55–58 ms, 6.1 M rows, 55 MB mem |

**Is 2 × 16 GB right for 100k pumps?**

- **Wide only: yes, with headroom.** Ingest and merges use ~1 of 8 cores and under a third of the
  memory. A 24 h fleet query reads ~144 M rows; projected linearly, 3–4 s at roughly constant
  memory (it aggregates into 15-minute buckets). If dashboards mostly look at recent hours,
  2 × 8 GB would likely do.
- **Narrow: not for 24 h fleet queries.** Ingest is fine, but the pivot's memory grows with
  pumps × minutes in the window: 642 MB for 1 h projects to ~15 GB for 24 h, more than one
  16 GiB replica can give a query.
- **Storage is the larger cost:** ~57 GiB/day for wide before merges finish (~10 TB at the
  180-day TTL), ~155 GiB/day for narrow with the projection.

Caveats: one hour, so merges had not reached steady state; the 24 h figures are linear
projections, not measurements.

## Dashboard

- **Fleet overview:** live KPIs (last 10 minutes), fleet load vs. heat delivered,
  comparison by source/model/firmware/country, and active alarms.
- **State × measurement explorer:** the core use case. Pick pumps (all / by attribute /
  by ID), up to 4 state filters, up to 4 measurements (searchable over all 1,500), and an
  aggregation. Then see the time series, a breakdown by a state or pump attribute, and the
  top/bottom pumps.
- **Pump detail:** operating-mode timeline, temperatures, power, COP and counter deltas for
  one pump.
- **Schemas:** storage of the wide, narrow and map tables, and six reference queries run
  against all three with time, rows/bytes read and peak memory. The window is the last 24 h
  that all three cover, so it ends where wide and narrow stopped being streamed. Since the
  ground-source rebuild the map table holds different simulated values, so the query results
  differ between the tables; the costs are still comparable.
- **Schema switch (header):** *Map* (default, the live `telemetry_map_b`), *Wide* or
  *Narrow*. Every panel above then queries that table. In map mode, sparse variables are read
  as `measurements['name']` / `states['name']` (see `dashboard/src/source.ts`). The choice is
  remembered per browser.

All queries use ClickHouse typed query parameters (`{col:Identifier}`,
`{ids:Array(UInt32)}`, …), so user input is never concatenated into SQL. They run read-only:
as the local `dashboard` user, and always with `readonly=2` forced by the Vite proxy. Every panel has a *show SQL* toggle with elapsed time, rows read,
bytes read and peak memory.

### The same dashboard in ClickStack

[`clickstack/`](clickstack/) rebuilds the four pages as ClickStack dashboards, plus a *Legacy View* report, on the same
service. All tiles are raw SQL tiles. `python3 clickstack/build.py` writes
`clickstack/dashboards/*.json`. To import them:

1. In ClickStack (the *ClickStack* link in the Cloud console), go to *Team settings › Sources*
   and add a Logs source called **Heat pump telemetry (map)** on `heatpump.telemetry_map_b`,
   with timestamp column `ts`.
2. Go to *Dashboards › Import* and import each file.

What differs from the React app:

- **Dropdowns:** they are dashboard variables. The metric, pump attribute, aggregation and
  group-by each have a fixed list. The Explorer's measurement list comes from a query on
  `heatpump.variables`, the same catalog the React app uses. It holds all 1,495 measurements
  and you can type to search it. In this dataset only 894 of them ever report a value
  (sparse fill), so picking one of the others gives empty tiles.
- **Explorer:** the state filters are fixed to `op_mode`, `compressor_on`,
  `defrost_active` and `alarm_active`. Filters and measurement come from the same map-table
  row: a core measurement is its column, any other is `measurements[name]`, picked with a
  `multiIf` over the 26 core names. The name is a constant, so only one map bucket is read. The top and bottom 15 pumps are
  two separate tables, not a toggle.
- **Saved defaults:** each dashboard opens on the last 24 hours (*Legacy View*: 2 days), and the Explorer also opens
  with `compressor_on = on` and `defrost_active = off`. These were saved in the ClickStack UI
  (*Save Query & Filters as Default*) and are not in the JSON.
- **Pump detail:** the operating-mode strip is a stacked bar of minutes per mode per bucket.
- **Schemas:** there is no schema switch in the header. Each reference query is shown three
  times, once per schema (wide, narrow, map). ClickStack does not show query statistics, so a tile reads each tile's
  time, rows, bytes and memory from `system.query_log`. Each query is tagged with a
  `/* hp:<scenario>:<schema> */` comment.
- **Clicking a pump:** a row in *Active alarms* (Fleet overview) or in the lowest/highest 15
  pumps (Explorer) opens *Pump detail* for that pump, keeping the time range. This is a
  table row click action (`onClick` in the JSON) that finds the dashboard by its name, so
  it still works after a re-import. In the dropdowns, pump ids are zero-padded (`0007`)
  because ClickStack sorts the values as text.

**Legacy View** (`5-legacy.json`) is a fifth dashboard with no React counterpart: the fleet
overview as a fixed daily report. Nothing after midnight UTC of the current day is shown (the
cutoff is `toStartOfDay(now())` on the server, which runs in UTC), and every metric is
aggregated in fixed 1-hour buckets (`toStartOfHour(ts)`) instead of ClickStack's auto
granularity. The KPI tiles show the previous day's last bucket (23:00–24:00 UTC). The charts
are fleet load vs. heat, the Metric × By KPI as one line per pump attribute value, and the share
of pump-minutes per state (compressor, defrost, hot water, backup heater, alarm). The alarms
table lists pumps whose last report before midnight carries an error code. ClickStack draws the
time-series lines down to 0 after the cutoff, because it fills empty buckets with zero.
