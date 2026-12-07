-- Hybrid Map variants of heatpump.telemetry (README: "3. Map attributes").
-- Built and filled by tools/map_table.py [--buckets]; this is SHOW CREATE TABLE from the service.
-- telemetry_map uses the default 'basic' map serialization, telemetry_map_b 'with_buckets'.

CREATE TABLE heatpump.telemetry_map
(
    `pump_id` UInt32,
    `ts` DateTime CODEC(Delta(4), ZSTD(1)),
    `op_mode` UInt8 COMMENT 'Operating mode' CODEC(ZSTD(1)),
    `compressor_on` UInt8 COMMENT 'Compressor running' CODEC(ZSTD(1)),
    `defrost_active` UInt8 COMMENT 'Defrost cycle active' CODEC(ZSTD(1)),
    `dhw_active` UInt8 COMMENT 'Domestic hot water charging' CODEC(ZSTD(1)),
    `backup_heater_on` UInt8 COMMENT 'Electric backup heater on' CODEC(ZSTD(1)),
    `circ_pump_on` UInt8 COMMENT 'Circulation pump running' CODEC(ZSTD(1)),
    `fan_on` UInt8 COMMENT 'Outdoor fan running' CODEC(ZSTD(1)),
    `error_code` UInt16 COMMENT 'Active error code' CODEC(ZSTD(1)),
    `alarm_active` UInt8 COMMENT 'Any alarm active' CODEC(ZSTD(1)),
    `sg_ready_state` UInt8 COMMENT 'SG Ready grid signal' CODEC(ZSTD(1)),
    `silent_mode` UInt8 COMMENT 'Night silent mode' CODEC(ZSTD(1)),
    `four_way_valve` UInt8 COMMENT '4-way valve reversed (cooling/defrost)' CODEC(ZSTD(1)),
    `t_outdoor` Float32 COMMENT 'Outdoor air temperature [°C]' CODEC(Delta(4), ZSTD(1)),
    `t_flow` Float32 COMMENT 'Flow (supply) water temperature [°C]' CODEC(Delta(4), ZSTD(1)),
    `t_return` Float32 COMMENT 'Return water temperature [°C]' CODEC(Delta(4), ZSTD(1)),
    `t_flow_setpoint` Float32 COMMENT 'Flow temperature setpoint [°C]' CODEC(Delta(4), ZSTD(1)),
    `t_dhw` Float32 COMMENT 'Hot water tank temperature [°C]' CODEC(Delta(4), ZSTD(1)),
    `t_room` Float32 COMMENT 'Room temperature [°C]' CODEC(Delta(4), ZSTD(1)),
    `t_suction` Float32 COMMENT 'Compressor suction temperature [°C]' CODEC(Delta(4), ZSTD(1)),
    `t_discharge` Float32 COMMENT 'Compressor discharge temperature [°C]' CODEC(Delta(4), ZSTD(1)),
    `t_evaporator` Float32 COMMENT 'Evaporator temperature [°C]' CODEC(Delta(4), ZSTD(1)),
    `p_high` Float32 COMMENT 'High-side refrigerant pressure [bar]' CODEC(Delta(4), ZSTD(1)),
    `p_low` Float32 COMMENT 'Low-side refrigerant pressure [bar]' CODEC(Delta(4), ZSTD(1)),
    `compressor_freq` Float32 COMMENT 'Compressor frequency [Hz]' CODEC(Delta(4), ZSTD(1)),
    `fan_speed` Float32 COMMENT 'Outdoor fan speed [rpm]' CODEC(Delta(4), ZSTD(1)),
    `flow_rate` Float32 COMMENT 'Water flow rate [l/min]' CODEC(Delta(4), ZSTD(1)),
    `eev_position` Float32 COMMENT 'Electronic expansion valve opening [%]' CODEC(Delta(4), ZSTD(1)),
    `inverter_temp` Float32 COMMENT 'Inverter heatsink temperature [°C]' CODEC(Delta(4), ZSTD(1)),
    `supply_voltage` Float32 COMMENT 'Supply voltage [V]' CODEC(Delta(4), ZSTD(1)),
    `current` Float32 COMMENT 'Input current [A]' CODEC(Delta(4), ZSTD(1)),
    `power_in` Float32 COMMENT 'Electrical input power [kW]' CODEC(Delta(4), ZSTD(1)),
    `heat_out` Float32 COMMENT 'Thermal output power [kW]' CODEC(Delta(4), ZSTD(1)),
    `cop` Float32 COMMENT 'Instantaneous coefficient of performance' CODEC(Delta(4), ZSTD(1)),
    `energy_in_wh` UInt64 COMMENT 'Cumulative electrical energy [Wh]' CODEC(DoubleDelta, ZSTD(1)),
    `heat_out_wh` UInt64 COMMENT 'Cumulative thermal energy [Wh]' CODEC(DoubleDelta, ZSTD(1)),
    `compressor_starts` UInt32 COMMENT 'Cumulative compressor starts' CODEC(DoubleDelta, ZSTD(1)),
    `compressor_run_min` UInt32 COMMENT 'Cumulative compressor run time [min]' CODEC(DoubleDelta, ZSTD(1)),
    `defrost_count` UInt32 COMMENT 'Cumulative defrost cycles' CODEC(DoubleDelta, ZSTD(1)),
    `states` Map(LowCardinality(String), Nullable(UInt8)) CODEC(ZSTD(1)),
    `measurements` Map(LowCardinality(String), Nullable(Float32)) CODEC(ZSTD(1)),
    INDEX idx_mkeys mapKeys(measurements) TYPE bloom_filter GRANULARITY 1
)
ENGINE = SharedMergeTree('/clickhouse/tables/{uuid}/{shard}', '{replica}')
PARTITION BY toYYYYMMDD(ts)
ORDER BY (pump_id, ts)
TTL ts + toIntervalDay(180)
SETTINGS index_granularity = 8192, min_bytes_for_wide_part = 0
COMMENT 'Hybrid map variant of telemetry: core variables as columns, sparse ones as map keys (benchmark)';

CREATE TABLE heatpump.telemetry_map_b
(
    `pump_id` UInt32,
    `ts` DateTime CODEC(Delta(4), ZSTD(1)),
    `op_mode` UInt8 COMMENT 'Operating mode' CODEC(ZSTD(1)),
    `compressor_on` UInt8 COMMENT 'Compressor running' CODEC(ZSTD(1)),
    `defrost_active` UInt8 COMMENT 'Defrost cycle active' CODEC(ZSTD(1)),
    `dhw_active` UInt8 COMMENT 'Domestic hot water charging' CODEC(ZSTD(1)),
    `backup_heater_on` UInt8 COMMENT 'Electric backup heater on' CODEC(ZSTD(1)),
    `circ_pump_on` UInt8 COMMENT 'Circulation pump running' CODEC(ZSTD(1)),
    `fan_on` UInt8 COMMENT 'Outdoor fan running' CODEC(ZSTD(1)),
    `error_code` UInt16 COMMENT 'Active error code' CODEC(ZSTD(1)),
    `alarm_active` UInt8 COMMENT 'Any alarm active' CODEC(ZSTD(1)),
    `sg_ready_state` UInt8 COMMENT 'SG Ready grid signal' CODEC(ZSTD(1)),
    `silent_mode` UInt8 COMMENT 'Night silent mode' CODEC(ZSTD(1)),
    `four_way_valve` UInt8 COMMENT '4-way valve reversed (cooling/defrost)' CODEC(ZSTD(1)),
    `t_outdoor` Float32 COMMENT 'Outdoor air temperature [°C]' CODEC(Delta(4), ZSTD(1)),
    `t_flow` Float32 COMMENT 'Flow (supply) water temperature [°C]' CODEC(Delta(4), ZSTD(1)),
    `t_return` Float32 COMMENT 'Return water temperature [°C]' CODEC(Delta(4), ZSTD(1)),
    `t_flow_setpoint` Float32 COMMENT 'Flow temperature setpoint [°C]' CODEC(Delta(4), ZSTD(1)),
    `t_dhw` Float32 COMMENT 'Hot water tank temperature [°C]' CODEC(Delta(4), ZSTD(1)),
    `t_room` Float32 COMMENT 'Room temperature [°C]' CODEC(Delta(4), ZSTD(1)),
    `t_suction` Float32 COMMENT 'Compressor suction temperature [°C]' CODEC(Delta(4), ZSTD(1)),
    `t_discharge` Float32 COMMENT 'Compressor discharge temperature [°C]' CODEC(Delta(4), ZSTD(1)),
    `t_evaporator` Float32 COMMENT 'Evaporator temperature [°C]' CODEC(Delta(4), ZSTD(1)),
    `p_high` Float32 COMMENT 'High-side refrigerant pressure [bar]' CODEC(Delta(4), ZSTD(1)),
    `p_low` Float32 COMMENT 'Low-side refrigerant pressure [bar]' CODEC(Delta(4), ZSTD(1)),
    `compressor_freq` Float32 COMMENT 'Compressor frequency [Hz]' CODEC(Delta(4), ZSTD(1)),
    `fan_speed` Float32 COMMENT 'Outdoor fan speed [rpm]' CODEC(Delta(4), ZSTD(1)),
    `flow_rate` Float32 COMMENT 'Water flow rate [l/min]' CODEC(Delta(4), ZSTD(1)),
    `eev_position` Float32 COMMENT 'Electronic expansion valve opening [%]' CODEC(Delta(4), ZSTD(1)),
    `inverter_temp` Float32 COMMENT 'Inverter heatsink temperature [°C]' CODEC(Delta(4), ZSTD(1)),
    `supply_voltage` Float32 COMMENT 'Supply voltage [V]' CODEC(Delta(4), ZSTD(1)),
    `current` Float32 COMMENT 'Input current [A]' CODEC(Delta(4), ZSTD(1)),
    `power_in` Float32 COMMENT 'Electrical input power [kW]' CODEC(Delta(4), ZSTD(1)),
    `heat_out` Float32 COMMENT 'Thermal output power [kW]' CODEC(Delta(4), ZSTD(1)),
    `cop` Float32 COMMENT 'Instantaneous coefficient of performance' CODEC(Delta(4), ZSTD(1)),
    `energy_in_wh` UInt64 COMMENT 'Cumulative electrical energy [Wh]' CODEC(DoubleDelta, ZSTD(1)),
    `heat_out_wh` UInt64 COMMENT 'Cumulative thermal energy [Wh]' CODEC(DoubleDelta, ZSTD(1)),
    `compressor_starts` UInt32 COMMENT 'Cumulative compressor starts' CODEC(DoubleDelta, ZSTD(1)),
    `compressor_run_min` UInt32 COMMENT 'Cumulative compressor run time [min]' CODEC(DoubleDelta, ZSTD(1)),
    `defrost_count` UInt32 COMMENT 'Cumulative defrost cycles' CODEC(DoubleDelta, ZSTD(1)),
    `states` Map(LowCardinality(String), Nullable(UInt8)) CODEC(ZSTD(1)),
    `measurements` Map(LowCardinality(String), Nullable(Float32)) CODEC(ZSTD(1)),
    INDEX idx_mkeys mapKeys(measurements) TYPE bloom_filter GRANULARITY 1
)
ENGINE = SharedMergeTree('/clickhouse/tables/{uuid}/{shard}', '{replica}')
PARTITION BY toYYYYMMDD(ts)
ORDER BY (pump_id, ts)
TTL ts + toIntervalDay(180)
SETTINGS index_granularity = 8192, min_bytes_for_wide_part = 0, map_serialization_version = 'with_buckets', map_serialization_version_for_zero_level_parts = 'with_buckets'
COMMENT 'Hybrid map variant of telemetry: core variables as columns, sparse ones as map keys (benchmark)';
