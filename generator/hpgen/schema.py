"""DDL for the heat pump database, generated from the variable catalog."""

from __future__ import annotations

from .catalog import CATALOG

DB = "heatpump"
TELEMETRY_SETTINGS = "vertical_merge_algorithm_min_rows_to_activate = 1, vertical_merge_algorithm_min_columns_to_activate = 1"


def telemetry_ddl(db: str = DB, ttl_days: int = 180) -> str:
    cols = [
        "    pump_id UInt32",
        "    ts DateTime CODEC(Delta, ZSTD(1))",
    ]
    for v in CATALOG:
        comment = v.description + (f" [{v.unit}]" if v.unit else "")
        cols.append(f"    {v.name} {v.column_type} COMMENT '{comment.replace(chr(39), '')}' {v.codec}")
    body = ",\n".join(cols)
    return f"""CREATE TABLE IF NOT EXISTS {db}.telemetry
(
{body}
)
ENGINE = MergeTree
PARTITION BY toYYYYMMDD(ts)
ORDER BY (pump_id, ts)
TTL ts + INTERVAL {ttl_days} DAY
-- Merge column by column: a horizontal merge of 1,800 columns buffers all of them at once.
SETTINGS {TELEMETRY_SETTINGS}
COMMENT 'One row per heat pump per minute; one column per data point, NULL when not reported (wide schema)'"""


def narrow_ddl(db: str = DB, ttl_days: int = 180) -> str:
    return f"""CREATE TABLE IF NOT EXISTS {db}.telemetry_narrow
(
    var LowCardinality(String) COMMENT 'Variable name, see variables.name',
    pump_id UInt32,
    ts DateTime CODEC(Delta, ZSTD(1)),
    value Float64 CODEC(Delta, ZSTD(1)) COMMENT 'States, counters and measurements all as Float64',
    -- var first serves fleet-wide queries; this copy ordered by pump serves one-pump queries.
    PROJECTION by_pump (SELECT * ORDER BY pump_id, ts)
)
ENGINE = MergeTree
PARTITION BY toYYYYMMDD(ts)
ORDER BY (var, pump_id, ts)
TTL ts + INTERVAL {ttl_days} DAY
-- derive-narrow re-does a partial hour with a lightweight DELETE; rebuild the projection then.
SETTINGS lightweight_mutation_projection_mode = 'rebuild'
COMMENT 'One row per reported data point per heat pump per minute (narrow / EAV schema)'"""


def unpivot_select(where: str, db: str = DB) -> str:
    """SELECT that turns wide rows into narrow rows, server-side (used by derive-narrow).

    NULLs (values the pump did not send) get no narrow row at all.
    """
    names = ", ".join(f"'{v.name}'" for v in CATALOG)
    values = ", ".join(f"toFloat64({v.name})" for v in CATALOG)
    return (f"SELECT var, pump_id, ts, assumeNotNull(v) AS value FROM {db}.telemetry "
            f"ARRAY JOIN [{names}] AS var, [{values}] AS v WHERE ({where}) AND v IS NOT NULL")


def pumps_ddl(db: str = DB) -> str:
    return f"""CREATE TABLE IF NOT EXISTS {db}.pumps
(
    pump_id UInt32,
    serial String,
    model LowCardinality(String),
    rated_kw Float32,
    source LowCardinality(String) COMMENT 'Heat source: air (outdoor air) or ground (brine from a borehole)',
    firmware LowCardinality(String),
    country LowCardinality(String),
    lat Float32,
    lon Float32,
    install_date Date
)
ENGINE = ReplacingMergeTree
ORDER BY pump_id
COMMENT 'Heat pump master data'"""


def variables_ddl(db: str = DB) -> str:
    return f"""CREATE TABLE IF NOT EXISTS {db}.variables
(
    position UInt16,
    name String,
    kind LowCardinality(String),
    ch_type LowCardinality(String),
    subsystem LowCardinality(String),
    unit LowCardinality(String),
    description String,
    core Bool,
    value_labels Map(UInt16, String)
)
ENGINE = ReplacingMergeTree
ORDER BY name
COMMENT 'Catalog of the data points in telemetry: state vs measurement, unit, value labels'"""


def all_ddl(db: str = DB) -> list[str]:
    return [
        f"CREATE DATABASE IF NOT EXISTS {db}",
        pumps_ddl(db),
        variables_ddl(db),
        telemetry_ddl(db),
        narrow_ddl(db),
    ]


def variable_rows() -> list[list]:
    return [
        [i, v.name, v.kind, v.ch_type, v.subsystem, v.unit, v.description, v.core, v.labels]
        for i, v in enumerate(CATALOG)
    ]
