"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  11/24/26

Tests for the cost-calculation formulations in cnems.common.accounting.cost_calculators.

Expected values are built independently: payments are summed and discounted one at a time,
assuming end-of-year payments discounted to the start of ``p_0``.
"""

import pytest

from cnems.common.accounting.accounting_config import DEFAULT_ACCOUNTING_CONFIG as CFG
from cnems.common.accounting.cost_calculators import (
    annuity_to_pv,
    discount_factor,
    fixed_or_variable_cost,
    fv_to_pv,
    loan_cost,
    pv_to_annuity,
)

CAPACITY = 10.0
CAPACITY_COST = 1000.0
P_0 = 2025  # year discounted to; the models use their first year
VINTAGE = P_0 + 5


@pytest.fixture
def annual_payment() -> float:
    """Level payment on the default loan: A = P r / (1 - (1 + r)^-n)."""
    principal = CAPACITY * CAPACITY_COST
    r, n = CFG.loan_rate, CFG.default_loan_life
    return principal * r / (1 - (1 + r) ** -n)


def discounted_payments(payment: float, first_year: int, count: int) -> float:
    """
    Present value at the start of ``P_0`` of ``count`` end-of-year payments.

    Parameters
    ----------
    payment : float
        Amount paid each year.
    first_year : int
        Year of the first payment.
    count : int
        Number of payments.

    Returns
    -------
    float
        Sum of the individually discounted payments.
    """
    d = CFG.discount_rate
    return sum(payment * (1 + d) ** -(y - P_0 + 1) for y in range(first_year, first_year + count))


@pytest.mark.parametrize('rate', [0.0, 0.03, 0.05, 0.12])
@pytest.mark.parametrize('periods', [1, 5, 20, 40])
def test_annuity_pv_round_trip(rate: float, periods: int) -> None:
    """P/A and A/P are reciprocals, and P/A matches a direct sum of discounted units."""
    assert annuity_to_pv(rate, periods) * pv_to_annuity(rate, periods) == pytest.approx(1.0)
    direct = sum((1 + rate) ** -k for k in range(1, periods + 1))
    assert annuity_to_pv(rate, periods) == pytest.approx(direct)


@pytest.mark.parametrize('rate', [0.0, 0.03, 0.12])
@pytest.mark.parametrize('periods', [0, 1, 10])
def test_fv_to_pv(rate: float, periods: int) -> None:
    """Discounting a future value then compounding it returns the original value."""
    assert fv_to_pv(rate, periods) * (1 + rate) ** periods == pytest.approx(1.0)


LOAN_LIFE = CFG.default_loan_life
MIN_PAYMENTS = CFG.min_loan_payments

# (p_e, min_loan_payments, expected payment count)
LOAN_PAYMENT_CASES = [
    pytest.param(VINTAGE + LOAN_LIFE + 10, MIN_PAYMENTS, LOAN_LIFE, id='whole_loan_in_window'),
    pytest.param(VINTAGE + LOAN_LIFE - 1, MIN_PAYMENTS, LOAN_LIFE, id='horizon_ends_with_loan'),
    pytest.param(VINTAGE + 9, MIN_PAYMENTS, 10, id='truncated_by_horizon'),
    pytest.param(VINTAGE + MIN_PAYMENTS - 1, MIN_PAYMENTS, MIN_PAYMENTS, id='horizon_at_minimum'),
    pytest.param(VINTAGE, MIN_PAYMENTS, MIN_PAYMENTS, id='minimum_overrides_horizon'),
    pytest.param(VINTAGE + 2, 1, 3, id='minimum_of_one'),
    pytest.param(VINTAGE, LOAN_LIFE + 5, LOAN_LIFE, id='minimum_capped_by_loan_life'),
]


def _loan_cost(p_e: int, min_loan_payments: int, discount_rate: float | None) -> float:
    """
    ``loan_cost`` on the default loan built at ``VINTAGE``, discounted to ``P_0``.

    The tech life equals the loan life, so the payments counted are the loan's own.
    """
    return loan_cost(
        capacity=CAPACITY,
        capacity_cost=CAPACITY_COST,
        loan_rate=CFG.loan_rate,
        loan_lifetime=LOAN_LIFE,
        tech_lifetime=LOAN_LIFE,
        min_loan_payments=min_loan_payments,
        p_0=P_0,
        p_e=p_e,
        discount_rate=discount_rate,
        vintage=VINTAGE,
    )


@pytest.mark.parametrize(('p_e', 'min_loan_payments', 'payments'), LOAN_PAYMENT_CASES)
def test_loan_cost(annual_payment: float, p_e: int, min_loan_payments: int, payments: int) -> None:
    """Payments run to the horizon, floored at ``min_loan_payments`` and capped at loan life."""
    result = _loan_cost(p_e, min_loan_payments, CFG.discount_rate)
    expected = discounted_payments(annual_payment, VINTAGE, payments)
    assert result == pytest.approx(expected)


@pytest.mark.parametrize(('p_e', 'min_loan_payments', 'payments'), LOAN_PAYMENT_CASES)
def test_loan_cost_undiscounted(
    annual_payment: float, p_e: int, min_loan_payments: int, payments: int
) -> None:
    """Without discounting, the cost is the sum of the payments counted."""
    result = _loan_cost(p_e, min_loan_payments, None)
    assert result == pytest.approx(annual_payment * payments)


@pytest.mark.parametrize('min_loan_payments', [0, -1])
def test_loan_cost_rejects_nonpositive_min_payments(min_loan_payments: int) -> None:
    """``min_loan_payments`` must be at least 1."""
    with pytest.raises(ValueError, match='min_loan_payments'):
        _loan_cost(VINTAGE + LOAN_LIFE, min_loan_payments, CFG.discount_rate)


@pytest.mark.parametrize('rate', [0.03, 0.05, 0.12])
def test_loan_cost_worth_principal_at_loan_rate(rate: float) -> None:
    """Discounted at the loan rate, a fully counted loan is worth its principal at the vintage."""
    life = CFG.default_loan_life
    result = loan_cost(
        capacity=CAPACITY,
        capacity_cost=CAPACITY_COST,
        loan_rate=rate,
        loan_lifetime=life,
        tech_lifetime=life,
        min_loan_payments=1,
        p_0=VINTAGE,
        p_e=VINTAGE + life,
        discount_rate=rate,
        vintage=VINTAGE,
    )
    assert result == pytest.approx(CAPACITY * CAPACITY_COST)


# (tech_lifetime, p_e, min_loan_payments, expected payment count), for a 20-year loan
REAMORTIZED_CASES = [
    pytest.param(40, VINTAGE + 2, 1, 3, id='life_exceeds_loan'),
    pytest.param(40, VINTAGE + 24, 1, 25, id='payments_outlast_loan'),
    pytest.param(10, VINTAGE + 2, 1, 3, id='loan_exceeds_life'),
    pytest.param(10, VINTAGE + 50, 1, 10, id='capped_by_tech_life'),
    pytest.param(40, VINTAGE, 25, 25, id='minimum_exceeds_loan'),
    pytest.param(10, VINTAGE, 25, 10, id='minimum_capped_by_tech_life'),
]


@pytest.mark.parametrize('discount_rate', [None, 0.0, 0.03])
@pytest.mark.parametrize(
    ('tech_lifetime', 'p_e', 'min_loan_payments', 'payments'), REAMORTIZED_CASES
)
def test_loan_cost_reamortized(
    tech_lifetime: int, p_e: int, min_loan_payments: int, payments: int, discount_rate: float | None
) -> None:
    """The loan's value is spread over the tech life, and only the counted share is charged."""
    loan_rate, loan_life = 0.05, 20
    d = discount_rate or 0.0
    loan_payment = CAPACITY * CAPACITY_COST * loan_rate / (1 - (1 + loan_rate) ** -loan_life)

    def unit_pv(count: int) -> float:
        """Value at the start of the vintage of 1 paid at the end of each of ``count`` years."""
        return sum((1 + d) ** -k for k in range(1, count + 1))

    share = unit_pv(payments) / unit_pv(tech_lifetime)
    expected = loan_payment * unit_pv(loan_life) * share * (1 + d) ** -(VINTAGE - P_0)

    result = loan_cost(
        capacity=CAPACITY,
        capacity_cost=CAPACITY_COST,
        loan_rate=loan_rate,
        loan_lifetime=loan_life,
        tech_lifetime=tech_lifetime,
        min_loan_payments=min_loan_payments,
        p_0=P_0,
        p_e=p_e,
        discount_rate=discount_rate,
        vintage=VINTAGE,
    )
    assert result == pytest.approx(expected)


@pytest.mark.parametrize(('tech_lifetime', 'expected'), [(20, 137_324), (80, 67_648)])
def test_loan_cost_worked_example(tech_lifetime: int, expected: float) -> None:
    """A late build matches the worked end-of-horizon comparison posted in issue #109."""
    result = loan_cost(
        capacity=1.0,
        capacity_cost=1_000_000.0,
        loan_rate=0.05,
        loan_lifetime=20,
        tech_lifetime=tech_lifetime,
        min_loan_payments=1,
        p_0=2025,
        p_e=2044,
        discount_rate=0.03,
        vintage=2042,
    )
    assert result == pytest.approx(expected, abs=1.0)


@pytest.mark.parametrize('tech_lifetime', [0, -1])
def test_loan_cost_rejects_nonpositive_tech_lifetime(tech_lifetime: int) -> None:
    """``tech_lifetime`` must be at least 1."""
    with pytest.raises(ValueError, match='tech_lifetime'):
        loan_cost(1.0, 1.0, 0.05, 20, tech_lifetime, 1, P_0, VINTAGE, 0.03, VINTAGE)


# fixed_or_variable_cost is deprecated (not currently used); its tests are kept but skipped
_SKIP_DEPRECATED = pytest.mark.skip(reason='fixed_or_variable_cost is deprecated and not used')


@_SKIP_DEPRECATED
@pytest.mark.parametrize('costed_years', [1, 3])
def test_fixed_or_variable_cost(costed_years: int) -> None:
    """Annual cost is charged in ``p`` and the years before it, ``costed_years`` in all."""
    annual, factor, p = 5.0, 100.0, VINTAGE
    result = fixed_or_variable_cost(annual, factor, costed_years, CFG.discount_rate, P_0, p)
    first_year = p - costed_years + 1
    expected = discounted_payments(annual * factor, first_year, costed_years)
    assert result == pytest.approx(expected)


@_SKIP_DEPRECATED
@pytest.mark.parametrize('costed_years', [1, 3])
def test_fixed_or_variable_cost_undiscounted(costed_years: int) -> None:
    """Without discounting, the cost is the annual cost times the years costed."""
    result = fixed_or_variable_cost(5.0, 100.0, costed_years, None, P_0, VINTAGE)
    assert result == pytest.approx(500.0 * costed_years)


@_SKIP_DEPRECATED
@pytest.mark.parametrize('costed_years', [0, -1])
def test_fixed_or_variable_cost_rejects_nonpositive_years(costed_years: int) -> None:
    """``costed_years`` must be at least 1."""
    with pytest.raises(ValueError, match='costed_years'):
        fixed_or_variable_cost(5.0, 100.0, costed_years, CFG.discount_rate, P_0, VINTAGE)


# —————————————————————————————————————————————————————————————————— Discount factor


@pytest.mark.parametrize('year_weight', [1, 3, 5])
@pytest.mark.parametrize('year', [P_0, VINTAGE])
def test_discount_factor(year: int, year_weight: int) -> None:
    """The factor is the mean of each block year's own end-of-year discount to ``P_0``."""
    d = CFG.discount_rate
    block = range(year - year_weight + 1, year + 1)
    expected = sum((1 + d) ** -(j - P_0 + 1) for j in block) / year_weight
    assert discount_factor(d, P_0, year, year_weight) == pytest.approx(expected)


def test_discount_factor_single_year() -> None:
    """With a weight of 1, ``year`` is discounted alone, from the end of ``year``."""
    d = CFG.discount_rate
    assert discount_factor(d, P_0, VINTAGE, 1) == pytest.approx((1 + d) ** -(VINTAGE - P_0 + 1))


@pytest.mark.parametrize('rate', [None, 0.0])
def test_discount_factor_undiscounted(rate: float | None) -> None:
    """A falsy rate gives 1.0, whatever the block."""
    assert discount_factor(rate, P_0, VINTAGE, 3) == 1.0


@pytest.mark.parametrize('year_weight', [0, -1])
def test_discount_factor_rejects_nonpositive_weight(year_weight: int) -> None:
    """A block must hold at least one year."""
    with pytest.raises(ValueError, match='year_weight'):
        discount_factor(CFG.discount_rate, P_0, VINTAGE, year_weight)
