# Notes for Implementation of Myopic Mode(s)

## Temporal Basics

- Currently, the `PowerModel` drives the bus for timeline and `analysis_years`
- Crosswalks/weightings are generated in temporal models and retained as `pandas` df's (for now)
- Years of Interest:
  - Base Year:  First year with data that can be processed
  - y0_learning:  Base year for learning operations
  - y0_discounting:  base year for cost discounting (`CommonConfig.discount_base_year`), the first
    modelling year of the run.  It does NOT move with the myopic index:  every myopic window
    discounts to the same year, so window objectives are comparable.
  - Horizon end:  last calendar year represented (`CommonConfig.horizon_end_year`, the last summary
    year).  Loan payments are costed through it, and like `y0_discounting` it does NOT move with
    the myopic index, so a build late in a window is not costed as if the run ended there.
  - Analysis Years:  Years, not necessarily continuous, that are optimized (see more in Aggregation)

## Year Aggregation

When Year Aggregation is enabled in the `ElecConfig`, load values of the aggregated years are AVERAGED into the LAST
year of each aggregation period.  The weights (number of years averaged) are stored in `ModelSets.year_agg_weight`
and the mapping of years to base year is similarly stored.  See `test_year_agg_weights` for an example.
(need to verify) are only used in calculating the costs in the objective

Everything other than load is *dropped* by filtering.  Consequences:
- Capacity:  None really.  Existing capacity is mapped over years.
- Builds:  None can occur except in `analysis_years`.

## Myopic principles:

### Definitions:

- **Myopic View** should delineate how many time periods can be seen during a single optimization
- **Myopic Step** is how many time periods are advanced.  This must be LTE view.
- Must carry the weights (or the whole weight df) along
- **Status Year** is the trail year of the last good solve (for data pickup).  In first index, `None`
- **Base Year** is the first year analyzed in a single optimization.  It *may* overlap prior computations
in the case that step < view.  Note: periods are inclusive of last year, so:
  - The first index needs to include the first analysis year (and its weight)
- **Last Year** is the last year analyzed in a single optimization, and in the case of aggregated years,
this will be the "roll up" year

### Requirements:
- Accurate computation of the myopic timeline given some analysis years
- Solve status tracking
- Retain "build/retire" quantities for prior iterations in case reversion needed.  See `Data Augmentation`
section
- Reversion (rearward window expansion) to accommodate failed solves.
  - Reversion should back up the Base Year and Status Year while leaving others
  unchanged
  - forward movement after reversion should step to the previous Step Year

### Data Augmentation

IOT move forward in Myopic indexes, it will be important to retain/convey information between
solves.  This is limited to data which has a year-over-year affect, so things like generation
in a specific period are not important.  IOT revert backwards in Myopic Indexes, we need to
retain information gathered along the way to enable progressive steps backward.  In both
cases it is only necessary to retain information up to the next Status Year to inform the next
optimization.  Historical results should be indexable by Status Year so that we can walk
backwards in the optimization years

#### Key retention data and indexing concepts

- all retained decisions must be anchored by year to enable accurate selection for reversion
- We need both builds and retirements such that we can get an augment wedge for existing
capacity, learning baseline, etc.
- Data brought forward needs be recognized/characterized as "existing" or "carried" so we
could either manipulate the affected parameters or add additional parameter like `carried_myopic_capacity`
that would be added to `exisiting_capacity`
- For learning, we could employ a `carried_myopic_learning` baseline indexed appropriately.


## Visualizer Concepts

```text
–––––––––––––––––– Visualization

Data Years:  2030 - 2040 [inclusive]
Analysis Years:  2030, 2031, 2032, 2036, 2038
Aggregation:  False

Example for view depth=3, step size=1

periods:        30      31      32      33      34      35      36      37      38      39      40

MI[0]           |–––––––x–––––––x
                BY              LY

MI[1]                   |–––––––x–––––––––––––––––––––––––––––––x

MI[2]                           |–––––––––––––––––––––––––––––––x–––––––––––––––x

MI[3]                                                           |–––––––––––––––x

MI[4]                                                                           |
```

A second example with larger step size and reversion.  Failed solve indicated by "F", step year by "+"
```text

Data Years:  2030 - 2040 [inclusive]
Analysis Years:  2030, 2031, 2032, 2033, 2035, 2036, 2038
Aggregation:  False

Example for view depth=3, step size=3

periods:        30      31      32      33      34      35      36      37      38      39      40

MI[0]           |–––––––x–––––––x       +
                BY              LY      SY (step year)

MI[1]                                   |–––––––––––––––x–––––––F               +

MI[2] (reversion)               |–––––––x–––––––––––––––x–––––––x               +

MI[3]                                                                           |
```

## Ledgering ~ Inputs

IOT run sequentially, we must feed the model sequential chunks of data.  So a data manager must:
- Differentiate static/dynamic data
- Hold the "starting" or initial data
- Sequentially deliver the data for the analysis years
- Accept updates that modify the base data after successful iteration either via direct replacement
  or layering

## Ledgering ~ Outputs
- Capture sequentially delivered outputs
- Separate pure outputs from things needed to track state for next evolution
- Coordinate the writing of those outputs to tables (when finalized)
- Handle "reversions" when the process backs up a step by replacing previous data
- Index data by analysis year for revision access

## Sequencing

Models that are myopic-capable need:
- Processing loop to walk through solves
- Checks on solve status for each solve
- Handling of `MyopicIndex` along the way
- Handle interaction with the ledger for inputs/outputs
- Logging or tracking signals emitted
- Ability to handle external model signals?
  - Could 1 model's failed solve induce reversion in another
  - Minimally, the unafflicted model should likely stay "in stasis" until the afflicted model catches up

## Status Viewer

`MyopicStatusViewer` (`myopic_status.py`) prints a scrolling grid of the myopic steps as they
start, one column per analysis year.  Below is a run with view 3 and step 1 in which the window
based at 2040 fails once and is reverted.  RWND shows the years actually dropped from the ledger;
an injected message starts at the failed window's base year.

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
ELEC                            LOAD    LOAD    LOAD
ELEC                            UPDT    UPDT    UPDT
ELEC                            SOLV    SOLV    SOLV
ELEC                            RCRD    RCRD    RCRD
ELEC                                    RWND    RWND
ELEC                                    LOAD    LOAD
ELEC                                    UPDT    UPDT
ELEC                                    SOLV    SOLV
ELEC                                    RCRD    RCRD
ELEC                                            RWND
ELEC                                            LOAD
ELEC                                            UPDT
ELEC                                            SOLV
ELEC                                            RCRD
```
