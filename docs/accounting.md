# Cost Accounting

This page covers how costs that fall in different years are put on one basis: what they are
discounted to, and how the capital cost of a build is spread over the years it serves. The
functions are in `src/cnems/common/accounting/cost_calculators.py` and can be used by any model.
Only the electricity model uses them today; its equations are in
[Electricity](models/electricity.md) (eq. 4 for builds and eq. DF for recurring costs).

## Settings

The settings are the `AccountingConfig` fields, read from an optional `[common.accounting]` table.
Without the table, the defaults below apply. If the table is given, every field is required.

```toml
[common.accounting]
currency_base_year = 2025
default_loan_life = 30
default_tech_life = 30
lifetime_amortization_cap = 30
loan_rate = 0.05
min_loan_payments = 1
discount_rate = 0.03
```

| Field                       | Default | Meaning                                                                         |
|:----------------------------|:--------|:--------------------------------------------------------------------------------|
| `currency_base_year`        | 2025    | Dollar year of the costs; reserved for later use and not used for discounting    |
| `default_loan_life`         | 30      | Loan term in years, for every technology                                        |
| `default_tech_life`         | 30      | Technology life in years, for every technology                                  |
| `lifetime_amortization_cap` | 30      | Most years a build's cost is amortized over, however long the technology lives   |
| `loan_rate`                 | 0.05    | Real interest rate on the loans that finance builds                             |
| `min_loan_payments`         | 1       | Fewest re-amortized payments counted when the horizon ends sooner               |
| `discount_rate`             | 0.03    | Real discount rate                                                              |

## Timing

- **Base year.** Costs are discounted to the start of the first calendar year represented
  (`CommonConfig.discount_base_year`): `aggregate_start_year` when years are aggregated, otherwise
  the first summary year.
- **End-of-year costs.** Each year's cost falls at the end of that year, so a cost in the base year
  itself is discounted by one year.
- **Horizon.** The last model year is inside the horizon. Without aggregated years, a build in that
  year has one payment year inside the horizon. With [aggregated years](#aggregated-years), it has
  one for each calendar year in the final block: five if the last model year stands for 2026-2030.
  At least `min_loan_payments` payments are counted, even if some then fall past the horizon, but
  never more than the amortization period (the technology life, up to `lifetime_amortization_cap`),
  which takes precedence.

## Recurring Costs

Dispatch, O&M, trade and the other recurring costs are charged in every calendar year a
representative year stands for. `discount_factor` returns the mean discount factor over those
years, and the objective applies it beside the year weight.

## Capital Costs

A build is financed by a loan, but it is not charged the loan's own payments. `loan_cost` values the
whole loan at the build year, **re-amortizes** that value over the years the capacity serves, and
counts only the re-amortized payments inside the horizon. This is the method used by
[Temoa](https://github.com/TemoaProject/temoa/blob/main/temoa/components/costs.py).

### Worked example

A technology with an 80-year life is built three years before the horizon ends:

```text
  Horizon ................ 2025-2044, discounted to the start of 2025
  Build (loan start) ..... 2042
  Overnight cost ......... $1,000,000
  Loan rate / term ....... 5% / 20 yr
  Discount rate .......... 3%
  Technology life / cap .. 80 yr / 30 yr


  STEP 1   Finance the build: level payments over the loan term, at the loan rate

           2042                2061
            |-------------------|
            $$$$$$$$$$$$$$$$$$$$              20 x $80,243


  STEP 2   Value the whole loan at the start of the build year, at the discount rate

           2042
            |
            #                                  1 x $1,193,807
            ^ above $1M because the loan rate exceeds the discount rate


  STEP 3   Re-amortize that value at the discount rate over min(life, cap) = 30 yr

           2042                          2071
            |----------------------------|
            $$$$$$$$$$$$$$$$$$$$$$$$$$$$$$    30 x $60,907


  STEP 4   Count the payments inside the horizon and drop the rest

           2042 2044
            |-|
            $$$|xxxxxxxxxxxxxxxxxxxxxxxxxxx   3 counted, 27 dropped
               ^ horizon ends                 worth $172,283 at 2042


  STEP 5   Discount from the start of the build year to the start of the base year

           2025             2042
            |<---------------|
            #   x 1/1.03^17 = 0.6050          $104,234 in the objective


  One character = one year     $ payment     x dropped payment     # lump-sum value
```

### Why re-amortize

Counting the loan's own payments misstates a build near the end of the horizon whenever the loan
term and the technology life differ. With a loan shorter than the life, the build pays for its
capacity faster than it earns the benefit, so cutting both off at the horizon overcharges it.
After re-amortizing, the cost and the benefit run over the same years, so cutting them off
together is even-handed.

If the whole amortization period falls inside the horizon, re-amortizing changes nothing: both
streams have the same present value. If the loan term equals the amortization period, as with the
defaults, the re-amortized payments are the loan payments.

### The amortization cap

The longer the amortization period, the smaller the charge on a late build, so the
longest-lived technologies look cheapest near the end of a run. `lifetime_amortization_cap`
limits that effect. For the build above:

| Amortized over        | Annual payment | In the objective |
|:----------------------|:---------------|:-----------------|
| 20 yr (the loan term) | $80,243        | $137,324         |
| 30 yr (the cap)       | $60,907        | $104,234         |
| 80 yr (no cap)        | $39,529        | $67,648          |

The cap has no effect with the default settings, because the only technology life is
`default_tech_life`, which is also 30 years. It is there for when technologies have their own lives.
Raising `default_tech_life` above the cap changes nothing unless the cap is raised too. The cost of
a technology that outlives the cap is recovered in the capped period, and its remaining
years carry no capital charge.

### Aggregated years

A build in a representative year serves the whole block of calendar years that year stands for, so
its loan starts in the block's first year. Payments are counted in every calendar year from then
through the last model year.

## Limitations

- **One loan term, life and rate for all technologies.** There is no table by technology yet.
- **Technology life affects cost only.** Capacity is not retired when its life ends.
- **No vintages.** Costs can't vary with the age of the capacity.
