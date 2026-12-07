"""Dispatchable new production alongside the fixed-Q0 supply curve.

Created as part of the C-NEMS Project.
Written by:  Codex
Written with:  GPT-6 (OpenAI)
Contact:  C-NEMS maintainers (see .github/CODEOWNERS)
Created on:  12/7/26
"""

from pyomo.environ import Constraint, Expression, NonNegativeReals, Param, Var

from cnems.models.natural_gas.formulations import fixed_q0
from cnems.models.natural_gas.formulations.investment import add_investment


def add_anchor(model, config):
    """Keep Q0 fixed and allow production up to cumulative installed capacity."""
    prices = config.linear_expansion
    add_investment(model, prices.capacity_cost_per_mmbtu)
    fixed_q0.add_anchor(model, config)
    region_year = (model.region_analyze, model.year)
    model.expansion_production = Var(*region_year, within=NonNegativeReals, initialize=0.0)
    model.expansion_production_limit = Constraint(
        *region_year,
        rule=lambda m, r, y: m.expansion_production[r, y] <= m.expansion_in_service[r, y],
    )
    model.expansion_operating_price = Param(initialize=prices.operating_cost_per_mmbtu)
    model.annual_expansion_operating_cost = Expression(
        *region_year,
        rule=lambda m, r, y: (
            m.expansion_operating_price * m.bcf_to_mmbtu * m.expansion_production[r, y]
        ),
    )
