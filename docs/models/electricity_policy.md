# Electricity Build Ban Policies

Policies that limit where the electricity model may build. Each is off unless its switch is set in
`[elec_config]`, and its table lives in the `policy` folder beside the `input_path` (`parameters`)
folder, e.g. `input/electricity/policy`. Portfolio standards have their own page,
[Regional Portfolio Standards](electricity_rps.md).

## Regional Build Bans

A regional build ban stops new capacity of a technology and supply step in a region, in every year
of the run.

### Turning bans on

Bans are off unless `build_bans` is set in `[elec_config]`:

```toml
[elec_config]
input_path = 'input/electricity/parameters'
capacity_expansion = true
build_bans = true
```

`ElecConfig` rejects `build_bans` without `capacity_expansion`, since a ban only removes builds,
and without a `policy` folder. With `build_bans` off, the table is not read and the model is
unchanged.

### The table: `policy/regional_build_ban.csv`

| Column      | Contents                                                           |
| :---------- | :----------------------------------------------------------------- |
| `region`    | A domestic region in `region.csv`                                  |
| `tech`      | A technology in `tech.csv`                                         |
| `step`      | A step whose (tech, step) is flagged buildable in `tech_build.csv` |
| `is_banned` | 1 bars new builds at the (region, tech, step); 0 has no effect     |
| `notes`     | Optional free text, ignored                                        |

A banned location is left out of the buildable set $\Theta_{new}$ before the capacity set
$\Theta_{SC}$ is formed (see [Sets](electricity.md#sets)), so the model has no build variable
there. Existing capacity at the location stays in $\Theta_{SC}$ and in dispatch, and can still be
retired where `tech_retire.csv` allows. A row for a region outside `region_filter` is skipped.
With learning on, `capital_cost_initial` must still cover a banned location, as it must any
location left out of `capital_cost` (see [Data Validation](electricity.md#data-validation)). The
`generation_cost` and `fom_cost` checks follow $\Theta_{SC}$, so a banned location with no
existing capacity needs neither.

### Checks

Problems in the table stop the run before the model is built, all reported in one error: no rows
at all; an unknown `region` or `tech`; a region that is not domestic; a (tech, step) not flagged
buildable in `tech_build.csv`; an `is_banned` other than 0 or 1. Two rows for one (region, tech,
step) stop the read, as in the other input tables.

### AEO2026 data

The table holds the regional build bans of AEO2026:

| Region  | Tech, step      | Barred in AEO2026 |
| :------ | :-------------- | :---------------- |
| 8 NYCW  | 1, 3 Coal Steam | new coal          |
| 8 NYCW  | 6, 1 Nuclear    | new nuclear       |
| 21 CANO | 1, 3 Coal Steam | new coal          |
| 21 CANO | 6, 1 Nuclear    | new nuclear       |
| 22 CASO | 1, 3 Coal Steam | new coal          |
| 22 CASO | 6, 1 Nuclear    | new nuclear       |

Sources:

- NEMS AEO2026 input data (`input/emm/emm_db/NEMS_INPUT.db` in
  [EIAgov/NEMS](https://github.com/EIAgov/NEMS)), table `V_EMM_ECPDAT_REG_ECPT`, column
  `UPBLDREG`, the build limit by EMM region and ECP plant type: -99.999 (no builds) for plant
  types 33 to 38 (new coal) and 53 and 54 (new nuclear) in regions 8, 21 and 22, and 999.999 (no
  limit) in the other regions. The plant type numbers follow the order of the plant codes in
  `input/emm/ecpdaty.xlsx`, sheet `COSTPERF`, from row 17.
- NEMS `source/uecp.f` creates a build column for a plant type in a region only where `UPBLDREG`
  is above 0 nationally and in the region (lines 11910 to 11911 and 16034).
- Assumptions to the Annual Energy Outlook 2026: Electricity Market Module, Table 4 (pages 7 and
  8), lists the overnight capital costs of USC coal with 30% and with 95% CCS, and of light water
  and small modular nuclear reactors, as NA in NYCW, CANO and CASO: "NA=not available: the plant
  type cannot be built in the region because of a lack of resources, sites, or specific state
  legislation."

Table 4 also marks plant types NA where a region lacks the resource. Those limits are not policy
and are not in this table: a location with no resource belongs out of `capital_cost.csv` (see
[Making a Technology Buildable](electricity.md#making-a-technology-buildable)).
