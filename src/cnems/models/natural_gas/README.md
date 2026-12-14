# C-NGMM

C-NGMM is a natural gas market model in Python and Pyomo, patterned on the formulation of EIA's
Natural Gas Market Module (NGMM) in the National Energy Modeling System.

Throughout this document and the code, **C-NGMM** names this model and **NGMM** names EIA's
module in NEMS. Equation numbers of the form "NGMM Eq 7" cite the source documentation,
*The Natural Gas Market Module of the National Energy Modeling System*, AEO2025, July 2025.

C-NGMM clears a multi-regional gas market over production,
interregional pipeline flow, storage, and LNG trade against sectoral demand, and produces
regional prices as the duals of the market-balance constraint. It runs standalone or couples to
an electricity model.

## Quick start

The environment is managed with pixi; dependencies are declared in `pyproject.toml`.

```bash
pixi install
pixi run ng          # full run: 9 regions, 6 years
pixi run cnems run_configs/qshift_ng_config.toml  # endogenous production capacity
pixi run cnems run_configs/linear_expansion_ng_config.toml  # fixed Q0 and dispatchable new supply
pixi run test # coupling tests
```

Select a formulation with `capacity_formulation` under `[natural_gas]`, or override it for
one run. The linear scenario has prices for both expansion versions and matches the fixed-Q0
discounting to theirs. These commands run the same inputs through different formulations.

```bash
pixi run ng run_configs/linear_expansion_ng_config.toml --formulation fixed_q0 --solver highs
pixi run ng run_configs/linear_expansion_ng_config.toml --formulation linear --solver highs
pixi run ng run_configs/linear_expansion_ng_config.toml --formulation qshift --solver ipopt
```

`python -m cnems.models.natural_gas.ng_model` accepts the same flags as `pixi run ng`.
Both default to `run_configs/basic_ng_config.toml`. When a run supplies `--formulation`,
the output directory name includes the selected mode. The run log records build and solve
times separately.

| Setting | Key |
|---|---|
| years | `summary_years` under `[common]` |
| region subset | `region_filter` under `[natural_gas]` |
| supply formulation | `capacity_formulation` under `[natural_gas]` accepts `fixed_q0`, `linear`, or `qshift` |
| output location | `output_path` and `scenario_name` under `[common]` |

The equations for the three versions live in `formulations/fixed_q0.py`, `linear.py` and
`qshift.py`. `ng_model.py` uses their shared registry in `formulations/__init__.py` to build
the selected anchor and supply costs. To add a version, register its anchor and step-cost
builders there. The standalone command and the config validator read the available names
from this registry. Legacy configs infer the mode from the supplied price settings.

The Qshift scenario sets `qshift_cost_per_mmbtu = 1.00` under `[natural_gas]`. It pays this
illustrative annualized price on the cumulative capacity in service. Output includes additions,
effective Q0 and costs by region and year in `ng_capacity_expansion.csv`.

To measure build and solve time, run the benchmark at reference demand or with a demand multiplier.
It compares fixed Q0 on HiGHS and Ipopt with Qshift on Ipopt using identical period weights.
Each case gets one warm-up followed by five fresh builds and solves. The build timer covers
input loading, validation and Pyomo construction inside `NGSequencer.build_model`. The solve
timer covers solver selection, solver execution and solution loading. Config parsing, any
benchmark demand adjustment and CSV output happen outside both timers.

```bash
pixi run python -m cnems.tools.analysis.benchmark_ng_qshift
pixi run python -m cnems.tools.analysis.benchmark_ng_qshift --demand-multiplier 2
```

The linear scenario keeps the existing supply curve fixed and lets each region produce up to
its cumulative new capacity. Its example charges $3.00/MMBtu of new production. The benchmark
varies the annual capacity price between $1.00 and $0.10/MMBtu at the same reference demand.
The first command times linear expansion with both HiGHS and Ipopt. The second includes the
no-build baseline on both solvers and Qshift on Ipopt, with matched accounting. It saves
individual build and solve timings, each phase's minimum, median and maximum, final additions,
present-value objectives and savings relative to the same solver's baseline.

```bash
pixi run python -m cnems.tools.analysis.benchmark_ng_expansion
pixi run python -m cnems.tools.analysis.benchmark_ng_expansion --compare-all --output-dir output/ng_expansion_build_solve_comparison
```

Use `--high-price`, `--low-price` and `--repeats` to change the experiment.

### Comparing expansion models under demand growth

Run the cost check on its own or run the full comparison of linear expansion, Qshift and
the standalone Golombek prototype. The full comparison checks costs before solving.

```bash
pixi run python -m cnems.tools.analysis.benchmark_ng_growth --check-costs
pixi run python -m cnems.tools.analysis.benchmark_ng_growth
pixi run python -m cnems.tools.analysis.benchmark_ng_growth --capacity-cost 0.50 --growth-rates 2 4 6 --repeats 5
```

The comparison uses the calendar, input data and annual capacity rate from
`run_configs/golombek_ng_config.toml`. The default rate is **$1.00/MMBtu of additional
maximum annual output**. The linear model retains its separate $3.00/MMBtu operating
charge from `linear_expansion_ng_config.toml`. Only the comparison overrides the model inputs.

| Formulation | Extra maximum output per unit added | Annual rate per model unit at the default price |
|---|---:|---:|
| Linear | 1 | $1.00 |
| Qshift | 1.05 × 1.15 × 1.30 = 1.56975 | $1.56975 |
| Golombek | 1 | $1.00 |

The script computes the Qshift factor from the final supply breakpoint. It checks each
model's actual capacity payments for an extra 1 Bcf/year in service from the 2030 block
through 2050. At the default heat content and 3% discount rate this costs $1,036,000 per
year and $16,509,175 in present value. Each model uses the same calendar blocks, so 2030
represents 2026–2030. The 2025 block has no new capacity in service.

Each region and domestic sector follows `demand_2025 × (1 + rate)^(year − 2025)` at
1% through 6% annual growth. This replaces the sector forecasts. Trade assumptions and
the P0 price paths stay in place. Each model keeps its 2025 baseline supply throughout.
Linear and Qshift start with a maximum of 1.56975 × Q0. Golombek starts at Q0 / 0.80 and
keeps its one-period construction lag. Initial limits and production costs still differ.

The default run uses Ipopt, one warm-up and three timed trials per case. Build time includes
input loading, validation and construction. Solve time includes solver setup and solution
loading. Scenario edits and reporting are outside both timers.
Results go to a new `output/ng_growth_comparison` folder or the supplied `--output-dir`.

| File | Contents |
|---|---|
| `capacity_check.csv` | Baseline limits, conversion factors and the one-unit payment check |
| `comparison.html` | Interactive comparison of final prices, objectives, build times and solve times |
| `annual.csv` | Regional citygate prices, the domestic-demand-weighted national price, demand, added maximum output and unserved gas by summary year |
| `summary.csv` | Medians by growth rate and model, in seconds and present-value dollars. The objective subtracts LNG export surplus and can be negative. |
| `solves.csv` | Individual timed trials, including solve status and the largest annual shortfall |

### Solvers (HiGHS default but with correct interface)

With fixed Q0 the model is a convex **quadratic** program, which constrains
which Pyomo interface can carry it:

| Interface | Quadratic objective | Use for this model |
|---|---|---|
| `SolverFactory('highs')`, the `pyomo.contrib.solver` interface | yes, builds a Hessian | **yes** |
| `SolverFactory('appsi_highs')`, superseded by the above | **no**, `generate_standard_repn(quadratic=False)`, raises `DegreeError` | no |
| Gurobi interfaces | yes | optional, faster |
| `SolverFactory('ipopt')` | yes, also handles quadratic constraints | default for Qshift |

For fixed Q0, `solve_model()` tries `appsi_gurobi, gurobi_direct, gurobi, highs, ipopt` in that order, so a
Gurobi-free environment lands on `highs`, and `ipopt` is reached only when HiGHS is missing or
when forced with `solver_name='ipopt'`; `appsi_highs` is not probed at all. **Verified with
pyomo 6.10.1 + highspy 1.15.1 and no Gurobi present:**

```
objective  -385,180,372,245.78     Gurobi agrees to ~5e-11 relative
prices     all 54 regional prices identical to Gurobi to 4 decimals
tests      14 passed
```

The price agreement is the one that matters for coupling, since the regional prices are the duals
that cross the interface. **Do not pin pyomo below 6.10**, earlier versions have no HiGHS
interface that accepts a quadratic objective.

## At a glance

| | |
|---|---|
| Formulation | Convex QP for fixed Q0 with or without linear builds, quadratic-over-linear supply costs for Qshift |
| Regions | 9 U.S. census divisions on a directed pipeline arc network |
| Years | 6 representative years in 5-year increments, 2025-2050 (configurable) |
| Sectors | residential, commercial, industrial, electric power, transportation |
| Within-year time | none an annual-rate market for now, will move to seasons later |
| Size (variables / constraints) | Fixed Q0 1,494 / 1,494, linear expansion 1,656 / 1,602, Qshift 1,872 / 1,818 on the shipped six-period scenario |
| Solver | HiGHS, Ipopt or Gurobi for fixed Q0 and linear builds. Qshift uses Ipopt. |

---

## Formulation and data reference

The notation, objective, constraints, supply curve, price formation, data files, regional
subsetting and the coupling interface are documented in
[docs/models/natural_gas.md](../../../../docs/models/natural_gas.md).
