# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project context

This repo is a large-scale energy model comprising sub-models under `src/cnems/models`, each intended to run
stand-alone or in an integrated construct. Only the electricity model is currently in the repo and
tested; the integration elements in `src/cnems/integrator` are in-work and partly unmaintained.

### Package layout

The code is the installable `cnems` package in a src layout (`src/cnems/`), installed
editable by pixi (`[tool.pixi.pypi-dependencies]`). The modelling code is `cnems.common`,
`cnems.integrator`, and `cnems.models`; `cnems.main` is the CLI (`cnems`
console script / `python -m cnems`), which only dispatches on `RunMode` to a run mode: the
`cnems.drivers` (`standalone`, `standalone_myopic`, `rps_feasibility`) or the `cnems.integrator` iterators. Each
model's config section, config class, and sequencer are listed once in
`cnems.models.registry.REGISTRY`. `cnems.definitions.PROJECT_ROOT` is the repo root, against
which `input/`, `run_configs/`, and `output/` resolve. Always import with the full `cnems.` prefix
(e.g. `from cnems.models.electricity.sequencer import ...`).
`cnems.tools` holds what builds on the model: `tools.analysis` (post-run helpers) and
`tools.interfaces` (Dash apps: `viewer`, and the unmaintained `runner`). The modelling code never
imports `tools`. Reference data the code always needs (temporal mappings, region crosswalks) ships
in `integrator/data/`; scenario data stays in `input/`.

### Configuration

All current code uses the pydantic config system: `src/cnems/common/common_config.py` (`CommonConfig`) plus a
model-specific configuration such as `src/cnems/models/electricity/elec_config.py` (`ElecConfig`), loaded from
a TOML with `[common]` and `[elec_config]` sections via `CommonConfig.from_toml(path)` (or
`parse_config_file(path)`), which returns `(common_config, remainder_dict)`. Enums (`RunMode`,
`ModelType`, `ExpansionLearningType`, `LoadScaleMode`, `ReserveType`, `RPSRequirementType`) are used to control
modes/configuration options. Accounting settings (loan/discount rates, currency base year, loan
terms) live on `CommonConfig.accounting`, an `AccountingConfig`
(`src/cnems/common/accounting/accounting_config.py`) read from an optional `[common.accounting]`
table and defaulting to `DEFAULT_ACCOUNTING_CONFIG`. Costs are discounted to the start of the first
calendar year represented (`CommonConfig.discount_base_year`: `aggregate_start_year` when years are
aggregated, else the first summary year), not to `currency_base_year`, which is reserved for later use.
The method (discounting, and re-amortizing a build's loan over its tech life) is documented in
`docs/accounting.md`; keep it in step with `common/accounting`.
Myopic settings (`view`, `step`, `unmet_load_reversion`) are a `MyopicConfig`
(`src/cnems/common/myopics/myopic_config.py`) read from a `[common.myopic]` table, required only by
`RunMode.STANDALONE_MYOPIC`. A myopic run solves the summary years window by window
(`MyopicModelSequencer` hooks, driven by `StandaloneMyopicDriver`); every window discounts to the
run's `discount_base_year` and costs loan payments through the run's `horizon_end_year` (the last
summary year), not the window's own last year. See `run_configs/*.toml` and `tests/electric/basic_elec_config.toml` for
working examples.

## Commands

The project is managed by the `pixi` build manager:

```bash
# Run all tests (with coverage; writes coverage.xml, then prints a coverage report)
pixi run test

# Lint / type check (ruff check . + pyrefly check src)
pixi run lint

# Format (ruff format + ruff check --fix, plus prettier on YAML)
pixi run format

# Run a single test file / test — enter the env, then call pytest directly
pixi shell
pytest tests/electric/test_basic_run.py -q
pytest tests/electric/learning/test_learning_linear.py::test_linear_learning -q

# Run the model standalone (no config: cli() runs the default run_configs/*.toml scenarios)
pixi shell
cnems [config_path]                # or: python -m cnems [config_path]
```

- ruff config lives in `pyproject.toml`: line-length 100, single quotes.
- pytest-xdist runs tests in parallel by default (`addopts = "-n auto"`); pass `-n0` or
  `-p no:xdist` to force serial execution when debugging a misbehaving test or when you need
  ordered output.
- Test logs are written to `tests/logs/testlog.log` (configured in `pyproject.toml`).
- pre-commit (`prek`) has `no-commit-to-branch` enabled: don't commit directly to `main` — branch
  and open a PR.

## Architecture

### Flow for the electricity model (current, tested path)

1. `CommonConfig.from_toml(path)` parses the `[common]` section into a `CommonConfig`, returning
   `(common_config, remainder_dict)`. The remaining sections are parsed separately, e.g.
   `ElecConfig(**remainder.pop('elec_config'))`.
2. `src/cnems/models/electricity/model_sets.py::ModelSets(common_config, elec_config)` builds the model's sets
   (regions, techs, temporal sets, sparse index sets) from `common_config`/`elec_config` and raw property
   files loaded via `data_ingestor.py`.
3. `src/cnems/models/electricity/param_data.py::ParamData(common_config, elec_config, model_sets)` reads and
   shapes the parameter data (supply curves, capacity factors, costs, transmission limits, etc.). Simple
   params are kept as plain dicts; params still needing manipulation are kept as DataFrames. Some helpers
   still live in `param_utilities.py` (`add_season_index`, `avg_by_group`, `time_map`). Inbound update
   packages are then applied to it in place by `ElecUpdateReader` (see *Update packages* below).
4. `sequencer.py::ElectricitySequencer` implements the `ModelSequencer` ABC
   (`src/cnems/common/model_sequencer.py`: `build_model` / `update_model` / `solve_model` /
   `full_postprocess` / `iteration_postprocess`). `solve_model` returns a
   `(ModelType, IterationStatus)` tuple. Tests build models by calling
   `ElectricitySequencer().build_model(common_config, elec_config)` directly. Its data steps
   (sets, params, update packages, `validate_all`) are `load_data(...) -> (ModelSets, ParamData)`,
   which `build_model` calls and `RunMode.RPS_FEASIBILITY` runs alone (no build or solve).
5. The ABC holds the shared state (`model`, `common_config`, `last_status`, the run's
   `ExchangeSpec`) and has one run function, `run(common_config, model_config)`: the standalone
   build → solve → postprocess sequence. Other run modes call the steps from their own layer:
   `cnems.drivers` (standalone, standalone myopic, RPS feasibility) and the iterators, which share
   `IterativeSequencer.solve_iteration(sequencer)` (`src/cnems/integrator/iterative_sequencer.py`).

### Update packages (inter-model data exchange)

`src/cnems/common/update_package/` holds the frozen, picklable `UpdatePackage` dataclasses
(`update_package.py`, all re-exported from the package `__init__`, so import from
`cnems.common.update_package`) and two ABCs that every model implements in its own
`update_reader.py` / `update_writer.py`:

- `UpdatePackageReader[DataT]` (`reader.py`) — `read(packages, data)` applies inbound packages in
  place to the model's loaded data *before* the model is built. Subclasses implement `apply_package`
  as a `singledispatchmethod` (one `.register` handler per package type; the base case raises
  `NotImplementedError`). pyrefly mis-types this, so the override carries
  `# type: ignore[bad-override]` and each `.register` carries `# type: ignore[no-matching-overload]`.
- `UpdatePackageWriter[ModelT]` (`writer.py`) — `write(model)` builds the outbound packages from a
  solved model.

`ModelSequencer[ModelT, ConfigT, DataT]` requires `reader` / `writer` / `last_status`
properties. Its concrete `get_outbound_updates` calls `writer.write(model)` only when `last_status`
is in `ALLOW_OUTBOUND_UPDATES` (`{BEST, USABLE, PENALTY}`), which the control loop and
monitor also screen results against. `ALLOW_TERMINATION` (`{BEST, USABLE}`) is the separate set
an iterative run may stop on; `PENALTY` (accurate, but leaning on a soft limit) sends updates but
keeps the run going.

#### Region coverage contract (readers, writers, crosswalks)

Regional data crossing between models follows six rules. The authoritative statement is the
*Region Coverage Rules* section of `docs/run_modes/integrated.md`; this is a summary.

1. Each crosswalk file's weights are finite, ≥ 0, and sum to 1 per source region
   (`RegionCrosswalk` construction, once per run).
2. The two files of a pair name the same regions and the same positive-weight links
   (`RegionCrosswalk` construction, once per run).
3. A writer sends exactly its own model's regions (`IntegratedModel.regions`), one value per
   region per year, all known to the crosswalk. Map through
   `RegionCrosswalk.apply(..., model_regions=model.regions)` and send 0.0 rather than omitting a
   region.
4. The sent regions are closed under the crosswalk: every destination region reached draws only
   on regions that were sent (checked inside `apply`).
5. A reader receives exactly its model's regions × years. Every regional handler, pre-build
   (`NGUpdateReader`-style) and built-model (`NGModelUpdateReader`-style), calls
   `check_region_year_keys` before writing anything.
6. A model's update methods (e.g. `NGModel.set_external_demand`, `update_pipeline_trade`) accept
   only keys the model carries: domestic regions it solves, international partners it trades
   with, and years it holds. Check the whole batch first and raise on an unrecognized key; never
   skip it. International partners are not in the crosswalk, so this is their only runtime check,
   and an update naming a region the model doesn't include fails the run.

Every check raises `ValueError`; a package that doesn't line up is an error, never a partial
update or a silent skip. Each model checks only its own side. Region filters work in integrated
runs only when the filtered regions are closed under the crosswalk.

**Any change to these rules must also be made in the *Region Coverage Rules* section of
`docs/run_modes/integrated.md`** (and the *Adding a Package Type* steps there, if affected), and
vice versa, so the two stay in agreement.

### Electricity model structure

- `elec_config.py` — pydantic `ElecConfig` (`region_filter`, switches for `regional_exchange` /
  `capacity_expansion` / `reserve_margin_required` / `spinning_reserve_required` / `ramping_required` /
  `rps_required` / `build_bans`, `expansion_learning_type`, `load_scale_mode`) plus supporting enums.
- `rps.py` (RPS group/requirement resolution, pure functions) and `rps_feasibility.py` (the
  pre-solve RPS report); user docs in `docs/models/electricity_rps.md`.
- `build_bans.py` (regional build ban resolution, a pure function); user docs in
  `docs/models/electricity_policy.md`.
- `model_sets.py` — `ModelSets`: regional, temporal, and technology-based sets, including many sparse
  index sets (e.g. `generation_total_index`, `capacity_builds_index`, `trade_interregional_index`) built
  by crossing raw data against switches. `src/cnems/models/electricity/README.md` is the full
  sets/params/variables/constraints reference (includes the LaTeX formulation of the objective and
  constraints) — read it before modifying model formulation, not just the code.
- `param_data.py` — `ParamData`: loads/shapes parameters. `data_ingestor.py` does the raw CSV reads.
- `update_reader.py` / `update_writer.py` — `ElecUpdateReader` (applies inbound packages to
  `ParamData.param_frames`) and `ElecUpdateWriter` (sends the solved gas burn to the NG model as an
  `NGElectricalDemandPackage`; `gas_demand_by_region` lives here).
- Input CSVs are declared, not hard-coded: `param_sources.toml` / `property_sources.toml` /
  `policy_sources.toml` are parsed by `param_source_loader.py` / `property_source_loader.py` /
  `policy_source_loader.py` into the `PARAM_SOURCES` / `PROPERTY_SOURCES` / `POLICY_SOURCES`
  dicts in `data_ingestor.py`. To add an input file, add a TOML entry (`key`, `filename`, `index_cols`,
  `value_col`, `required`) rather than editing loader code. `index_cols` ordering matters — it drives
  MultiIndex construction and downstream column-order expectations.
- `electricity_model.py` — `PowerModel`: the pyomo formulation (objective + constraints); features are
  conditionally added based on `ElecConfig` switches (e.g. trade constraints only exist if
  `regional_exchange=True`).
- `sequencer.py` — build/solve orchestration described above, plus the linear-learning iteration loop.
- `postprocessor.py` (variable extraction / CSV export), `validators.py` (pyomo domain checks),
  `param_utilities.py` (param reshaping helpers), `utilities.py` (`annual_count` only).
- `cnems.tools.analysis` — `model_diagnostics.py`, `transmission_network.py`, `compare_iterators.py`;
  `cnems.tools.interfaces.viewer` — the Dash output viewer (`pixi run viewer`).
- Input data lives under `input/electricity/`: `properties/` (region/tech set-membership CSVs,
  `CommonConfig.common_data_path`), `parameters/` (regionally/technology-indexed CSVs for costs,
  transmission, supply curves, etc., `ElecConfig.input_path`), and `policy/` (policy tables such as `rps_requirement.csv`,
  `ElecConfig.policy_path`). The shipped `policy/rps_requirement.csv` and
  `properties/rps_group.csv` are the RPS demonstration run by `run_configs/rps_check_config.toml`;
  they are read only when `rps_required` is on. The `policy/regional_build_ban.csv` holds
  the AEO2026 regional build bans, read only when `build_bans` is on.
  `datapackage.json` sits at the top of `input/electricity/`. `input/electricity_light/` mirrors
  this layout.
- Do not alter the formulation of the math model (constraints and objective functions) in electricity
  model code without explicitly asking to do so.

### Temporal/spatial resolution

Representative days/hours (not full 8760h) drive the model's time dimension, configurable via
`temporal_resolution` in `CommonConfig` (`"default"`, `"d6h12"`, `"d4h24"`, or custom crosswalks — see
`src/cnems/integrator/old_README.md` for the temporal mapping crosswalk format). Regions are filtered via
`ElecConfig.region_filter`. Year aggregation lets a run represent multiple actual years with one solved representative year,
weighted accordingly. `CommonConfig.aggregate_years` is a property, true when `summary_years` are
not sequential (an `aggregate_start_year` is then required) or when an `aggregate_start_year` is
supplied (it must precede the first summary year, opening a first block of at least two years).

### Tests

`tests/electric/conftest.py` provides four fixtures: `config_set` (a `(CommonConfig, ElecConfig)` pair
built from `tests/electric/basic_elec_config.toml`, for the few tests that check the shipped data
itself), `learning_config_set` (the single-region linear-learning micro dataset under
`tests/electric/learning/linear_micro_data/`), and the mini model's `mini_data` / `build_mini`
(below).

Learning tests live in the `tests/electric/learning/` subpackage: the shared curve
(`test_learning_curve.py`), the linear helpers plus full runs on the micro dataset
(`test_learning_linear.py`), and the nonlinear objective checks on the mini model
(`test_learning_nonlinear.py`).

For new tests, prefer the CSV-free **mini model** (`tests/electric/mini_model.py`) over the shipped
data, which costs about 3 s per test to load: 2 regions (R1, R2), 2 techs (Gas, Solar), 2 years,
2 rep days x 2 hours, and unit time weights. The base has only Gas capacity and costs, and Solar is
declared with no data. Its `patch_loaders` monkeypatches the raw loaders, so the real `ModelSets` /
`ParamData` / `validate_all` / sequencer run on it. To use it, take the `mini_data` fixture and
augment it with the `MiniModelData` helpers (`add_tech`, `add_capacity`, `add_operating_costs`,
`add_rows`, `drop_rows`, `set_buildable`, `set_load`, `every`), or with the shared augmentations in
`mini_model.py` (`add_solar_expansion`, `add_solar_learning`, `add_gas_ct` for a gas-fired tech,
`add_battery` for storage, and `add_lines` for R1 <-> R2 transmission).
For non-unit time weights, edit `mini_data.cw_temporal['WeightDay']` and/or `['WeightHour']`
before building. Then call the `build_mini(**elec_switches)` factory fixture to get
`(sequencer, model)`; for year aggregation, also pass `summary_years` and `aggregate_start_year`
(e.g. `summary_years=[2031], aggregate_start_year=2030` gives 2031 a year weight of 2). For
`ParamData` alone, or a build plus `IterativeSequencer.solve_iteration` (as in
`test_gas_demand.py`), call `patch_loaders` and `mini_configs` directly (see
`test_update_packages.py`). Not `run`: its postprocessing reads `tech.csv`, which the mini model
lacks.
`tests/electric/test_mini_model.py` has worked examples, including adding storage.

`src/cnems/tools/analysis/model_diagnostics.py` has helpers (`gather_set_data`, `gather_var_data`,
`gather_param_data`, `gather_constraint_data`, `breakdown_obj_elements`, `capacity_inspector`,
`load_inspector`) for inspecting a solved/unsolved `PowerModel` instance — reach for these instead of
writing new inspection code when debugging a test.

`test_basic_run.py` locks in expected objective value / variable count / constraint count for several
feature combinations (baseline, exchange, expansion, ramping, reserve margin) against values captured
from a legacy run; if you intentionally change model formulation, these expected values need updating and
the change should be justified (see the module docstring's caveat that captured values are *assumed*
correct, not verified against an independent source). It holds only these full runs; learning-specific
tests belong under `tests/electric/learning/`.

## Ignore / do not touch

- `old_docs/` — a deliberately preserved reference archive (the BlueSky prototype PDF and its
  images) left over from the deleted Sphinx tree. Not maintained and not slated for update;
  don't cite it as current, and don't propose deleting it.
- `src/cnems/integrator/{unified,gaussseidel}.py` — do not build on these and do not fix breakage in them.
  They import the deleted `cnems.common.config_setup` and no longer import at all.
  (`src/cnems/integrator/utilities.py` is *not* legacy — `select_solver` and `create_temporal_mapping`
  are live dependencies of the electricity path.)
- **Model Runner GUI**: `src/cnems/tools/interfaces/runner/` (`app.py`, `config_gui.py`) — unmaintained;
  don't build on them.

## Creating and editing rules

- For any functions/methods that are updated or created, document them with NumPy-style docstrings.  Be concise,
  expect that the reader is an experienced user of the code.
- Prefer logging to `logging.info` or `logging.debug` rather than `print` for significant events/debug info.
- When writing tests, use pytest structure including fixtures and parametrization.  See
  `tests/electric/test_basic_run.py` for examples.
- Make minimal changes -- do not refactor unrelated code without asking first.
- When editing or adding code, use type hints.  The project is poorly type-hinted and this will help.
- New modules get the standard header docstring (`Created as part of the C-NEMS Project.` plus
  author/contact/date) — copy the form from an existing file such as `param_source_loader.py`.
  When a model assisted in writing the file, credit it on a `Written with:  <model> (<vendor>)`
  line placed between `Written by:` and `Contact:`, e.g. `Written with:  Claude Opus 5 (Anthropic)`.
