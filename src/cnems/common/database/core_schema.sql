-- Core output tables.
--
-- ``scenario`` holds one row per run, keyed by ``name`` (``CommonConfig.scenario_name``); every
-- output table's ``scenario`` column references it. SQLite enforces foreign keys only on
-- connections that run ``PRAGMA foreign_keys = ON``.
--
-- Electricity: one table per entry in ``core_variable_indices``
-- (cnems.models.electricity.postprocessor). Columns follow the extracted DataFrames:
-- ``scenario``, then the variable's index columns in order, then a value column named after the
-- variable. The value is nullable because extraction uses ``pyo.value(..., exception=False)``.
-- Region and tech ids are TEXT, as the model holds them (e.g. ``'7'``, ``'10_seasonal'``):
-- INTEGER affinity would store ``'7'`` as ``7``, which no longer matches the model's key when
-- read back.
--
-- Natural gas: one ``ng_``-prefixed table per entry in ``LEDGER_VARIABLES``
-- (cnems.models.natural_gas.sequencer), laid out the same way, plus ``ng_gas_price``, the
-- regional price (the demand-balance dual).  Supply steps are TEXT (``'step1'``).

CREATE TABLE IF NOT EXISTS scenario (
    name          TEXT PRIMARY KEY,                                -- CommonConfig.scenario_name
    created_at    TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),       -- run time, UTC
    common_config TEXT NOT NULL CHECK (json_valid(common_config)), -- CommonConfig as JSON
    run_status    TEXT
);

-- one row per model per run; ``objective`` is NULL where no whole-run total applies (myopic runs)
CREATE TABLE IF NOT EXISTS objective_results (
    scenario     TEXT NOT NULL,
    model        TEXT NOT NULL,
    solve_status TEXT,
    objective    REAL,
    PRIMARY KEY (scenario, model),
    FOREIGN KEY (scenario) REFERENCES scenario (name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS generation_total (
    scenario         TEXT    NOT NULL,
    region           TEXT    NOT NULL,
    tech             TEXT    NOT NULL,
    step             INTEGER NOT NULL,
    year             INTEGER NOT NULL,
    hour             INTEGER NOT NULL,
    generation_total REAL,
    PRIMARY KEY (scenario, region, tech, step, year, hour),
    FOREIGN KEY (scenario) REFERENCES scenario (name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS capacity_builds (
    scenario        TEXT    NOT NULL,
    region          TEXT    NOT NULL,
    tech            TEXT    NOT NULL,
    step            INTEGER NOT NULL,
    year            INTEGER NOT NULL,
    capacity_builds REAL,
    PRIMARY KEY (scenario, region, tech, step, year),
    FOREIGN KEY (scenario) REFERENCES scenario (name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS capacity_retirements (
    scenario             TEXT    NOT NULL,
    region               TEXT    NOT NULL,
    tech                 TEXT    NOT NULL,
    step                 INTEGER NOT NULL,
    year                 INTEGER NOT NULL,
    capacity_retirements REAL,
    PRIMARY KEY (scenario, region, tech, step, year),
    FOREIGN KEY (scenario) REFERENCES scenario (name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS capacity_total (
    scenario       TEXT    NOT NULL,
    region         TEXT    NOT NULL,
    tech           TEXT    NOT NULL,
    step           INTEGER NOT NULL,
    year           INTEGER NOT NULL,
    capacity_total REAL,
    PRIMARY KEY (scenario, region, tech, step, year),
    FOREIGN KEY (scenario) REFERENCES scenario (name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS storage_inflow (
    scenario       TEXT    NOT NULL,
    region         TEXT    NOT NULL,
    tech           TEXT    NOT NULL,
    step           INTEGER NOT NULL,
    year           INTEGER NOT NULL,
    hour           INTEGER NOT NULL,
    storage_inflow REAL,
    PRIMARY KEY (scenario, region, tech, step, year, hour),
    FOREIGN KEY (scenario) REFERENCES scenario (name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS storage_outflow (
    scenario        TEXT    NOT NULL,
    region          TEXT    NOT NULL,
    tech            TEXT    NOT NULL,
    step            INTEGER NOT NULL,
    year            INTEGER NOT NULL,
    hour            INTEGER NOT NULL,
    storage_outflow REAL,
    PRIMARY KEY (scenario, region, tech, step, year, hour),
    FOREIGN KEY (scenario) REFERENCES scenario (name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS storage_level (
    scenario      TEXT    NOT NULL,
    region        TEXT    NOT NULL,
    tech          TEXT    NOT NULL,
    step          INTEGER NOT NULL,
    year          INTEGER NOT NULL,
    hour          INTEGER NOT NULL,
    storage_level REAL,
    PRIMARY KEY (scenario, region, tech, step, year, hour),
    FOREIGN KEY (scenario) REFERENCES scenario (name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS trade_interregional (
    scenario            TEXT    NOT NULL,
    region_destination  TEXT    NOT NULL,
    region_source       TEXT    NOT NULL,
    year                INTEGER NOT NULL,
    hour                INTEGER NOT NULL,
    trade_interregional REAL,
    PRIMARY KEY (scenario, region_destination, region_source, year, hour),
    FOREIGN KEY (scenario) REFERENCES scenario (name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS trade_international (
    scenario             TEXT    NOT NULL,
    region_domestic      TEXT    NOT NULL,
    region_international TEXT    NOT NULL,
    step                 INTEGER NOT NULL,
    year                 INTEGER NOT NULL,
    hour                 INTEGER NOT NULL,
    trade_international  REAL,
    PRIMARY KEY (scenario, region_domestic, region_international, step, year, hour),
    FOREIGN KEY (scenario) REFERENCES scenario (name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS unmet_load (
    scenario   TEXT    NOT NULL,
    region     TEXT    NOT NULL,
    year       INTEGER NOT NULL,
    hour       INTEGER NOT NULL,
    unmet_load REAL,
    PRIMARY KEY (scenario, region, year, hour),
    FOREIGN KEY (scenario) REFERENCES scenario (name) ON DELETE CASCADE
);

-- ---- natural gas ----

CREATE TABLE IF NOT EXISTS ng_sstep (
    scenario TEXT    NOT NULL,
    region   TEXT    NOT NULL,
    step     TEXT    NOT NULL,
    year     INTEGER NOT NULL,
    sstep    REAL,
    PRIMARY KEY (scenario, region, step, year),
    FOREIGN KEY (scenario) REFERENCES scenario (name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS ng_production_total (
    scenario         TEXT    NOT NULL,
    region           TEXT    NOT NULL,
    year             INTEGER NOT NULL,
    production_total REAL,
    PRIMARY KEY (scenario, region, year),
    FOREIGN KEY (scenario) REFERENCES scenario (name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS ng_pipe_flow (
    scenario    TEXT    NOT NULL,
    origin      TEXT    NOT NULL,
    destination TEXT    NOT NULL,
    year        INTEGER NOT NULL,
    pipe_flow   REAL,
    PRIMARY KEY (scenario, origin, destination, year),
    FOREIGN KEY (scenario) REFERENCES scenario (name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS ng_lng_import (
    scenario   TEXT    NOT NULL,
    region     TEXT    NOT NULL,
    partner    TEXT    NOT NULL,
    year       INTEGER NOT NULL,
    lng_import REAL,
    PRIMARY KEY (scenario, region, partner, year),
    FOREIGN KEY (scenario) REFERENCES scenario (name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS ng_lng_export_step (
    scenario        TEXT    NOT NULL,
    region          TEXT    NOT NULL,
    partner         TEXT    NOT NULL,
    seg             INTEGER NOT NULL,
    year            INTEGER NOT NULL,
    lng_export_step REAL,
    PRIMARY KEY (scenario, region, partner, seg, year),
    FOREIGN KEY (scenario) REFERENCES scenario (name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS ng_stor_inject (
    scenario    TEXT    NOT NULL,
    region      TEXT    NOT NULL,
    year        INTEGER NOT NULL,
    stor_inject REAL,
    PRIMARY KEY (scenario, region, year),
    FOREIGN KEY (scenario) REFERENCES scenario (name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS ng_stor_withdraw (
    scenario      TEXT    NOT NULL,
    region        TEXT    NOT NULL,
    year          INTEGER NOT NULL,
    stor_withdraw REAL,
    PRIMARY KEY (scenario, region, year),
    FOREIGN KEY (scenario) REFERENCES scenario (name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS ng_unserved (
    scenario TEXT    NOT NULL,
    region   TEXT    NOT NULL,
    year     INTEGER NOT NULL,
    unserved REAL,
    PRIMARY KEY (scenario, region, year),
    FOREIGN KEY (scenario) REFERENCES scenario (name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS ng_slack_demand (
    scenario     TEXT    NOT NULL,
    region       TEXT    NOT NULL,
    year         INTEGER NOT NULL,
    slack_demand REAL,
    PRIMARY KEY (scenario, region, year),
    FOREIGN KEY (scenario) REFERENCES scenario (name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS ng_gas_price (
    scenario  TEXT    NOT NULL,
    region    TEXT    NOT NULL,
    year      INTEGER NOT NULL,
    gas_price REAL,
    PRIMARY KEY (scenario, region, year),
    FOREIGN KEY (scenario) REFERENCES scenario (name) ON DELETE CASCADE
);
