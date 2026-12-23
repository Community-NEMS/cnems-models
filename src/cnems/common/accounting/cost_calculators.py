"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Contact:  jeff@westernspark.us
Created on:  11/24/26

Cost-calculation formulations, usable with numbers or pyomo components.

Portions are adapted from the Temoa Project.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pyomo.core import Expression, Var

from logging import getLogger
from warnings import deprecated

logger = getLogger(name=__name__)

# —————————————————————————————————————————————————————————————————— Helper Functions


def annuity_to_pv(rate: float, periods: float) -> float:
    """
    Factor converting a uniform annuity to its present value.

    Parameters
    ----------
    rate : float
        Interest/discount rate per period.
    periods : float
        Number of annuity payments.

    Returns
    -------
    float
        Present value of one unit paid each period.
    """
    if rate == 0:
        return periods
    return ((1 + rate) ** periods - 1) / (rate * (1 + rate) ** periods)


def pv_to_annuity(rate: float, periods: float) -> float:
    """
    Factor converting a present value to a uniform annuity (capital recovery factor).

    Parameters
    ----------
    rate : float
        Interest/discount rate per period.
    periods : float
        Number of annuity payments.

    Returns
    -------
    float
        Per-period payment that repays one unit of present value.
    """
    if rate == 0:
        return 1 / periods
    return (rate * (1 + rate) ** periods) / ((1 + rate) ** periods - 1)


def fv_to_pv(rate: float, periods: float) -> float:
    """
    Factor discounting a future value to its present value.

    Parameters
    ----------
    rate : float
        Discount rate per period.
    periods : float
        Number of periods between the present and the future value.

    Returns
    -------
    float
        Present value of one unit received `periods` from now.
    """
    if rate == 0:
        return 1
    return 1 / (1 + rate) ** periods


def discount_factor(discount_rate: float | None, p_0: int, year: int, year_weight: int) -> float:
    """
    Average discount factor over the calendar years a representative year stands for.

    Timing:  ``year`` stands for itself and the ``year_weight - 1`` years before it (the trail
    year drives the boat).  Each of those years' costs is incurred at the end of that year and
    discounted to the start of ``p_0``, the same convention as ``loan_cost``.  Multiplied by
    ``year_weight``, the result is the present value of 1 per year over the block.

    Parameters
    ----------
    discount_rate : float | None
        Discount rate; falsy gives 1.0 (undiscounted).
    p_0 : int
        Year costs are discounted to.
    year : int
        Representative year, the last year of its block.
    year_weight : int
        Number of calendar years ``year`` stands for (``weight_year[year]``); 1 without
        aggregation.

    Returns
    -------
    float
        The mean of ``(1 + discount_rate) ** -(j - p_0 + 1)`` over the block's years ``j``.
    """
    if year_weight < 1:
        raise ValueError('year_weight must be >= 1')
    if not discount_rate:
        return 1.0
    first_year = year - year_weight + 1
    return (
        # PV of 1 per year over the block, at the start of its first year
        annuity_to_pv(discount_rate, year_weight)
        # discounted from the start of the block's first year to the start of p_0
        * fv_to_pv(discount_rate, first_year - p_0)
        / year_weight
    )


# —————————————————————————————————————————————————————————————————— Accounting


def loan_cost(
    capacity: float | Var,  #| ComponentData,
    capacity_cost: float | Expression,
    loan_rate: float,
    loan_lifetime: int,
    tech_lifetime: int,
    min_loan_payments: int,
    p_0: int,
    p_e: int,
    discount_rate: float | None,
    vintage: int,
) -> float | Expression:
    """
    Cost of the loan financing a capacity investment, within the planning horizon.

    The whole loan is valued at ``vintage`` and re-amortized over ``tech_lifetime`` at the
    discount rate, and only the re-amortized payments within the horizon are counted (the Temoa
    method).  This spreads the capital cost over the years the capacity serves, so a build whose
    life runs past the horizon is charged only for its years inside it, whatever its loan term.
    When the two lifetimes are equal, the re-amortized payments are the loan payments.

    Timing:  payments are level and made at the end of each year, starting in ``vintage``, and
    are discounted to the start of ``p_0``.  This is the convention ``pv_to_annuity`` (the
    capital recovery factor) assumes, so when ``discount_rate == loan_rate`` and the whole
    ``tech_lifetime`` falls in the horizon, the payments are worth exactly the principal at the
    start of ``vintage``.

    Parameters
    ----------
    capacity : float | Var
        Capacity built.
    capacity_cost : float | Expression
        Investment cost per unit capacity.
    loan_rate : float
        Interest rate on the loan.
    loan_lifetime : int
        Loan term, in years.
    tech_lifetime : int
        Years over which the loan's value is re-amortized: the life of the capacity, after any
        cap (see ``AccountingConfig.amortization_life``).
    min_loan_payments : int
        Minimum number of re-amortized payments to count when the horizon ends sooner; never
        more than ``tech_lifetime``.
    p_0 : int
        Year costs are discounted to.
    p_e : int
        Last year of the planning horizon; payments past it are excluded unless
        ``min_loan_payments`` requires them.
    discount_rate : float | None
        Discount rate; falsy gives an undiscounted result.
    vintage : int
        Year the loan begins.

    Returns
    -------
    float | Expression
        A number for numeric inputs, a pyomo Expression for pyomo inputs.
    """
    if min_loan_payments <= 0:
        raise ValueError('min_loan_payments must be > 0')
    if tech_lifetime <= 0:
        raise ValueError('tech_lifetime must be > 0')

    # a zero rate makes every factor below a simple count of payments
    rate = discount_rate or 0.0

    # calculate the amortised loan repayment (annuity)
    annuity_payment = (
        # pyrefly: ignore[unsupported-operation]  - pyomo Var/Expression arithmetic is untyped
        capacity
        * capacity_cost  # lump investment cost is capacity times cost_invest
        * pv_to_annuity(rate=loan_rate, periods=loan_lifetime)
    )

    # value of the whole loan at the start of the vintage year, re-amortized over the tech lifetime
    reamortized_payment = (
        annuity_payment
        * annuity_to_pv(rate=rate, periods=loan_lifetime)
        * pv_to_annuity(rate=rate, periods=tech_lifetime)
    )

    # determine number of re-amortized payments to count based on end condition
    # we have a +1 here because the last year it typically *in* the analysis in CNEMS
    least_periods = max(p_e - vintage + 1, min_loan_payments)
    periods = min(least_periods, tech_lifetime)

    # PV of the counted payments at the start of the vintage year
    pv_at_vintage = reamortized_payment * annuity_to_pv(rate=rate, periods=periods)

    # discount from the start of the vintage year to the start of p_0
    return pv_at_vintage * fv_to_pv(rate, vintage - p_0)


# DEPRECATED:  not currently used.  The models discount recurring costs with `discount_factor`
# applied beside the year weight; this is kept only for reference and its (skipped) tests.
@deprecated('fixed_or_variable_cost is not currently used; recurring costs use discount_factor')
def fixed_or_variable_cost(
    annual_cap_or_flow: float | Var,
    cost_factor: float | Expression,
    costed_years: int,
    discount_rate: float | None,
    p_0: int,
    p: int,
) -> float | Expression:
    """
    Cost of an annual fixed or variable charge, incurred in each of the years ``p`` stands for.

    .. deprecated::
        Not currently used.  The models apply ``discount_factor`` beside the year weight instead.

    Note:  When years are aggregated in CNEMS, a representative year ``p`` stands for itself and
           the years since the previous one (the trail year drives the boat), so the costed years
           run from ``p - costed_years + 1`` through ``p``.  Pass ``weight_year[p]``.

    Timing:  each year's cost is incurred at the end of that year and discounted to the start
    of ``p_0``, the same convention as ``loan_cost``.

    Parameters
    ----------
    annual_cap_or_flow : float | Var
        Capacity (fixed cost) or annual flow (variable cost).
    cost_factor : float | Expression
        Cost per unit of `annual_cap_or_flow`.
    costed_years : int
        Number of calendar years ``p`` stands for, ending with ``p``: its year weight.  Without
        aggregation, this is 1.
    discount_rate : float | None
        Discount rate; falsy gives an undiscounted result.
    p_0 : int
        Year costs are discounted to.
    p : int
        Period under evaluation.

    Returns
    -------
    float | Expression
        A number for numeric inputs, a pyomo Expression for pyomo inputs.
    """
    if costed_years < 1:
        raise ValueError('costed_years must be >= 1')

    # pyrefly: ignore[unsupported-operation]  - pyomo Var/Expression arithmetic is untyped
    annual_cost = annual_cap_or_flow * cost_factor  # annual fixed, variable, or emission cost

    if not discount_rate:
        # Undiscounted result
        return annual_cost * costed_years  # annual cost times years paying that cost
    else:
        # Discounted result
        first_cost_year = p - costed_years + 1
        return (
            annual_cost
            # PV of the annual costs at the start of the first costed year
            * annuity_to_pv(discount_rate, costed_years)
            # discounted from the start of the first costed year to the start of p_0
            * fv_to_pv(discount_rate, first_cost_year - p_0)
        )
