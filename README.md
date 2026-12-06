# Heat pump fleet telemetry on ClickHouse

A simulator and dashboard for a heat pump manufacturer: up to **100,000 heat pumps**, each
reporting **1,800 data points once a minute** (300 states, 1,500 measurements and counters),
stored in ClickHouse and explored through a React + Vite + TypeScript dashboard.

```
generator/  Python simulator (numpy + pyarrow + clickhouse-connect) → INSERT … FORMAT Arrow
clickhouse/ docker-compose config: database + read-only `dashboard` user
schema/     generated DDL (ddl.sql) for reference
dashboard/  React + Vite + TS app, talks to ClickHouse HTTP through the Vite proxy
```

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

Then open http://localhost:5173. To keep data flowing while you demo:

```bash
uv run hpgen stream                    # continuous: one INSERT per minute, wall-clock aligned
uv run hpgen stream --flush-every 15   # batch: devices buffer and upload every 15 minutes
uv run hpgen stream --speedup 60       # one simulated hour per real minute
```

`stream` resumes right after existing data (and continues the cumulative counters from
ClickHouse) if that data is less than 6 hours old; otherwise it starts at "now".

**Full scale:** `hpgen init --pumps 100000 --drop`. One tick (100k rows × 1,802 columns)
generates in ~1 s and inserts in ~12 s on a laptop, so live mode keeps up with real time.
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
which is ~1.9 KB per pump-minute on the wire. Upload bandwidth is therefore the limit for
remote servers: 1,000 pumps need ~2 MB per minute live, and a 2-day backfill is ~5.5 GB
(~20 min at 4–5 MB/s). Streaming 100k pumps live needs a sustained ~3 MB/s upstream.
Real environment variables override `.env`, and `CH_HOST` / `CH_PORT` / `CH_USER` /
`CH_PASSWORD` / `CH_SECURE` are short aliases. Without a `.env`, everything targets the local
docker-compose server. The Vite proxy injects the credentials on the server side and forces
`readonly=2` on every query, so the browser can never write, even when the configured user
can. For a shared deployment, create a dedicated read-only user and set `CH_USER` /
`CH_PASSWORD` for the dashboard.

## The simulation

Every pump gets a model (6–16 kW), firmware, country and climate. Each minute:
outdoor temperature (season + day/night + weather) → heating demand → an operating-mode state
machine (standby / heating / DHW / cooling, defrost, backup heater, SG-Ready blocking, night
silent mode, faults) → compressor frequency, flow/return temperatures, refrigerant pressures,
power, heat and COP, and monotonic counters (Wh, starts, run minutes). The other ~1,700
variables are per-subsystem status registers and sensor channels that are coupled to compressor
load and outdoor temperature.

Planted stories to find in the dashboard:

| Story | Where to see it |
|---|---|
| Firmware 5.0.2 triggers ~2.5× more defrost cycles | Fleet overview → *Defrost share* by firmware |
| ~1% of pumps have a slow refrigerant leak (low `p_low`, low COP) | Explorer → lowest pumps by `cop`; Fleet → *Low-side pressure* |
| Faults force the compressor off and the backup heater on (COP ≈ 1) | Fleet → *Active alarms* → click a pump |
| SG-Ready participants are blocked by the utility 17:00–19:00 | Explorer → filter `sg_ready_state = 1` |

## Schema design: wide vs. narrow vs. map

The workload decides it. The access pattern is *"filter by a state column, aggregate one or a
few measurements, over one pump or a set of pumps, over a time range"*. Every row (a pump-minute)
always carries the full set of variables, and the catalog changes rarely (firmware releases).

**Volume:** 100,000 pumps × 1/min = 1,667 rows/s = **144 M rows/day** in a wide table;
× 1,800 values = **3 M values/s = 259 B values/day**.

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
- **Sparse variables:** model-specific variables are stored as defaults (0) for other
  models. Sparse/constant columns compress to almost nothing, so this costs little. Avoid
  `Nullable` unless "missing" must differ from 0.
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
- Sparse data costs nothing (absent = no row).
- "One variable over all pumps" is a contiguous range scan.

**Cons**
- **1,800× the rows:** 259 B rows/day. `pump_id`, `ts` and `var` are repeated for every
  value. Sorted columns compress well, but row count drives CPU for inserts, merges and
  every aggregation.
- **The core use case needs a pivot.** "measurement where state = x" means correlating two
  rows: `GROUP BY pump_id, ts` with `anyIf(value, var = 'compressor_on')` and
  `avgIf(value, var = 'cop')`, or a self-join. Both read and shuffle far more data than the
  wide table, and get worse with every extra state filter.
- **One value type for everything:** you get `Float64` for states and counters too, or
  several value columns (`value_int`, `value_float`, `value_str`), which loses the per-column
  codecs.

**Use it when** the variable set is open-ended (thousands of optional, model-specific
points), or as a secondary table for rarely used diagnostics.

### 3. Map attributes ("OTel/log style") — `Map(LowCardinality(String), Float32)`

```sql
CREATE TABLE telemetry_map (
  pump_id UInt32, ts DateTime,
  states Map(LowCardinality(String), UInt16),
  measurements Map(LowCardinality(String), Float32),
  INDEX idx_mkeys mapKeys(measurements) TYPE bloom_filter
) ORDER BY (pump_id, ts)
```

**Pros**
- One row per pump-minute, as in the wide table, so state filter and measurement stay on
  the same row with no pivot.
- New variables need no DDL. This is what the OpenTelemetry logs/traces schema does with
  `LogAttributes` / `ResourceAttributes`.

**Cons**
- **Reading one key reads the whole map.** `measurements['cop']` has to decompress all 1,500
  keys and values of every row it touches (with the default serialization). That throws away
  the main columnar advantage: the core query reads roughly *all* measurement data instead of
  two columns.
- Keys are stored in every row (LowCardinality helps, but not fully), and values of
  different variables are interleaved, so compression is much worse.
- Bloom-filter indexes on `mapKeys` / `mapValues` only help *find rows that contain a key or
  value* (needle-in-haystack, as in logs). They do nothing for "aggregate this key over
  everything", which is this workload.
- Maps fit sparse, low-volume, open-ended tags. They do not fit 1,500 dense metrics.

### 4. Worth knowing: the `JSON` type

ClickHouse's native `JSON` column type (GA since 25.3) stores each path as its own subcolumn.
That gives map-like flexibility with wide-table-like reads of a single path. With 1,800 dense
paths you would declare them as typed hints or raise `max_dynamic_paths` (default 1024),
which is effectively a wide table described in a different way, with more insert-time parsing.
It is a good fit for the long tail of optional or model-specific variables.

### Recommendation

**Wide table for the known catalog** (this repo). If the variable set later becomes truly open
or highly model-specific, keep the wide table for the core set that is queried often (the few
hundred variables dashboards and analytics use), and put the long tail in a `JSON` column or a
narrow side table.

### Measured on the simulated data

2 days × 1,000 pumps = 2.88 M rows: **4.3 GiB compressed / 17 GiB raw (4×), ~1.6 KB per
pump-minute.** By type: states 58×, counters 19×, measurements 3.8×. At 100k pumps that
extrapolates to ~230 GB/day. This is pessimistic, because the generic sensor channels carry
synthetic random noise. Real sensor data with sample-and-hold registers usually compresses far
better. Codec choice was measured too: on quantised floats, `Delta + ZSTD` beat `Gorilla` (3.6× vs
2.1×) and plain ZSTD (3.0×). A typical explorer query over the full 2 days (3 of 1,802 columns)
runs in ~70 ms and reads ~15 MB.

### What else is in the schema

- `pumps`: master data (model, firmware, country, …), used for pump-set filters via
  `pump_id IN (SELECT pump_id FROM pumps WHERE …)`, which prunes on the primary key.
- `variables`: the catalog (kind = state / measurement / counter, unit, value labels). The
  dashboard builds its pickers and labels from it.
- `telemetry`: `PARTITION BY toYYYYMMDD(ts)`, `ORDER BY (pump_id, ts)`, `TTL 180 days`.

Likely next steps at full scale: a materialized view into an hourly `AggregatingMergeTree`
for the fleet overview tiles, a projection ordered by `ts` if fleet-wide "last N minutes"
queries dominate, and `Decimal`/scaled-integer storage with `T64` for measurements with a fixed
resolution.

## Dashboard

- **Fleet overview:** live KPIs (last 10 minutes), fleet load vs. heat delivered,
  comparison by model/firmware/country, and active alarms.
- **State × measurement explorer:** the core use case. Pick pumps (all / by attribute /
  by ID), up to 4 state filters, up to 4 measurements (searchable over all 1,500), and an
  aggregation. Then see the time series, a breakdown by a state or pump attribute, and the
  top/bottom pumps.
- **Pump detail:** operating-mode timeline, temperatures, power, COP and counter deltas for
  one pump.

All queries use ClickHouse typed query parameters (`{col:Identifier}`,
`{ids:Array(UInt32)}`, …), so user input is never concatenated into SQL. They run as the
read-only `dashboard` user. Every panel has a *show SQL* toggle with elapsed time, rows read
and bytes read.
