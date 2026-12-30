# Myopic Runs

A standalone run solves every summary year in one optimization, with *perfect foresight*: a
decision in 2025 is made knowing the costs, loads and policies of 2050. A **myopic** run solves
the same years a few at a time, in a sequence of overlapping or abutting **windows**. Each window
sees only its own years. Once a window is solved, the decisions it made in the years it commits to
(capacity builds and retirements, for example) become fixed history for the windows after it.

A myopic run models planners with limited foresight, so it shows how a plan changes when the
future can't be seen. In general a myopic plan costs more than the perfect-foresight plan for the
same data, and the gap between them is one of the things a myopic run is for. Each solve is
also smaller than the full-horizon solve.

This page describes the run mode in general. What carries between windows, and what a window
loads, is up to each model. Those details are on the model's own *Myopic Runs* page.

| Model       | Myopic runs                                     |
|:------------|:------------------------------------------------|
| Electricity | Supported: see [Myopic Runs](../models/electricity_myopic.md) |
| Natural Gas | Supported: see [Myopic Runs](../models/natural_gas.md#myopic-runs) |


Myopic runs are standalone only: each model runs on its own, with no update packages exchanged.
Running several models myopically together is
[future work](integrated.md#myopic-integrated-runs-future-work).

!!! note "Myopic runs save their results to the database"

    The myopic run mode is the first to save its results to the results database
    (`database_path`); the other run modes will follow. A myopic run writes every core output
    variable, each year from the last window that solved it, and one `objective_results` row
    holding the run's worst window status. That row's objective is empty. Each window's
    status, objective and solve time are logged in `run.log` in the scenario folder. A myopic run
    doesn't export result CSVs, so the results viewer can't show it yet.

## Running a Myopic Run

Set the run mode to `"standalone myopic"` and add a `[common.myopic]` table to the run config:

```toml
[common]
mode = "standalone myopic"
models_to_run = ['electricity']
aggregate_start_year = 2023
summary_years = [2025, 2030, 2035, 2040]
database_path = "cnems_db.sqlite"  # results database; the default, under output_path
# ... the rest of [common] as for a standalone run

[common.myopic]
view = 2                       # summary years optimized in each window
step = 1                       # summary years advanced between windows
unmet_load_reversion = false   # whether a solve that leans on unmet load is reverted
```

Then run it like any other config:

```sh
pixi shell
cnems <config.toml>
```

where `<config.toml>` is your run config.

| Key                    | Type   | Meaning                                                                         |
|:-----------------------|:-------|:--------------------------------------------------------------------------------|
| `view`                 | `int`  | Summary years optimized in each window, its base year included; at least 1     |
| `step`                 | `int`  | Summary years advanced from one window to the next; at least 1 and at most `view` |
| `unmet_load_reversion` | `bool` | Whether a `PENALTY` solve is reverted like a failed one (see [Reversion](#reversion)); `false` by default |

Before any model runs, the run fails with an error if:

- the mode is `"standalone myopic"` but there is no `[common.myopic]` table;
- there are fewer than two `summary_years`;
- `step` exceeds `view`, or the table holds an unknown key;
- a model in `models_to_run` doesn't support myopic runs;
- a model rejects one of its own settings for a myopic run.

!!! warning "`view` and `step` count summary years, not calendar years"

    With `summary_years = [2025, 2030, 2035, 2040]`, `view = 2` sees ten calendar years (2026–2035
    in the second window), not two. With unevenly spaced summary years, windows of the same `view`
    span different numbers of calendar years.

!!! warning "A `[common.myopic]` table in any other mode is ignored"

    The table is read in every mode but used only by `"standalone myopic"`. A config that keeps
    `mode = "standalone"` and adds the table runs with perfect foresight and doesn't warn.

## Windows

The **analysis years** of a myopic run are its `summary_years`. Each window is a `MyopicIndex`
(`src/cnems/common/myopics/myopic_index.py`), which names four years:

| Year          | Meaning                                                                         |
|:--------------|:--------------------------------------------------------------------------------|
| Base year     | The first analysis year the window optimizes                                    |
| Last year     | The last analysis year the window optimizes; the window holds every analysis year from base through last |
| Step year     | The base year of the next window; none for the last window                      |
| Status year   | The analysis year just before the base year: the last year of fixed history; none for the first window |

`MyopicIndexer` builds the forward sequence: a window starts at every `step`-th analysis year, and
each runs `view` years or to the end of the horizon, whichever comes first. So the closing windows
shrink. For `summary_years = [2025, 2030, 2035, 2040, 2045, 2050]`:

| `view`, `step` | Windows                                                                     |
|:---------------|:----------------------------------------------------------------------------|
| 1, 1           | 2025 · 2030 · 2035 · 2040 · 2045 · 2050                                     |
| 2, 1           | 2025–2030 · 2030–2035 · 2035–2040 · 2040–2045 · 2045–2050 · 2050            |
| 3, 2           | 2025–2035 · 2035–2045 · 2045–2050                                           |
| 3, 3           | 2025–2035 · 2040–2050                                                       |

With `step < view` the windows overlap. A window commits only the years before the next window's
base year. The rest of its years are provisional, and the next window solves them again with its
own foresight. The last window commits all its years.

!!! tip "One window is a perfect-foresight run"

    With `view` and `step` both equal to the number of summary years, the run is a single window
    over every year, and its objective is the same as a standalone run's on the same config. This
    is a quick check that a model's myopic path is wired correctly.

## How a Run Proceeds

`StandaloneMyopicDriver` (`src/cnems/drivers/standalone_myopic.py`) runs each model in turn.
It queues the model's windows and works through the queue:

```mermaid
flowchart TD
    Q["Queue the windows<br/><code>MyopicIndexer</code>"] --> P{"Window left?"}
    P -- no --> Z["<code>postprocess_myopic_run</code>"]
    P -- yes --> R["Rewind the ledger<br/>drop years ≥ the base year"]
    R --> L["Load the window's data<br/>with the ledger's history applied<br/><code>load_window</code>"]
    L --> B["Build and solve<br/><code>build_from_data</code>, <code>solve_model</code>"]
    B --> S{"<code>needs_reversion</code>?"}
    S -- yes --> V{"Base year is the<br/>first analysis year?"}
    V -- no --> W["Widen the window back one year<br/>and put it at the front of the queue"]
    W --> P
    V -- yes --> X["Stop the run<br/><code>RuntimeError</code>"]
    S -- no --> C["Record the window's decisions in the ledger<br/><code>record_window</code>"]
    C --> P
```

### The Ledger

Each model's sequencer holds a `MyopicLedger` (`src/cnems/common/myopics/myopic_ledger.py`), the
record of its accepted windows. Each accepted window writes its results as rows of the
results-database tables the model names (every core output variable, and for natural gas the
regional prices), keyed by
scenario and analysis year, so the record can be cut at any year. Only decisions with a
year-over-year effect carry into later windows: for electricity, capacity built or retired.
Dispatch in a given hour is recorded but doesn't carry. Natural gas carries nothing, since no
part of that model links one year to the next.

For electricity, the capacity built less the capacity retired in earlier windows is added to the
existing capacity of the input data. The model can't retire existing capacity that the input data
retires later in the run, even after the window's last year, so nothing is retired twice and the
sum is never negative. A window therefore knows of planned retirements beyond its view, but only
through that limit. See *Capacity Expansion* in the
[electricity model page](../models/electricity.md).

The ledger follows one rule: before each window, drop every year at or after the window's base
year. What is left is fixed history, and the model applies it when it loads the window. That one
rule covers all three ways a window can start:

- **Stepping forward:** the previous window's years from the new base year on are provisional, so
  they are dropped and solved again.
- **Overlapping windows** (`step < view`): the same thing, with more years dropped.
- **Reversion:** the widened window starts earlier, so the years it now covers are dropped too.

The ledger lives in the results database at `CommonConfig.database_path` (by default
`cnems_db.sqlite` under `output_path`; a relative path resolves there, an absolute one is kept).
A run that reuses a scenario name first deletes everything the database holds under that name,
every model's results included, so the name always holds the latest run. The output folder is
not reused: a repeated name gets a suffixed folder (`<scenario>_1`, ...), as in other run
modes.

### Reversion

A window that fails is solved again over a wider window rather than skipped. Each model's
sequencer decides when, in `needs_reversion`:

- `ERROR`: always reverted.
- `PENALTY` (a solve that met its constraints only by leaning on a penalty, such as unmet load):
  reverted if `unmet_load_reversion` is true, otherwise accepted.
- `BEST`, `USABLE`: accepted.

Reverting moves the window's base year back one analysis year and keeps its last year, so the
window is one analysis year wider, and the decisions of the year it takes back are made again.
The widened window goes to the front of the queue. Once it is accepted, the run carries on with the
window that was queued next. A window that fails again is widened again. A window that fails with
its base year at the first analysis year can't be widened, and the run stops with a
`RuntimeError`.

!!! warning "`unmet_load_reversion = true` can fail a run that would otherwise finish"

    Reversion helps when earlier decisions caused the shortfall, for example when an earlier window
    retired capacity that a later year needs. It can't help when no plan can serve the load, for
    example when the shortfall is in the first window or is built into the input data. The run
    then reverts one analysis year at a time back to the first year, solving a larger window each
    time, and stops with a `RuntimeError`. Leave it off unless unmet load in a later window should
    be treated as a planning failure.

### Costs Across Windows

Every window discounts its costs to the run's `discount_base_year` (the first calendar year
represented) and counts loan payments on its builds through the run's `horizon_end_year` (the last
summary year). The window's own first and last years don't change either. So window objectives
share one basis, and a build late in a window is not costed as if the run ended with the window.

## The Status Viewer

As each step of a window starts, the driver prints a row to the console. There is one row per
step and one column per analysis year, and rows scroll rather than overwrite. Below is a run with
`view = 3`, `step = 1` in which the window based at 2040 fails once and is reverted:

```text
                  Myopic Iteration Status

        2030    2035    2040    2045    2050    2055

ELEC    LOAD    LOAD    LOAD
ELEC    SOLV    SOLV    SOLV
ELEC    RCRD    RCRD    RCRD
ELEC            RWND    RWND
ELEC            LOAD    LOAD    LOAD
ELEC            UPDT    UPDT    UPDT
ELEC            SOLV    SOLV    SOLV
ELEC            RCRD    RCRD    RCRD
ELEC                    RWND    RWND
ELEC                    LOAD    LOAD    LOAD
ELEC                    UPDT    UPDT    UPDT
ELEC                    SOLV    SOLV    SOLV
ELEC                    Failed Solve:  Reverting
ELEC            RWND
ELEC            LOAD    LOAD    LOAD    LOAD
ELEC            UPDT    UPDT    UPDT    UPDT
ELEC            SOLV    SOLV    SOLV    SOLV
ELEC            RCRD    RCRD    RCRD    RCRD
ELEC                            RWND    RWND
...
```

| Code   | Step                                                                                   |
|:-------|:---------------------------------------------------------------------------------------|
| `RWND` | Ledger rewound; the cells are the years actually dropped                               |
| `LOAD` | Window data loading                                                                    |
| `UPDT` | The window follows an accepted one; the ledger's history is applied as its data loads  |
| `SOLV` | Window built and solving                                                               |
| `RCRD` | Window accepted; its decisions are recorded in the ledger                              |

A message across the row, starting at the window's base year, reports a reverted or `PENALTY`
window:

| Message                                               | Meaning                                       |
|:------------------------------------------------------|:----------------------------------------------|
| `Failed Solve:  Reverting`                            | `ERROR`; the window is widened and solved again |
| `Solved in PENALTY status:  Reverting (config option)` | `PENALTY` with `unmet_load_reversion = true`  |
| `Solved in PENALTY status:  Continuing (config option)` | `PENALTY` with `unmet_load_reversion = false`; the window is accepted |
| `Failed Solve:  Unable to revert (backstopped)`       | A window based at the first analysis year was rejected; the run stops |

The last message is shown for a `PENALTY` window that can't be reverted, as well as for a failed
one. `run.log` in the scenario folder has the full record, solver output included.

## Current Limits

- **Results in the database only.** See the note at the top of this page.
- **Standalone only.** Models don't exchange update packages in a myopic run, and a myopic run
  with several models in `models_to_run` runs each one on its own.
- **Every window reloads its inputs.** Each window reads the model's input files again, cut to
  its own years, which adds load time per window: about 3 s for the electricity model on the
  shipped data.
