# Myopic TODO (prioritized, as of 12/21/26)

Deferred items and `TODO` comments from the first myopic build-out (commits `97b98f6`, `f55b679`).

## High

1. ~~**Output export.**~~ Done:  accepted windows write every core output variable to the results
   database (`MyopicModelSequencer.write_window`), each year from the last window that solved it,
   and `postprocess_myopic_run` writes an `objective_results` row with a NULL objective.  Period
   costs moved to item 13.
2. ~~**Documentation.**~~ Done: `docs/run_modes/myopic.md` (the run mode), a future-work note in
   `docs/run_modes/integrated.md`, and the example `run_configs/myopic_elec_config.toml`.  Keep
   them in step as items 5-7, 9 and 13 land.  The electricity page moved to item 14.
3. ~~**Tests beyond the smoke tests.**~~ Done:  reversion and the first-year backstop,
   `unmet_load_reversion` on a PENALTY solve, `CommonConfig.check_myopic`, the ledger's checks,
   and myopic without expansion against perfect foresight.  The `MyopicConfig` step/view check,
   `add_carried_capacity` clipping and the status viewer's checks are left untested (low risk).
4. ~~**Cost accounting across windows.**~~ Done: loan payments are costed through the run's
   `CommonConfig.horizon_end_year`, fixed for every window like `discount_base_year`, rather than
   the window's last year.  Reporting the costs across windows moved to item 13.
5. ~~**Existing-capacity tracking.**~~ Moved to item 15.

## Medium

6. ~~**Learning in myopic runs.**~~ Done:  each window's learning curves are rebased on the
   earlier windows' builds (`ElectricitySequencer.prior_learning_builds`, summed by
   `MyopicLedger.sum_before`; `ParamData.rebase_learning`), so linear and nonlinear learning
   price builds as perfect foresight would on the same history.
7. ~~**What the ledger carries.**~~ Done for now:  capacity builds and retirements are the only
   year-to-year links in the formulation, and both are carried (as capacity, and as learning
   experience).  Storage, ramping, reserves, trade and seasonal hydro are within-year, no build
   limit is cumulative, and RPS has no banking.  Revisit if the formulation gains such a link.
8. **Status viewer polish.**
   - Remove the throw-away `__main__` demo (TODO in `myopic_status.py`).
   - Add overwriting rows, colour and width control.
   - Keep solver output from mixing with the rows; `start_run_log` echoes pyomo INFO to the
     console.
   - A PENALTY window that can't revert shows the "Failed Solve" backstop message; give it its own
     wording.

## Low / future

9. **Multi-model myopic driver** in `cnems.integrator`, and myopic hooks for the other models
   (natural gas has them; it carries nothing between windows).
   Includes cross-model reversion: should one model's failed solve revert another, or keep it in
   stasis until the failed model catches up?
10. **Update packages in myopic runs.** `load_window` and `build_from_data` don't apply inbound
    `UpdatePackage`s yet.
11. **Load-once Baseline Data.** Each window re-reads the CSVs (about 3 s each on the shipped data).
    Load once and filter per window, as in the flowchart, if run time matters.
12. ~~**Ledger storage.**~~ Done: the ledger is rows in the SQLite results database
    (`CommonConfig.database_path`).
13. **Period costs.**  Costs by period aren't captured:  the results database holds no cost terms.
    Split the objective's terms (dispatch, unmet load, FOM, loan cost, trade, ramp, reserves) by
    year in `write_window`, each year from the window that last solved it, as the variables are.
14. **Electricity myopic docs.**  `docs/models/electricity_myopic.md` is an "In Work" placeholder.
    Write it:  the settings (learning, capacity expansion), the window's years and fixed $y_0$ /
    $y_e$, the carry (capacity, and the learning-curve rebase), and its limits.
15. **Build/retire accounting.**  The carry nets builds against retirements by (region, tech,
    step), clipping a negative net to 0 (TODO in `ParamData.add_carried_capacity`) and silently
    taking early retirements out of new builds at the same location.  Vintage the capacity and
    keep builds and retirements of existing capacity in distinct tables.
