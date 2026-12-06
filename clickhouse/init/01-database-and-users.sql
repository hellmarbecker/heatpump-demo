-- Runs once, when the ClickHouse data volume is first created.
-- Tables are created by the generator (`hpgen init`) because the wide table's
-- 1,800 columns are generated from the variable catalog.

CREATE DATABASE IF NOT EXISTS heatpump;

-- Read-only user for the dashboard. readonly = 2 allows per-query settings
-- (e.g. output format) but no writes or DDL.
CREATE USER IF NOT EXISTS dashboard IDENTIFIED BY 'dashboard'
    SETTINGS readonly = 2, max_execution_time = 60 MAX 120;
GRANT SELECT ON heatpump.* TO dashboard;
