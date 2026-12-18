# Myopic TODO (prioritized, as of 12/14/26)

Deferred items and `TODO` comments from the first myopic build-out (commits `97b98f6`, `f55b679`).

## High

1. **Output capture and export.** `ElectricitySequencer.capture_window_results` only logs (TODO
   there) and `postprocess_myopic_results` only logs the ledger years, so a myopic run writes no
   result CSVs.  Capture each accepted window's outputs for years before `mi.step_year` (the
   flowchart's "Capture Outputs [yr < MI.step]"), replace them on reversion, and export once at
   the end.  Report each build's loan cost once, from the window that records it: a window's
   objective leaves out the payments on earlier windows' builds, which are sunk by then.
2. **Documentation.** Done: `docs/run_modes/myopic.md` (the run mode), a future-work note in
   `docs/run_modes/integrated.md`, and the example `run_configs/myopic_elec_config.toml`.  Keep
   them in step as items 1 and 9 land (the "no result files" warning, the integrated note).
   `docs/models/electricity_myopic.md` is an "In Development" placeholder: write it once items 5-7
   settle what a window loads and carries, covering the settings (learning, capacity expansion),
   the window's years and fixed $y_0$ / $y_e$, the carry, and any limits left on it.
3. **Tests beyond the smoke tests.** Not yet covered:
   - reversion with a forced failure, including the backstop at the first year;
   - `unmet_load_reversion` on and off for a PENALTY solve;
   - `MyopicConfig` and `CommonConfig.check_myopic` validation;
   - `ModelSets(window_years=...)`;
   - `ParamData.add_carried_capacity` clipping;
   - `MyopicLedger`;
   - the viewer's error checks.
   Prefer the mini model or a stub sequencer over the shipped data.
4. ~~**Cost accounting across windows.**~~ Done: loan payments are costed through the run's
   `CommonConfig.horizon_end_year`, fixed for every window like `discount_base_year`, rather than
   the window's last year.  Reporting the costs across windows moved to item 1.
5. **Existing-capacity tracking.** A negative net carry is clipped to 0 (TODO in
   `ParamData.add_carried_capacity`): a window can't see a later drop in the data's own available
   capacity below what it has already retired.  Track the retirements of existing capacity by
   vintage instead.  The same double subtraction is silent where a location has both builds and
   early retirements: it comes out of the new capacity, and nothing is clipped or logged.  On
   regions 7-9, the carry was net negative (about -21 to -27 GW, mostly retirements); compare
   against a perfect-foresight run.

## Medium

6. **Learning in myopic runs.** It is rejected for now (`ElectricitySequencer.check_myopic_config`,
   TODO there).  Carry the earlier windows' builds into `supply_curve_learning`, settle `y0_learning`,
   and check that linear learning's outer loop behaves within each window.
7. **What the ledger carries.** Only capacity builds and retirements are carried today.  Check for
   other year-over-year state (learning baseline, policy carry-over, others) and add it.
8. **Status viewer polish.**
   - Remove the throw-away `__main__` demo (TODO in `myopic_status.py`).
   - Add overwriting rows, colour and width control.
   - Keep solver output from mixing with the rows; `start_run_log` echoes pyomo INFO to the
     console.
   - A PENALTY window that can't revert shows the "Failed Solve" backstop message; give it its own
     wording.

## Low / future

9. **Multi-model myopic executor** in `cnems.integrator`, and myopic hooks for the other models.
   Includes cross-model reversion: should one model's failed solve revert another, or keep it in
   stasis until the failed model catches up?
10. **Update packages in myopic runs.** `load_window` and `build_from_data` don't apply inbound
    `UpdatePackage`s yet.
11. **Load-once Baseline Data.** Each window re-reads the CSVs (about 3 s each on the shipped data).
    Load once and filter per window, as in the flowchart, if run time matters.
12. **Ledger storage.** It's an in-memory dict.  Move it to a cache database or disk store if it
    grows.  Also, `MyopicLedger.read` creates an empty entry for a missing key (it's a
    `defaultdict`).
