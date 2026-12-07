"""Regional capacity additions, stock and annualized investment payments.

Created as part of the C-NEMS Project.
Written by:  Codex
Written with:  GPT-6 (OpenAI)
Contact:  C-NEMS maintainers (see .github/CODEOWNERS)
Created on:  12/7/26
"""

from pyomo.environ import Constraint, Expression, NonNegativeReals, Var


def add_investment(model, annual_price: float):
    """Carry each new unit through all remaining periods and charge it annually."""
    region_year = (model.region_analyze, model.year)
    model.capacity_expansion = Var(*region_year, within=NonNegativeReals, initialize=0.0)
    model.expansion_in_service = Var(*region_year, within=NonNegativeReals, initialize=0.0)

    def expansion_balance(m, r, y):
        prior = 0 if y == m.year.first() else m.expansion_in_service[r, m.year.prev(y)]
        return m.expansion_in_service[r, y] == prior + m.capacity_expansion[r, y]

    model.expansion_balance = Constraint(*region_year, rule=expansion_balance)
    model.annual_expansion_cost = Expression(
        *region_year,
        rule=lambda m, r, y: annual_price * m.bcf_to_mmbtu * m.expansion_in_service[r, y],
    )
