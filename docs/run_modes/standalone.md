# Standalone Runs

A standalone run builds, solves, and reports a single model in the current process, with no
other models in the loop. It is the everyday mode for developing and testing a model, and the
mode the test suite exercises.

## The Sequencer

Every model is driven by a *sequencer*: a subclass of `ModelSequencer`
(`src/cnems/common/model_sequencer.py`). It owns the built model and the configs it was
built from, and exposes the same small set of steps for every model:

| Step                   | Purpose                                                                      |
|:-----------------------|:-----------------------------------------------------------------------------|
| `build_model`          | Load inputs, apply any inbound update packages, build the model              |
| `solve_model`          | Solve and report an `IterationStatus` (`BEST`, `USABLE`, `PENALTY`, `ERROR`) |
| `full_postprocess`     | Log diagnostics and write results                                            |
| `get_objective_value`  | Report the solved objective, or `None` for a model without one               |
| `get_outbound_updates` | Package results for other models (used only in integrated runs)              |

The sequencer's one run function, `run`, is the standalone sequence of these steps. Every other
run mode is a control block outside the sequencer that calls the steps itself: the standalone,
[standalone myopic](myopic.md) and RPS feasibility drivers in `src/cnems/drivers/`, and the
iterators in `src/cnems/integrator/`.
Each model's config section, config class and sequencer are listed once, in the model registry
(`REGISTRY` in `src/cnems/models/registry.py`).

A standalone run uses these same steps and simply passes no update packages, so the model is
built from its input files alone. Because both run modes share the same steps, a model that runs
correctly on its own can also run in an integrated run.

## Flow of a Standalone Run

The electricity model is the reference case. `cnems.main` parses the run config with
`parse_config_file`; when its `mode` is `standalone`, it hands off to `run_standalone`
(`src/cnems/drivers/standalone.py`), which claims a scenario output folder and sets up the run
log. It then builds the config of every model in `models_to_run` from the section the registry
names (`[elec_config]` → `ElecConfig`); if any section is missing or invalid, it logs each problem
and fails the run before any model runs. It then calls each model's `run`: `build_model` →
`solve_model` → `full_postprocess`, skipping postprocessing when the solve reports `ERROR`. A
failed solve doesn't stop the other models; once they finish, the CLI exits
non-zero. For the electricity model:

```mermaid
flowchart TD
    A["Parse run config<br/><code>parse_config_file</code> → CommonConfig;<br/><code>build_model_config</code> → ElecConfig"] --> B
    subgraph build ["build_model"]
        B["Build sets<br/><code>ModelSets</code>"] --> C["Load and shape parameters<br/><code>ParamData</code>"]
        C --> D["Apply update packages<br/><code>ElecUpdateReader.read</code> (none when standalone)"]
        D --> E["Validate inputs<br/><code>validate_all</code>"]
        E --> F["Build pyomo model<br/><code>PowerModel</code>"]
    end
    F --> G
    subgraph solve ["solve_model"]
        G["Select solver<br/><code>select_solver</code>"] --> H{"Linear learning?"}
        H -- no --> I["Solve once"]
        H -- yes --> J["Update learning costs → solve<br/>until capacity converges"]
        I --> K["Check termination<br/>→ IterationStatus"]
        J --> K
    end
    K -- ERROR --> X["Stop; no results written"]
    K -- "BEST / USABLE / PENALTY" --> L["<code>full_postprocess</code><br/>log cost components, export variables to CSV"]
```

The natural gas model has the same shape and runs through the same `run_standalone` loop when
`models_to_run` includes `natural_gas` (see `run_configs/basic_ng_config.toml`), with its config
built from the `[natural_gas]` section. `NGSequencer` runs `load_all` → `NGUpdateReader` →
`NGModel` for the build, then a QP solve, then `report` for postprocessing.

For the electricity model, the load steps of `build_model` (sets, parameters, update packages
and validation) are a separate method, `ElectricitySequencer.load_data`, which returns the
`ModelSets` and `ParamData`; `build_model` calls it and then builds the `PowerModel`.

!!! note "What happens with update packages in a standalone run"

    `build_model` still hands the (empty) package list to the model's update reader. The reader
    does nothing in that case, so the model is built from its input files alone. The sequencer
    never calls `get_outbound_updates` in a standalone run.

## Exit Codes

| Code | Outcome |
|:-----|:--------|
| 0 | Standalone `BEST`/`USABLE`, myopic with every accepted window `BEST`/`USABLE`, coupled `CONVERGED`, or `rps_feasibility` |
| 1 | Solve `ERROR`, a myopic window that fails and cannot be reverted, or coupled `RunStatus.ERROR` |
| 2 | Coupled `ITERATION_LIMIT` or `UNKNOWN` |
| 3 | Standalone `PENALTY`, or a myopic run that accepted a `PENALTY` window (results still written) |

Across multiple models or default configs, the most severe code wins (`1, 2, 3, 0`).

## RPS Feasibility Runs

`mode = "rps_feasibility"` is a standalone run that stops before the build. Its driver,
`run_rps_feasibility` (`src/cnems/drivers/rps_feasibility.py`), sets up the scenario folder and run log as a standalone run does, then runs `ElectricitySequencer.load_data`
with validation non-strict, writes `rps_feasibility.txt` to the scenario folder, and exits. No
model is built or solved. It needs `electricity` in `models_to_run` and `rps_required = true`;
other models are skipped. See
[The Feasibility Report](../models/electricity_rps.md#the-feasibility-report) for what it reports,
and `../../run_configs/rps_check_config.toml` for a sample config.
