"""Endogenous Q0 shift with an exact quadratic-over-linear supply cost.

Created as part of the C-NEMS Project.
Written by:  Codex
Written with:  GPT-6 (OpenAI)
Contact:  C-NEMS maintainers (see .github/CODEOWNERS)
Created on:  12/7/26
"""

from pyomo.environ import Constraint, Expression, NonNegativeReals, Var

from cnems.models.natural_gas.formulations.investment import add_investment


def add_anchor(model, config):
    """Scale the quantity breakpoints with Q0 plus cumulative investment."""
    add_investment(model, config.qshift_cost_per_mmbtu)
    model.effective_q0 = Expression(
        model.region_analyze,
        model.year,
        rule=lambda m, r, y: m.q0[r, y] + m.expansion_in_service[r, y],
    )


def add_step_costs(model, step_index):
    """Use q² ≤ width · z for the integral, including when a segment has zero width."""
    model.step_cost_volume = Var(*step_index, within=NonNegativeReals, initialize=0.0)
    model.step_cost_con = Constraint(
        *step_index,
        rule=lambda m, r, t, y: (
            m.sstep[r, t, y] ** 2 <= m.supply_capacity[r, t, y] * m.step_cost_volume[r, t, y]
        ),
    )

    def step_cost(m, r, t, y):
        k = int(t.removeprefix('step'))
        price = m.p_base[r, k, y]
        price_rise = m.p_base[r, k + 1, y] - price
        return (
            price * m.sstep[r, t, y] + 0.5 * price_rise * m.step_cost_volume[r, t, y]
        ) * m.bcf_to_mmbtu

    model.supply_step_cost = Expression(*step_index, rule=step_cost)
