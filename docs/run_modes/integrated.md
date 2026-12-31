# Integrated Runs

An integrated run solves several models repeatedly, passing results between them after each
round, so that each model's inputs reflect the other models' latest solutions: gas prices in the
electricity model, electricity-sector gas burn in the natural gas model, and so on. The main
integrated driver is `JacobiIterator` in `src/cnems/integrator/jacobi/jacobi_iterator.py`, a
subclass of the `IterativeSequencer` base class (`../../src/cnems/integrator/iterative_sequencer.py`); an
experimental Gauss-Seidel driver is described [below](#gauss-seidel-iteration-experimental). The first runs through `cnems.main` with a config whose `[common]` mode is `"integrated jacobi"`:

```sh
pixi shell
python -m cnems run_configs/jacobi_large.toml
pixi run jacobi      # runs run_configs/jacobi_small.toml, a reduced run
```

The run config holds a `[common]` section plus one section per participating model
(`[elec_config]`, `[natural_gas]`, `[magic_hsm]`, and optionally `[magic_config]`). The
`[common]` `models_to_run` list selects the models; `all` selects every model except the test
models MAGIC and MAGIC_HSM, which run only when named (for example `['all', 'magic_hsm']`).

See [Exit Codes](standalone.md#exit-codes) for CLI exit codes.

### Iterator Settings

The iterator's own settings live in `src/cnems/integrator/jacobi/jacobi_config.toml`, beside the
iterator, and are validated by `JacobiConfig` (`jacobi_config.py`) when a `JacobiIterator` is
created. Every key is required, and an unknown key is an error:

| Key                      | Meaning                                                                    |
|:-------------------------|:---------------------------------------------------------------------------|
| `iteration_limit`        | The most iterations to run                                                 |
| `epsilon`                | Convergence tolerance, a ratio in (0, 1]: the largest relative objective change that counts as stable |
| `convergence_iterations` | How many consecutive stable iterations end the run                         |
| `monitor_delta_mode`     | How the monitor shows objective changes: `absolute`/`percent`              |
| `exchanges`              | The update packages the models exchange, by package class name             |

### Exchanges and Region Crosswalks

`exchanges` is the standard set of update packages a run may carry, named by class
(`PACKAGE_TYPES` in `src/cnems/common/update_package/update_package.py`). At the start of a run,
`ExchangeSpec.build` keeps each package whose sender and receivers are all selected. The rest
are left out, and one warning names them. It also loads the region crosswalks between the
selected models (`CrosswalkSet` in `src/cnems/integrator/region_crosswalk.py`), checking each pair's
two files once: weights finite, non-negative and summing to 1 per source region, and the same
links both ways.

The spec is handed to each model's sequencer at construction: in its worker process for Jacobi,
in the control process for Gauss-Seidel. Each writer builds only its model's share of the exchanges, so a
standalone run, or a model with nothing to send, writes nothing.

Region filters are allowed only when the filtered regions are closed under the crosswalk: every
region one model reaches must draw solely on regions the other model carries. For example,
electricity region `7` with gas region `new_england` is closed. A partial pairing fails on the
first exchange.

#### Region Coverage Rules

Any data that crosses between two models' regions follows these rules. Rules 1 and 2 are checked
once per run, when the crosswalk is built. Rules 3 to 6 are checked on every exchange, against the
built models. Each model checks only its own side, so no step needs to know both models' regions.

| # | Rule | Checked in | Builders' obligation |
|:--|:-----|:-----------|:---------------------|
| 1 | Each file's weights are finite and ≥ 0, and each source region's weights sum to 1 | `RegionCrosswalk` construction | Crosswalk files: supply one file per direction, each normalized over its own source regions |
| 2 | The two files name the same regions and the same positive-weight links | `RegionCrosswalk` construction | Crosswalk files: a link is in both files or in neither |
| 3 | The values sent are exactly the sending model's regions (`IntegratedModel.regions`), with one value per region for each year sent, and every region known to the crosswalk. The years are taken from the values; rule 5 checks them against the receiver | `RegionCrosswalk.apply`, called by the writer | Writer: map through `apply(..., model_regions=model.regions)`; send 0.0 rather than leaving a region out |
| 4 | The sent regions are closed: every destination region they reach draws only on regions that were sent | `RegionCrosswalk.apply`, called by the writer | Writer: nothing beyond rule 3; `apply` checks it |
| 5 | The `(region, year)` entries received are exactly the receiving model's regions × years | The reader's handler, via `check_region_year_keys` | Reader: call `check_region_year_keys` before writing anything, in both the pre-build and built-model handlers |
| 6 | Every key an update names is carried by the receiving model: a domestic region it solves, an international partner it trades with, and a year it holds | The model's update methods (e.g. `set_external_demand`, `update_pipeline_trade`) | Model: check the whole batch before writing anything, and raise on an unrecognized key rather than skipping it |

Every check raises `ValueError` rather than warning: a package that doesn't line up is an error,
never a partial update. Rules 3 to 5 together prove that the regions both models carry are closed
under the crosswalk. With no region filters, that means full coverage.

!!! warning "Updates for regions a model doesn't include fail the run"
    An update naming a region the receiving model doesn't include stops the run with a
    `ValueError`: during the build on the pre-build path, or at the update on the built-model path.
    This holds for domestic regions dropped by a region filter and for international partners
    missing from the model's region file. International partners are not in the crosswalk, so
    rules 3 to 5 don't cover them, and rule 6 is their only runtime check. Before sending trade
    data, make sure the receiving model's region file names every partner the data uses.

## Jacobi Iteration

`jacobi_iterator.py` couples the models with **Jacobi-style** iteration. Every selected model
solves in the same iteration, in parallel. The *circuit* is the selected models in a fixed order,
which sets the order packages are routed and applied in, so results are deterministic. By default
it is alphabetical by `ModelType` key (`DEFAULT_CIRCUIT`: electricity, magic, magic HSM, natural
gas); `JacobiIterator.run(..., circuit=...)` overrides it. Each model
sees only the results the others sent at the end of the *previous* iteration. (In a Gauss-Seidel
scheme, by contrast, the models would solve one after another, and each would see results from
the models ahead of it in the same iteration.) Jacobi iteration lets the models run
side by side, at the cost of results that take one iteration to reach the other models.

```mermaid
flowchart TD
    S["Parse run config<br/>set up control-loop logging and one <code>ModelWorker</code> per model"] --> B
    B["Build each model once, in parallel<br/>(<code>build_step</code>, no packages)"] --> I
    I["Iteration k<br/>submit <code>update_step</code> to each worker,<br/>with the packages routed to it"] --> P
    subgraph P ["In parallel: one worker process per model"]
        direction LR
        E["Electricity<br/>update + <code>solve_iteration</code>"]
        N["Natural gas<br/>update + <code>solve_iteration</code>"]
        M["Magic<br/>update + <code>solve_iteration</code>"]
        H["Magic HSM<br/>update + <code>solve_iteration</code>"]
    end
    P --> R["Collect <code>IterationResult</code>s<br/>status, objective, outbound packages"]
    R --> V["Record objectives<br/>print the monitor block"]
    V --> U["<code>route_updates</code><br/>bin packages by receiver"]
    U --> C{"Terminating<br/>condition met?"}
    C -- no --> I
    C -- yes --> W["Each worker writes its model's results<br/>(<code>full_postprocess</code>, skipped after a failed solve)"]
    W --> Z["Return the run status<br/>and iteration results"]
```

Each model runs in its own worker process for the whole run, a `ModelWorker`
(`src/cnems/integrator/model_worker.py`). The iterator looks the model's sequencer class up in the
model registry (`REGISTRY` in `src/cnems/models/registry.py`) and passes it to the worker, which
creates the sequencer when it starts and holds it between iterations; only configs, packages and results cross between processes. Before the first
iteration, each worker builds its model once from its input files (`build_step`, no packages).
Within one iteration, each worker runs `update_step` on its sequencer:

1. `update_model(update_packages)`: apply the packages routed to the model (see
   [Inter-model Communication](#inter-model-communication)) to the built model.
2. `solve_model()`: returns the model's `IterationStatus`.
3. `get_objective_value()` and `get_outbound_updates()`: returned to the control process as an
   `IterationResult`.

Steps 2 and 3 are `IterativeSequencer.solve_iteration(sequencer)`, the step every iteration
scheme shares.

`update_model` receives the full current set of packages for the model, each sender's latest
accepted packages, not the change since the last call. It must leave the model as a build with
those packages would: either update in place, writing values rather than increments so a
resent package changes nothing, or rebuild from the configs the sequencer kept. Each sequencer
picks; the loop treats every model alike.

Things to know about the current loop:

- **Iteration 1 starts with no packages**, so every model begins from its input files alone.
- **Models are built once.** Each iteration updates the held model in place:  electricity writes
  the fuel cost change implied by the gas price to `ng_fuel_adj`, the gas model writes the gas
  burn to its owned demand cells, and MAGIC advances its sequence number. Each sequencer keeps
  its solver between solves.
- **Each model logs to its own file.** Like a standalone run, the control process claims a fresh
  `<output_path>/<scenario_name>` folder, suffixed `_1`, `_2`, ... if it is taken, so a rerun never
  mixes with an earlier run's logs. Each model's worker writes a per-model log there
  (`electricity.log`, ...), and the control process writes `MAIN.log` and prints the iteration
  monitor to the console.
- **Results are written once, at the end.** After the last iteration, converged or not, each
  worker calls its model's `full_postprocess` on the model it holds, all in parallel. A model
  whose last solve failed writes nothing, and `MAIN.log` says so. Electricity writes to
  `<scenario folder>/electricity/` and natural gas to `<scenario folder>/natural_gas/`; MAGIC and
  MAGIC_HSM write no result files. The scenario folder also holds `MAIN.log` and the per-model
  logs (`electricity.log`, `natural_gas.log`, plus `magic.log` or `magic_hsm.log` when MAGIC or
  MAGIC_HSM runs).
- **The run ends** when every model with an objective has changed by less than `epsilon`,
  relative to its previous objective, for `convergence_iterations` consecutive iterations, or when
  `iteration_limit` is reached (`ConvergenceTracker` in `src/cnems/integrator/convergence.py`). The relative
  change makes the test independent of each model's objective scale. Models without an objective
  (MAGIC, MAGIC_HSM) are left out. A model whose status is outside `ALLOW_TERMINATION` (`BEST`,
  `USABLE`) holds the run open: a failed solve, or a `PENALTY` solve, whose results are accurate
  but lean on a soft limit such as unmet demand. No objective plot is drawn, since
  `PLOT_OBJECTIVES` is `False` in `src/cnems/main.py`.

!!! warning "Region filters in integrated runs"

    Filter the coupled models only to sets of regions that cover each other exactly, such as
    electricity `7` with gas `new_england`. Any other filter fails the region coverage rules on the
    first exchange (see [Region Coverage Rules](#region-coverage-rules)). With the shipped
    crosswalk the only such sets are that pair, everything else, and both together. On its own,
    New England loses its pipeline supply, and its production and LNG imports fall well short of
    its demand, so it solves only with unserved demand. That makes it a test of the mechanics
    rather than a model run.

## Gauss-Seidel Iteration (experimental)

`GaussSeidelIterator` in `src/cnems/integrator/gauss_seidel/gs_iterator.py` is a second
`IterativeSequencer`. It runs any two or more of electricity, natural gas and Magic HSM, through
`cnems.main` with `[common]` mode `"integrated gs"`:

```sh
pixi shell
python -m cnems run_configs/gs_compare.toml
pixi run gs            # the same
pixi run gs-compare    # Jacobi and Gauss-Seidel on that config, side by side
```

It differs from the Jacobi iterator in the order the models run, not in what they exchange:

- The models solve in turn, in the control process, Magic HSM, then electricity, then gas
  (`GS_CIRCUIT`), so gas sees that iteration's capacity and burn. As in Jacobi, `GaussSeidelIterator.run(...,
  circuit=...)` overrides the circuit, and can place other models.
- As in Jacobi, the models are built once and held. Each iteration applies the inbound packages
  to the built models with `update_model` and re-solves them with
  `IterativeSequencer.solve_iteration`, and each model keeps its solver between solves. Magic HSM
  has no solver; an update sets its held hub price.
- Region coverage is checked by the writers and readers, as for Jacobi (see *Exchanges and
  Region Crosswalks*). A run whose regions are not closed under the crosswalk fails on the first
  exchange.
- As in Jacobi, result files are written at the end for each model whose last solve did not fail.

Packages, the crosswalk, routing (`route_updates`), the stopping rule (`ConvergenceTracker`) and
the monitor are the Jacobi iterator's. The rest of the per-iteration bookkeeping (the resend rule,
logging, the monitor display and the final status) is in `../../src/cnems/integrator/bookeeping_utilities.py`, which
both iterators call. The number in brackets on each monitor arrow is how many
entries the package carries, for example `[18]` for 9 gas regions by 2 years. Under each
iteration's block, the Gauss-Seidel iterator adds a line with the values behind them: the total
burn and the mean gas price by year, and with Magic HSM its national capacity and the hub price by
year. The settings are in `src/cnems/integrator/gauss_seidel/gs_config.toml`: the same stopping keys as
Jacobi's, `monitor_delta_mode`, and `exchanges`.

`python -m cnems.tools.analysis.compare_iterators <config>` runs both iterators on one config at the
same settings, and writes a side-by-side table to the output folder.

## Magic HSM and Natural Gas

[Magic HSM](../models/magic_hsm.md), a test model, couples to C-NGMM with one package each way:

- Magic HSM sends gas production capacity by gas region and summary year
  (`HSMSupplyCapacityPackage`). C-NGMM sets its supply anchor Q0 to it, keeps its price anchor
  P0, and rebuilds its supply curve.
- C-NGMM sends the price of West South Central, the region that holds Henry Hub, by summary year
  (`NGHubPricePackage`). Magic HSM's capacity follows it.

Both iterators run the pair, with or without electricity:

```sh
pixi shell
python -m cnems run_configs/gs_magic_hsm_ng.toml        # Magic HSM and gas, Gauss-Seidel
python -m cnems run_configs/jacobi_magic_hsm_ng.toml    # Magic HSM and gas, Jacobi
python -m cnems run_configs/gs_magic_hsm_elec_ng.toml   # gs_compare.toml plus Magic HSM
```

Magic HSM has no objective, so a run of the pair stops on C-NGMM's. Before any build,
`check_model_configs` refuses a run of the pair with:

- a `[natural_gas] region_filter`: Magic HSM sends every domestic gas region;
- a `[magic_hsm] ng_input_path` other than `[natural_gas] input_path`;
- a `[magic_hsm] reference_dollar_year` other than `PRICE_DOLLAR_YEAR` in
  `src/cnems/models/natural_gas/constants.py`.

## Myopic Integrated Runs (future work)

Integrated runs are perfect-foresight only for now: each model solves all of its summary years at
once. A multi-model myopic run, with the models stepping through the horizon window by window and
exchanging packages within each window, is future work. It will need a driver in
`cnems.integrator` and a rule for cross-model reversion: whether one model's failed window should
revert the others, or hold them until it catches up. Today a single model can run myopically on
its own; see [Myopic Runs](myopic.md).

## Inter-model Communication

Models never read each other's variables directly. Instead, all data passing between models is
carried in **update packages**, defined in `src/cnems/common/update_package/`. An update package is a
small, frozen, picklable dataclass. It names its `receivers` (one or more `ModelType`s, or
`ModelType.ALL`), gives a short `label` and a `size` for the monitor, and carries a payload. The
payload is usually a `(region, year)`-indexed frame already mapped onto the receiver's regions.

Each package travels the same route:

```mermaid
flowchart LR
    A["Sender's solved model"] --> B["<code>UpdatePackageWriter.write</code><br/>extract, crosswalk regions,<br/>build packages"]
    B --> C["<code>IterationResult</code><br/>(only if last_status is in<br/>ALLOW_OUTBOUND_UPDATES)"]
    C --> D["<code>route_updates</code><br/>bin by receiver"]
    D --> E["<code>UpdatePackageReader.read</code><br/>dispatch on package type,<br/>modify loaded data"]
    E --> F["Receiver's next build"]
```

- **Writing.** Each model has an `UpdatePackageWriter` (`update_writer.py`) that turns its solved
  model into outbound packages. The sequencer only calls it after a usable solve: one whose
  status is in `ALLOW_OUTBOUND_UPDATES` (`BEST`, `USABLE`, or `PENALTY`). After a failed
  solve, the model sends nothing new; the control loop resends that model's last accepted packages
  instead (`accept_packages` in `bookeeping_utilities.py`, which both iterators use), so its receivers keep seeing its last good solution. Only a model that has never
  solved usably leaves its receivers on their loaded values.
- **Routing.** `route_updates` (`src/cnems/common/update_package/routing.py`) delivers every package to
  each receiver in the circuit. Each receiver gets its packages grouped by sender, senders in
  circuit order, so the order they are applied in is fixed. A receiver outside the circuit gets
  nothing, and a warning is logged.
- **Reading.** Each model has an `UpdatePackageReader` (`update_reader.py`) that applies inbound
  packages to the model's loaded data *before* the model is built. It picks a handler by package
  type; a type with no registered handler raises an error. Handlers update individual parameters
  in place, replacing or scaling the matching entries, and log warnings about large changes. A
  regional package must cover exactly the receiver's regions and years (rule 5 above).

The packages exchanged today:

| Label            | Package                     | Sender → Receiver | Effect on the receiver                                                             |
|:-----------------|:----------------------------|:------------------|:-----------------------------------------------------------------------------------|
| NG Demand        | `NGElectricalDemandPackage` | Electricity → NG  | Replaces `electric_power` sector gas demand; that sector's growth projection is switched off |
| NG Prices        | `NGPricePackage`            | NG → Electricity  | Scales the supply price of gas-linked techs with the regional gas price             |
| HSM Capacity     | `HSMSupplyCapacityPackage`  | Magic HSM → NG    | Sets Q0 by gas region and year; the supply curve is rebuilt                         |
| Hub Price        | `NGHubPricePackage`         | NG → Magic HSM    | Sets the hub price that Magic HSM's capacity follows                                |
| NG Demand Scaler | `NGDemandScaler`            | Magic → NG        | Mock: scales the gas demand of every sector no other model supplies                |

`ElectricityPriceScaler` (Magic → Electricity, a mock that scales the supply prices of named
techs) is not in the standard exchanges: it scales `generation_cost`, which is fixed once the
model is built, so only a build can apply it.

### Watching the Exchange

After each iteration, `jacobi_iterator.py` prints a text monitor laid out like a sequence diagram
(`src/cnems/integrator/iteration_monitor.py`). Each model has a vertical lifeline, and the first
column is the iteration number. The monitor shows each model's objective, then one horizontal
arrow per package delivered. Each arrow leaves the sender's lifeline at a `+`, arrives at the
receiver's with an arrowhead, and is labelled with the package label and its entry count.

<figure markdown>

```text
            +-------------+           +-------------+              +-------+
  it        | Electricity |           | Natural Gas |              | Magic |
            +-------------+           +-------------+              +-------+
                   |                         |                         |
   1  (start 215,673,119,444.47)(start -467,269,438,762.62)          (N/C)
                   |                         |                         |
                   +---- NG Demand [72] ---->|                         |
                   |                         |                         |
                   |<--- NG Prices [250] ----+                         |
                   |                         |                         |
                   |<------------- Elec Price Scaler [2] --------------+
                   |                         |                         |
                   |                         |< NG Demand Scaler [1] --+
```

<figcaption>Iteration 1 of an integrated run. <code>(start …)</code> is a model's first
objective value; later iterations show the change, e.g. <code>(+95,235,030,069.40)</code>.
<code>(N/C)</code> marks a model with no objective. <code>[n]</code> is the number of entries a
package carries.</figcaption>
</figure>

The console version is coloured by `src/cnems/integrator/monitor_style.toml`, and an uncoloured copy is
written to the `MAIN` log.

### Adding a Package Type

1. Define the dataclass in `src/cnems/common/update_package/update_package.py`, with validation in
   `__post_init__`, and give it a `sender` class attribute.
2. Decorate it with `@register_package`, which adds it to `PACKAGE_TYPES`.
3. Add a builder for it to the sending model's writer (`builders`). If the payload is regional,
   map it with `RegionCrosswalk.apply` (rules 3 and 4).
4. Register a handler for it on the receiving model's readers, both pre-build and built-model. If
   the payload is regional, call `check_region_year_keys` first (rule 5). The model method the
   handler calls must reject unrecognized keys rather than skip them (rule 6).
5. Name it in `exchanges` in the iterator configs that should carry it.

Routing needs no changes, because it goes by each package's `receivers`.

### Adding a Model Pair to the Crosswalk

1. Add the two files, one normalized over each model's regions, to
   `src/cnems/integrator/data/region_crosswalk/`, or alongside them.
2. Register the pair in `REGION_CROSSWALKS`, and each model's region-id column in `REGION_COLUMN`
   (`src/cnems/integrator/region_crosswalk.py`).
3. Implement `IntegratedModel.regions` on each model.

The files must pass rules 1 and 2. `CrosswalkSet.for_models` loads the pair whenever both models
run.

### Testing the Iterators

Both loops are tested on the *magic network* (`tests/integrator/magic_network.py`): two or three
one-equation models that exchange scalars, need no input files, and converge to an answer known in
advance. A test can script any model's solve to fail, end in `PENALTY`, or raise. The models share
one sequencer base class. Their `ModelType` names (`MAGIC_DEMAND`, `MAGIC_PRICE`, `MAGIC_SUPPLY`)
are registered only while a test runs, so a run config that selects one is rejected.
