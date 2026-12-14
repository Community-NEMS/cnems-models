# Natural gas capacity expansion

C-NGMM chooses production, pipeline flows, storage, LNG trade and capacity additions in one
optimization over all model years. The equations follow the
[natural gas model reference](../../../../../docs/models/natural_gas.md).
The [main gas model](../ng_model.py) accepts `fixed_q0`, `linear` and `qshift` through
`[natural_gas].capacity_formulation`. The [Golombek prototype](../ng_model_golombek.py)
runs separately. The [demand-growth comparison](../../../tools/analysis/benchmark_ng_growth.py)
uses the three expansion cases below.

| Formulation | Effect of one unit of investment | Extra maximum output (Bcf/yr) | Trial CAPX (USD/MMBtu) |
|---|---|---:|---:|
| [1. Linear](#1-linear-expansion-with-fixed-q0) | Adds a separately dispatched source | 1 | 1.00 |
| [2. Qshift](#2-qshift-expansion-of-the-supply-curve) | Raises the effective Q0 by one Bcf/yr | 1.56975 | 1.56975 |
| [3. Golombek](#3-golombek-expansion-with-a-construction-lag) | Adds capacity after one model period | 1 | 1.00 |

**Notation.** A region is $r$, a representative year is $y$, a demand sector is $s$, an
international partner is $\iota$ and a directed pipeline arc is $(o,d)$. The indices $k,j,m$
denote supply, tariff and LNG demand segments. Primes $k',j',m'$ denote their breakpoints.
Quantities are in Bcf/yr and prices in USD/MMBtu. The conversion factor is
$\beta=1{,}036{,}000$ MMBtu/Bcf.

As in the model reference, $\mathrm{PROD}[r,y]$ denotes `production_total[r,y]`.
The expansion variables and expressions use the same region and year indices.

| Symbol | Code | Meaning |
|---|---|---|
| $E[r,y]$ | `capacity_expansion[r,y]` | Capacity investment decided in year $y$ |
| $K[r,y]$ | `expansion_in_service[r,y]` | Cumulative additions in service |
| $\mathrm{QNEW}[r,y]$ | `expansion_production[r,y]` | Production from the new linear supply block |
| $A[r,y]$ | `effective_q0[r,y]` | Effective Q0 for the supply curve |
| $W[r,k,y]$ | `supply_capacity[r,k,y]` | Width of supply segment $k$ |
| $z[r,k,y]$ | `step_cost_volume[r,k,y]` | Auxiliary variable for the Qshift segment cost |

**Capacity payments.** The annual capacity price $\mathrm{CAPX}$ applies to all additions
in service, including idle capacity. In each region the annual payment is
$\beta\,\mathrm{CAPX}\,K[r,y]$. The comparison defaults to 1.00 USD/MMBtu of additional
maximum output. At that rate, one extra Bcf/yr costs **1,036,000 USD per year** in each case.

| Formulation | Configuration field for CAPX | Comparison setting |
|---|---|---|
| Linear | `[natural_gas.linear_expansion].capacity_cost_per_mmbtu` | 1.00 |
| Qshift | `[natural_gas].qshift_cost_per_mmbtu` | 1.00 times the quantity factor at the last breakpoint |
| Golombek | `[golombek].capacity_cost_per_mmbtu` | 1.00 |

**Time and demand.** The main model reads $\mathrm{Q0}[r,y]$, $\mathrm{P0}[r,y]$ and
$D[r,s,y]$ for each year in `summary_years`. An [integrated run](../update_reader.py)
can replace electric-sector demand or update the baseline supply anchor. Investment leaves
the input $\mathrm{Q0}[r,y]$ intact.

The comparison uses 2025, 2030, 2035, 2040, 2045 and 2050. For each annual growth rate
$g\in\{0.01,0.02,\ldots,0.06\}$ it replaces the sector forecasts, holds the 2025 quantity
anchor fixed and keeps the input P0 path.

$$
\begin{aligned}
D[r,s,y]&=D[r,s,2025]\,(1+g)^{y-2025},\\
\mathrm{Q0}[r,y]&=\mathrm{Q0}[r,2025].
\end{aligned}
$$

Only the comparison fixes $E[r,2025]=0$ for linear expansion and Qshift. Golombek allows
a 2025 investment decision that enters service in the 2030 period.

**Discounting.** The [accounting utility](../../../common/accounting/cost_calculators.py)
gives the average discount factor over the calendar years represented by $y$. Multiplying
by the number of years in the block gives $w[y]$ (`year_cost_weight[y]`). For calendar year
$n$ in that block, payments occur at year end.

$$
w[y]=\sum_{n\text{ in the block for }y}
(1+\mathrm{discount\_rate})^{-(n-\mathrm{discount\_base\_year}+1)}.
$$

The comparison discounts at 3% to the start of 2023. The 2025 block covers 2023–2025.
Each later block covers the five years ending in $y$. The
[cost check](../../../tools/analysis/benchmark_ng_growth.py) prices one extra Bcf/yr of
maximum output in the 2030 block and every block through 2050. At the default rate all
three cases give the same present value in USD.

$$
1{,}036{,}000\sum_{n=2026}^{2050}(1.03)^{-(n-2022)}
\approx 16{,}509{,}175.
$$

**Shared market constraints.** Each formulation optimizes the same dispatch decisions
alongside its production and investment decisions. All decision variables are nonnegative.
Sums over arcs and partners include only the connections in the input data.

| Symbol | Code | Meaning |
|---|---|---|
| $f[o,d,j,y]$ | `tar_step` | Pipeline flow on tariff segment $j$ |
| $x[r,\iota,m,y]$ | `lng_export_step` | LNG exports on demand segment $m$ |
| $i[r,\iota,y]$ | `lng_import` | LNG imports |
| $\mathrm{inj}[r,y],\,\mathrm{wd}[r,y]$ | `stor_inject`, `stor_withdraw` | Storage injection and withdrawal |
| $u[r,y],\,v[r,y]$ | `unserved`, `slack_demand` | Unserved gas and free surplus disposal |

The flow on each arc is
$\mathrm{pipe\_flow}[o,d,y]=\sum_j f[o,d,j,y]$. For every region and year the gas balance is

$$
\begin{aligned}
 &(1-\lambda_{\mathrm{intra}}[r])\,\mathrm{PROD}[r,y]
   +\sum_{\iota}i[r,\iota,y]+\sum_{\iota}M[r,\iota,y]\\
 &\quad+\sum_{o:(o,r)}(1-\lambda_{\mathrm{pipe}}[o,r])\,\mathrm{pipe\_flow}[o,r,y]\\
 &\quad+(1-\lambda_{\mathrm{stor}}[r])\,\mathrm{wd}[r,y]+u[r,y]\\
 &=(1+\phi[r])\sum_s D[r,s,y]\\
 &\quad+\lambda_{\mathrm{dist}}[r]\bigl(D[r,\mathrm{residential},y]+D[r,\mathrm{commercial},y]\bigr)\\
 &\quad+\sum_{d:(r,d)}\mathrm{pipe\_flow}[r,d,y]+\mathrm{inj}[r,y]\\
 &\quad+\sum_{\iota,m}x[r,\iota,m,y]+\sum_{\iota}X[r,\iota,y]+v[r,y].
\end{aligned}
$$

$M$ and $X$ are fixed pipeline imports and exports. The loss fractions apply
to production, pipeline deliveries, storage withdrawals and residential and commercial
demand. Plant fuel uses fraction $\phi[r]$ of total sector demand.

$$
\begin{aligned}
 f[o,d,j,y]&\le\mathrm{QTAR}[o,d,j+1,y]-\mathrm{QTAR}[o,d,j,y],\\
 x[r,\iota,m,y]&\le\mathrm{QLNG}[r,\iota,m+1,y]-\mathrm{QLNG}[r,\iota,m,y],\\
 i[r,\iota,y]&\le K_{\mathrm{LNG}}[r,\iota],\\
 \mathrm{inj}[r,y]&\le S_i[r],\qquad \mathrm{wd}[r,y]\le S_x[r],\\
 \mathrm{inj}[r,y]&=\mathrm{wd}[r,y].
\end{aligned}
$$

**Shared objective terms.** The following costs and LNG consumer surplus are annual USD.
The gathering charge $\gamma[r]$ applies to all production. Storage injection costs
$\theta$ per MMBtu. Unserved demand costs $\Pi=1{,}000$ USD/MMBtu.

$$
\begin{aligned}
 C_{\mathrm{gath}}[y]&=\beta\sum_r\gamma[r]\,\mathrm{PROD}[r,y],\\
 C_{\mathrm{lngimp}}[y]&=\beta\sum_{r,\iota}c_{\mathrm{LNG}}[r,\iota]\,i[r,\iota,y],\\
 C_{\mathrm{stor}}[y]&=\beta\sum_r\theta\,\mathrm{inj}[r,y],\\
 C_{\mathrm{unserved}}[y]&=\beta\sum_r\Pi\,u[r,y].
\end{aligned}
$$

For each tariff segment, $\tau_j$ is the change in PTAR divided by the change in QTAR.
For each LNG demand segment, $\pi_m$ is the change in PLNG divided by the change in QLNG.
In the next two sums, $f=f[o,d,j,y]$ and $x=x[r,\iota,m,y]$.

$$
\begin{aligned}
 C_{\mathrm{trans}}[y]&=\beta\sum_{o,d,j}
 \left(\mathrm{PTAR}[o,d,j,y]\,f+\tfrac12\tau_j f^2\right),\\
 S_{\mathrm{lng}}[y]&=\beta\sum_{r,\iota,m}
 \left(\mathrm{PLNG}[r,\iota,m,y]\,x+\tfrac12\pi_m x^2\right).
\end{aligned}
$$

The model subtracts LNG consumer surplus, so the objective can be negative.
Zero-width segments carry zero volume. For tariffs, LNG demand and fixed-width supply,
the implementation treats widths up to $10^{-9}$ Bcf/yr as zero when computing costs.

**Price formation.** The regional price returned by `poll_gas_price()` is the absolute
balance dual divided by $\beta w[y]$. The comparison weights these prices by domestic demand.

$$
\begin{aligned}
 p[r,y]&=\frac{\left|\mathrm{dual}(\mathrm{demand\_balance}[r,y])\right|}{\beta\,w[y]},\\
 \bar p[y]&=\frac{\sum_r p[r,y]\sum_s D[r,s,y]}{\sum_{r,s}D[r,s,y]}.
\end{aligned}
$$

## 1. Linear expansion with fixed Q0

**Investment adds a separate source of gas.** The input Q0 may vary by region and year.
Investment leaves the existing QBASE and PBASE breakpoints unchanged. The model chooses
how much to build and how much to produce from that capacity.

### Investment and production constraints

Let $\mathrm{prev}(y)$ denote the previous representative year. Set the stock before the
first year to zero. Each addition enters service in its build period and remains available
through the end of the run.

$$
\begin{aligned}
 K[r,y]&=K[r,\mathrm{prev}(y)]+E[r,y],\\
 0&\le\mathrm{QNEW}[r,y]\le K[r,y].
\end{aligned}
$$

Each region-year has six supply breakpoints and five segments. The
[supply curve inputs](../../../../../input/natural_gas/parameters/ng_supply_curve_shape.csv)
and the 20% production floor give the following quantity factors $a[k']$ and price ratios.
The entries correspond to breakpoints $k'=1,\ldots,6$ in order.

$$
\begin{aligned}
 a&=(0.20,\ 0.8075,\ 0.95,\ 1.05,\ 1.2075,\ 1.56975),\\
 \mathrm{QBASE}[r,k',y]&=a[k']\,\mathrm{Q0}[r,y].
\end{aligned}
$$

$$
\begin{aligned}
 \mathrm{PBASE}[r,k',y]&\approx\mathrm{P0}[r,y]\,\times\\
 &\quad(0.441964,\ 0.707143,\ 0.90,\ 1.10,\ 1.65,\ 4.125)[k'].
\end{aligned}
$$

The first breakpoint is the committed production floor. Supply on segment $k$ is
$q[r,k,y]$ (`sstep`). Existing production and new dispatch enter the same gas balance.

$$
\begin{aligned}
 \mathrm{QMIN}[r,y]&=\mathrm{QBASE}[r,1,y],\\
 W[r,k,y]&=\mathrm{QBASE}[r,k+1,y]-\mathrm{QBASE}[r,k,y],\\
 0&\le q[r,k,y]\le W[r,k,y],\\
 \mathrm{PROD}[r,y]&=\mathrm{QMIN}[r,y]+\sum_k q[r,k,y]+\mathrm{QNEW}[r,y].
\end{aligned}
$$

### Objective

For each positive-width segment, the supply slope $\sigma_k$ is the change in PBASE
divided by the segment width. Below, $q=q[r,k,y]$.

$$
\sigma_k=\frac{\mathrm{PBASE}[r,k+1,y]-\mathrm{PBASE}[r,k,y]}{W[r,k,y]}.
$$

$$
\begin{aligned}
 C_{\mathrm{prod}}[y]&=\beta\sum_{r,k}
 \left(\mathrm{PBASE}[r,k,y]\,q+\tfrac12\sigma_k q^2\right),\\
 C_{\mathrm{qmin}}[y]&=\beta\sum_r\mathrm{PBASE}[r,1,y]\,\mathrm{QMIN}[r,y].
\end{aligned}
$$

The [linear configuration](../../../../../run_configs/linear_expansion_ng_config.toml)
sets $\mathrm{OPX}$ (`operating_cost_per_mmbtu`) to 3.00 USD/MMBtu of new production.
The model pays OPX on dispatch and CAPX on installed additions. Subject to the shared
market constraints and the equations above, it minimizes

$$
\boxed{\begin{aligned}
\min\ \sum_y w[y]\Big[&
 C_{\mathrm{prod}}[y]+C_{\mathrm{qmin}}[y]+C_{\mathrm{gath}}[y]+C_{\mathrm{lngimp}}[y]\\
 &+C_{\mathrm{trans}}[y]+C_{\mathrm{stor}}[y]+C_{\mathrm{unserved}}[y]-S_{\mathrm{lng}}[y]\\
 &+\beta\sum_r\big(\mathrm{CAPX}\,K[r,y]+\mathrm{OPX}\,\mathrm{QNEW}[r,y]\big)\Big].
\end{aligned}}
$$

Maximum production is $\mathrm{QBASE}[r,6,y]+K[r,y]$. The investment terms are linear.
The existing supply, tariff and LNG demand curves make the full problem a convex quadratic
program for these inputs.

The `fixed_q0` baseline omits $E$, $K$ and QNEW. Setting them to zero here recovers its
production equations. Set `discount_fixed_q0 = true` to use the same period weights in
the baseline. Otherwise the baseline uses $w[y]=1$.

[Linear supply](linear.py) · [Existing supply costs](fixed_q0.py) · [Investment accounting](investment.py)

## 2. Qshift expansion of the supply curve

**Investment shifts the effective Q0.** A unit of investment increases the effective
quantity anchor by one Bcf/yr in the current and all later periods. All six QBASE
breakpoints move, including QMIN. PBASE continues to follow the input P0.

### Investment and production constraints

The stock $K[r,y]$ measures the cumulative shift in Q0. The stock before the first year
is zero. The model applies the same quantity factors $a[k']$ as in Section 1 to the
effective anchor $A[r,y]$.

$$
\begin{aligned}
 K[r,y]&=K[r,\mathrm{prev}(y)]+E[r,y],\\
 A[r,y]&=\mathrm{Q0}[r,y]+K[r,y],\\
 \mathrm{QBASE}[r,k',y]&=a[k']\,A[r,y],\\
 \mathrm{QMIN}[r,y]&=\mathrm{QBASE}[r,1,y].
\end{aligned}
$$

Each segment width now depends on investment. The auxiliary variable $z[r,k,y]$
(`step_cost_volume`) lets the model calculate the cost of a segment even when its width
is zero.

$$
\begin{aligned}
 W[r,k,y]&=\mathrm{QBASE}[r,k+1,y]-\mathrm{QBASE}[r,k,y],\\
 0&\le q[r,k,y]\le W[r,k,y],\\
 q[r,k,y]^2&\le W[r,k,y]\,z[r,k,y],\qquad z[r,k,y]\ge0,\\
 \mathrm{PROD}[r,y]&=\mathrm{QMIN}[r,y]+\sum_k q[r,k,y].
\end{aligned}
$$

For positive width and rising prices, minimization gives $z=q^2/W$. At zero width the
segment bound forces $q=0$ and the minimum cost occurs at $z=0$. Investment can open
supply segments in a region with zero initial Q0.

### Objective

Write $\Delta\mathrm{PBASE}=\mathrm{PBASE}[r,k+1,y]-\mathrm{PBASE}[r,k,y]$ for the
price rise on segment $k$. In the sum, $q=q[r,k,y]$ and $z=z[r,k,y]$. Both the segment
cost and the committed floor cost respond to investment.

$$
\begin{aligned}
 C_{\mathrm{prod}}[y]&=\beta\sum_{r,k}
 \left(\mathrm{PBASE}[r,k,y]\,q+\tfrac12\Delta\mathrm{PBASE}\,z\right),\\
 C_{\mathrm{qmin}}[y]&=\beta\sum_r\mathrm{PBASE}[r,1,y]\,\mathrm{QMIN}[r,y].
\end{aligned}
$$

Subject to the shared market constraints and the equations above, the model minimizes

$$
\boxed{\begin{aligned}
\min\ \sum_y w[y]\Big[&
 C_{\mathrm{prod}}[y]+C_{\mathrm{qmin}}[y]+C_{\mathrm{gath}}[y]+C_{\mathrm{lngimp}}[y]\\
 &+C_{\mathrm{trans}}[y]+C_{\mathrm{stor}}[y]+C_{\mathrm{unserved}}[y]-S_{\mathrm{lng}}[y]\\
 &+\beta\,\mathrm{CAPX}\sum_r K[r,y]\Big].
\end{aligned}}
$$

The [standard output](../postprocessor.py) reports $K[r,y]$ in `in_service_bcf_per_year`.
The comparison reports the increase in maximum production, $a[6]K[r,y]$, in
`added_max_bcf_per_year`. It scales CAPX by $a[6]=1.56975$ once when preparing the
configuration. The model uses `qshift_cost_per_mmbtu` directly.

For one extra Bcf/yr of maximum output, the required shift is $1/1.56975\approx0.63704$
Bcf/yr. This raises QMIN by about 0.12741 Bcf/yr. The quadratic constraint is a rotated
second-order cone constraint. The comparison uses Ipopt.

[Qshift supply and costs](qshift.py) · [Investment accounting](investment.py)

## 3. Golombek expansion with a construction lag

### The logarithmic supply curve

**Marginal cost.** For one region and year, let $\mathrm{PROD}$ be annual production
and $\mathrm{CAP}_{\mathrm{G}}$ be available capacity, both in Bcf/yr. The Golombek
supply curve gives the cost of the next unit of gas in USD/MMBtu
([Huppmann, equation (3b), printed page 5, PDF page 7](https://d-nb.info/1192758153/34#page=7)).

$$
\mathrm{MC}_{\mathrm{G}}
=G_{\mathrm{lin}}+2G_{\mathrm{quad}}\,\mathrm{PROD}
-G_{\mathrm{log}}\ln\!\left(1-\frac{\mathrm{PROD}}{\mathrm{CAP}_{\mathrm{G}}}\right).
$$

The natural logarithm $\ln$ acts on the **fraction of capacity left unused**.
As production approaches capacity, that fraction approaches zero and marginal
cost rises without bound. Expanding capacity lowers marginal cost at the same
positive output.

**Total production cost.** Integrating the supply curve from zero to the chosen
output at fixed capacity gives [Huppmann's equation (3a)](https://d-nb.info/1192758153/34#page=7).
C-NGMM multiplies by $\beta$, the Bcf-to-MMBtu conversion factor, to obtain the
region's annual production cost in USD.

$$
\begin{aligned}
 C_{\mathrm{G}}=\beta\Big[&
 (G_{\mathrm{lin}}+G_{\mathrm{log}})\,\mathrm{PROD}
 +G_{\mathrm{quad}}\,\mathrm{PROD}^2\\
 &+G_{\mathrm{log}}(\mathrm{CAP}_{\mathrm{G}}-\mathrm{PROD})
 \ln\!\left(1-\frac{\mathrm{PROD}}{\mathrm{CAP}_{\mathrm{G}}}\right)\Big].
\end{aligned}
$$

Both equations apply for $0\le\mathrm{PROD}<\mathrm{CAP}_{\mathrm{G}}$. They omit
the indices $[r,y]$ for readability. The prototype sets three positive coefficients
for each region and year before solving. Their subscripts refer to the linear,
quadratic and logarithmic terms in total cost.

| Symbol | Code | Role in marginal production cost | Units |
|---|---|---|---|
| $G_{\mathrm{lin}}[r,y]$ | `alpha[r,y]` | Marginal cost at zero output and positive capacity | USD/MMBtu |
| $G_{\mathrm{quad}}[r,y]$ | `beta[r,y]` | Scales the linear increase in marginal cost with output | USD/MMBtu per (Bcf/yr) |
| $G_{\mathrm{log}}[r,y]$ | `gamma[r,y]` | Scales the rise in cost as capacity fills | USD/MMBtu |

### How investment changes the curve

Golombek, Gjelsvik and Rosendahl (1995) relate production cost to capacity
utilization. Daniel Huppmann makes capacity depend on the supplier's earlier
investment decisions in Section 2 of
[*Endogenous Investment Decisions in Natural Gas Equilibrium Models with Logarithmic Cost Functions*](https://d-nb.info/1192758153/34#page=5)
(DIW Discussion Paper 1253, corrected November 29, 2012).

- **Production and investment are chosen together.** In [equation (1)](https://d-nb.info/1192758153/34#page=6),
  a price-taking supplier chooses nonnegative production and investment in each period
  to maximize profit over the horizon. The basic problem has no cumulative reserve limit
  or upper bound on investment.
- **Capacity accumulates.** Each period starts with the initial capacity plus all
  earlier investments. A build enters service one period later and remains available
  for the rest of the horizon.
- **Investment can pay for itself through lower production costs.** Even if demand
  stays constant, expanding capacity can reduce the cost of supplying it in later
  periods ([equation (3c)](https://d-nb.info/1192758153/34#page=7)).

**Example.** A region producing 80 Bcf/yr with 100 Bcf/yr of capacity has 20% spare
capacity. Expanding to 125 Bcf/yr at the same output raises that fraction to 36%.
The multiplier on $G_{\mathrm{log}}$ in marginal cost falls from
$-\ln(0.20)\approx1.61$ to $-\ln(0.36)\approx1.02$.

The [C-NGMM prototype](../ng_model_golombek.py) uses this production curve in the
shared gas network and minimizes discounted system cost. In Huppmann's equation (1),
the supplier pays a one-time cost proportional to the capacity built in each period.
The prototype charges CAPX annually on additions in service, including idle capacity.

### Investment and production constraints

The prototype sets `reference_production` to the first year's Q0. The denominator
$\mathrm{CAP}_{\mathrm{G}}[r,y]$ (`available_capacity`) in both logarithms equals
initial capacity plus all additions in service.

$$
\begin{aligned}
 \mathrm{base\_capacity}[r]&=
 \frac{\mathrm{reference\_production}[r]}{\mathrm{reference\_utilization}},\\
 \mathrm{CAP}_{\mathrm{G}}[r,y]&=\mathrm{base\_capacity}[r]+K[r,y],\\
 K[r,y]&=\sum_{y'<y}E[r,y'].
\end{aligned}
$$

In the comparison, $K[r,2025]=0$ because no additions are in service initially.
A 2025 investment increases available capacity from 2030 onward. The prototype
fixes $E[r,2050]=0$ because a final-period build would enter service after the horizon.

**How the solver evaluates the logarithm.** For positive capacity, the variable
$\mathrm{SPARE}_{\mathrm{G}}[r,y]$ (`spare_fraction`) equals the argument of $\ln$
in both equations above.

$$
\mathrm{SPARE}_{\mathrm{G}}[r,y]
=1-\frac{\mathrm{PROD}[r,y]}{\mathrm{CAP}_{\mathrm{G}}[r,y]}.
$$

To avoid dividing by zero in regions with no capacity, the prototype enforces
this relationship by multiplication.

$$
\begin{aligned}
 10^{-12}&\le\mathrm{SPARE}_{\mathrm{G}}[r,y]\le1,\\
 \mathrm{PROD}[r,y]&=\mathrm{CAP}_{\mathrm{G}}[r,y]\,
 (1-\mathrm{SPARE}_{\mathrm{G}}[r,y]).
\end{aligned}
$$

With zero capacity the constraint forces zero production and the production cost
is zero. The prototype fixes the spare fraction to one in the first year for regions
with no initial capacity. The lower bound of $10^{-12}$ prevents evaluation of $\ln(0)$.

### Objective

The model sums regional production costs (`annual_production_cost`) over all
regions, with no committed production floor. It reports $\mathrm{MC}_{\mathrm{G}}$
as `marginal_production_cost`.

$$
 C_{\mathrm{prod}}[y]=\sum_r C_{\mathrm{G}}[r,y].
$$

Subject to the shared market constraints and the equations above, the prototype
minimizes

$$
\boxed{\begin{aligned}
\min\ \sum_y w[y]\Big[&
 C_{\mathrm{prod}}[y]+C_{\mathrm{gath}}[y]+C_{\mathrm{lngimp}}[y]+C_{\mathrm{trans}}[y]\\
 &+C_{\mathrm{stor}}[y]+C_{\mathrm{unserved}}[y]-S_{\mathrm{lng}}[y]\\
 &+\beta\,\mathrm{CAPX}\sum_r K[r,y]\Big].
\end{aligned}}
$$

### Trial calibration

The [trial settings](../../../../../run_configs/golombek_ng_config.toml) use
`reference_utilization` of 0.80. For a positive first-year Q0, producing that volume
with the initial capacity gives a marginal cost equal to the year's P0. The constant,
linear and logarithmic terms contribute 50%, 25% and 25% of P0 respectively.
These shares and the reference utilization are configurable C-NGMM assumptions.

$$
\begin{aligned}
 G_{\mathrm{lin}}[r,y]&=0.50\,\mathrm{P0}[r,y],\\
 G_{\mathrm{quad}}[r,y]&=\frac{0.25\,\mathrm{P0}[r,y]}{2\,\mathrm{reference\_production}[r]},\\
 G_{\mathrm{log}}[r,y]&=\frac{0.25\,\mathrm{P0}[r,y]}{-\ln(1-\mathrm{reference\_utilization})}.
\end{aligned}
$$

When the first year's Q0 is zero, the trial substitutes 1,000 Bcf/yr for
`reference_production` only when computing $G_{\mathrm{quad}}$. The region still starts
with zero physical capacity. A small positive first-year Q0 makes $G_{\mathrm{quad}}$
large, so production costs in that region can still rise steeply after expansion.

The comparison equalizes the cost of incremental capacity. Initial Golombek capacity
is 1.25 times the first year's Q0. The other two models have an initial production
ceiling of 1.56975 times Q0.

[Standalone Golombek model](../ng_model_golombek.py) · [Shared market equations in code](../ng_model.py)
