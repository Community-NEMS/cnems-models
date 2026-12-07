"""Fixed-Q0 supply curve and its quadratic production cost.

Created as part of the C-NEMS Project.
Written by:  Codex
Written with:  GPT-6 (OpenAI)
Contact:  C-NEMS maintainers (see .github/CODEOWNERS)
Created on:  12/7/26
"""

from pyomo.environ import Expression, Param


def add_anchor(model, _config):
    """Use the input Q0, including subsequent HSM updates."""
    model.effective_q0 = Expression(
        model.region_analyze, model.year, rule=lambda m, r, y: m.q0[r, y]
    )


def add_step_costs(model, step_index):
    """Integrate each fixed-width supply segment with mutable price coefficients."""
    coeffs = {
        (r, f'step{k}', y): model._supply_cost_coeffs(r, k, y)
        for r in model.region_analyze
        for k in model.supply_step_ids
        for y in model.year
    }
    model.prod_cost_intercept = Param(
        *step_index, initialize={key: pair[0] for key, pair in coeffs.items()}, mutable=True
    )
    model.prod_cost_slope = Param(
        *step_index, initialize={key: pair[1] for key, pair in coeffs.items()}, mutable=True
    )

    def step_cost(m, r, t, y):
        q = m.sstep[r, t, y]
        return (
            m.prod_cost_intercept[r, t, y] * q + 0.5 * m.prod_cost_slope[r, t, y] * q**2
        ) * m.bcf_to_mmbtu

    model.supply_step_cost = Expression(*step_index, rule=step_cost)
