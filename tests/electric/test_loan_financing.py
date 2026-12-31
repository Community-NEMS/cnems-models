"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  11/30/26

Tests that the electricity model finances capacity builds: ``capacity_expansion_cost`` charges
each build its discounted loan cost (DLC), not its overnight cost.

The mini model (``tests/electric/mini_model.py``) runs 2030 and 2031 with Solar buildable in both
regions at $1000/MW.  The build variables are fixed at known values on the unsolved model and the
expansion cost is compared to the payments, re-amortized over the tech life, summed and
discounted one at a time.  The number
of payments counted is given per case rather than derived, so the minimum-payment, horizon, and
tech-life limits are each checked against a hand count.  With year aggregation, a build in a
representative year is financed from the first year of the block it stands for.
"""

from pathlib import Path

import pytest
from pyomo.common.numeric_types import value

from cnems.common.accounting.accounting_config import (
    DEFAULT_ACCOUNTING_CONFIG,
    AccountingConfig,
)
from cnems.models.electricity.electricity_model import PowerModel
from cnems.models.electricity.sequencer import ElectricitySequencer
from tests.electric.mini_model import (
    MiniModelData,
    add_solar_expansion,
    mini_configs,
    patch_loaders,
)

CAPITAL_COST = 1000.0  # $/MW, from add_solar_expansion
BUILDS = {
    ('R1', 'Solar', 1, 2030): 40.0,
    ('R2', 'Solar', 1, 2030): 100.0,
    ('R2', 'Solar', 1, 2031): 25.0,
}


def _build(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mini_data: MiniModelData,
    accounting: AccountingConfig,
    summary_years: list[int] | None = None,
    aggregate_start_year: int | None = None,
) -> PowerModel:
    """
    Build the unsolved mini model with Solar expansion and the given accounting settings.

    Parameters
    ----------
    monkeypatch : pytest.MonkeyPatch
        Used to point the raw loaders at ``mini_data``.
    tmp_path : Path
        Root for the mini model's configured paths.
    mini_data : MiniModelData
        The bare mini model data, augmented here.
    accounting : AccountingConfig
        Accounting settings for the run.
    summary_years : list[int] | None
        Representative years; defaults to every mini model year.
    aggregate_start_year : int | None
        First calendar year aggregated; None for no aggregation.

    Returns
    -------
    PowerModel
        The built model.
    """
    add_solar_expansion(mini_data)
    patch_loaders(monkeypatch, mini_data)
    common_config, elec_config = mini_configs(
        tmp_path,
        mini_data.years if summary_years is None else summary_years,
        aggregate_start_year=aggregate_start_year,
        capacity_expansion=True,
    )
    common_config.accounting = accounting
    return ElectricitySequencer().build_model(common_config, elec_config)


# This function is provided to develop the "expected" cost using standard discounting formulae
def _hand_dlc(
    accounting: AccountingConfig, overnight: float, vintage: int, payments: int, p_0: int
) -> float:
    """
    Loan on ``overnight``, re-amortized over the tech life and discounted one payment at a time.

    Payments are level, made at the end of each year, and discounted to the start of ``p_0``.

    Parameters
    ----------
    accounting : AccountingConfig
        Loan and discount settings.
    overnight : float
        Amount financed.
    vintage : int
        Year the loan begins.
    payments : int
        Number of payments counted.
    p_0 : int
        Year discounted to: the model's ``discount_base_year``.

    Returns
    -------
    float
        Sum of the discounted payments.
    """
    r, n, d = accounting.loan_rate, accounting.default_loan_life, accounting.discount_rate
    loan_payment = overnight * r / (1 - (1 + r) ** -n)
    # the whole loan's value at the vintage, spread over the tech life at the discount rate
    loan_value = sum(loan_payment * (1 + d) ** -k for k in range(1, n + 1))
    life = min(accounting.default_tech_life, accounting.lifetime_amortization_cap)
    payment = loan_value / sum((1 + d) ** -k for k in range(1, life + 1))
    first = vintage - p_0 + 1
    return sum(payment * (1 + d) ** -(first + k) for k in range(payments))


@pytest.mark.parametrize(
    ('accounting', 'payments'),
    [
        # the horizon ends in 2031, short of 5 payments for either vintage
        pytest.param(
            DEFAULT_ACCOUNTING_CONFIG.model_copy(update={'min_loan_payments': 5}),
            {2030: 5, 2031: 5},
            id='minimum_payments',
        ),
        # with a minimum of 1, payments run to the end of the horizon
        pytest.param(
            DEFAULT_ACCOUNTING_CONFIG.model_copy(update={'min_loan_payments': 1}),
            {2030: 2, 2031: 1},
            id='horizon',
        ),
        # a 3-year tech life has only 3 payments, whatever the minimum
        pytest.param(
            DEFAULT_ACCOUNTING_CONFIG.model_copy(
                update={'default_tech_life': 3, 'min_loan_payments': 5}
            ),
            {2030: 3, 2031: 3},
            id='tech_life',
        ),
        # the cap shortens an 80-year tech life to 3 years
        pytest.param(
            DEFAULT_ACCOUNTING_CONFIG.model_copy(
                update={
                    'default_tech_life': 80,
                    'lifetime_amortization_cap': 3,
                    'min_loan_payments': 5,
                }
            ),
            {2030: 3, 2031: 3},
            id='amortization_cap',
        ),
        # a loan shorter than the tech life does not limit the payments counted
        pytest.param(
            DEFAULT_ACCOUNTING_CONFIG.model_copy(
                update={'default_loan_life': 3, 'min_loan_payments': 5}
            ),
            {2030: 5, 2031: 5},
            id='short_loan',
        ),
    ],
)
def test_expansion_cost_is_discounted_loan_cost(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mini_data: MiniModelData,
    accounting: AccountingConfig,
    payments: dict[int, int],
) -> None:
    """Each build is charged the discounted payments of a loan for its overnight cost."""
    model = _build(monkeypatch, tmp_path, mini_data, accounting)
    assert set(BUILDS) <= set(model.capacity_builds)
    for key, var in model.capacity_builds.items():
        var.set_value(BUILDS.get(key, 0.0))

    assert value(model.discount_base_year) == 2030, 'costs are discounted to the first year'
    expected = sum(
        _hand_dlc(
            accounting,
            mw * CAPITAL_COST,
            vintage=key[3],
            payments=payments[key[3]],
            p_0=int(value(model.discount_base_year)),
        )
        for key, mw in BUILDS.items()
    )

    assert value(model.capacity_expansion_cost) == pytest.approx(expected)


@pytest.mark.parametrize(
    ('accounting', 'payments', 'rep_year_payments'),
    [
        # 2030-2031 holds 2 payments, short of the minimum of 5
        pytest.param(
            DEFAULT_ACCOUNTING_CONFIG.model_copy(update={'min_loan_payments': 5}),
            5,
            5,
            id='minimum_payments',
        ),
        # with a minimum of 1, payments run from 2030 through the end of the horizon
        pytest.param(
            DEFAULT_ACCOUNTING_CONFIG.model_copy(update={'min_loan_payments': 1}),
            2,
            1,
            id='horizon',
        ),
    ],
)
def test_aggregated_build_financed_from_block_start(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mini_data: MiniModelData,
    accounting: AccountingConfig,
    payments: int,
    rep_year_payments: int,
) -> None:
    """
    A build in 2031, standing for 2030-2031, is financed from 2030.

    ``payments`` counts the loan from 2030; ``rep_year_payments`` counts it as if it began in
    2031, the wrong answer the guard rules out.
    """
    model = _build(
        monkeypatch,
        tmp_path,
        mini_data,
        accounting,
        summary_years=[2031],
        aggregate_start_year=2030,
    )
    assert list(model.year) == [2031]
    assert model.weight_year[2031] == 2
    builds = {('R1', 'Solar', 1, 2031): 40.0, ('R2', 'Solar', 1, 2031): 100.0}
    assert set(model.capacity_builds) == set(builds)
    for key, var in model.capacity_builds.items():
        var.set_value(builds[key])

    overnight = sum(builds.values()) * CAPITAL_COST
    # costs are discounted to the start of the aggregation start year, 2030
    assert value(model.discount_base_year) == 2030
    expected = _hand_dlc(accounting, overnight, vintage=2030, payments=payments, p_0=2030)
    # guard: financing from the representative year instead would cost a different amount
    from_rep_year = _hand_dlc(
        accounting, overnight, vintage=2031, payments=rep_year_payments, p_0=2030
    )
    assert expected != pytest.approx(from_rep_year)

    assert value(model.capacity_expansion_cost) == pytest.approx(expected)


def test_myopic_window_finances_through_run_horizon(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mini_data: MiniModelData
) -> None:
    """A build in a myopic window holding only 2030 is paid through 2031, the run's last year."""
    accounting = DEFAULT_ACCOUNTING_CONFIG.model_copy(update={'min_loan_payments': 1})
    add_solar_expansion(mini_data)
    patch_loaders(monkeypatch, mini_data)
    common_config, elec_config = mini_configs(tmp_path, mini_data.years, capacity_expansion=True)
    common_config.accounting = accounting
    sequencer = ElectricitySequencer()
    _, params = sequencer.load_data(common_config, elec_config, window_years=[2030])
    model = sequencer.build_from_data(params)

    assert list(model.year) == [2030]
    assert value(model.discount_base_year) == 2030
    assert value(model.horizon_end_year) == 2031
    builds = {('R1', 'Solar', 1, 2030): 40.0, ('R2', 'Solar', 1, 2030): 100.0}
    assert set(model.capacity_builds) == set(builds)
    for key, var in model.capacity_builds.items():
        var.set_value(builds[key])

    overnight = sum(builds.values()) * CAPITAL_COST
    expected = _hand_dlc(accounting, overnight, vintage=2030, payments=2, p_0=2030)
    # guard: stopping at the window's own last year would count one payment
    window_only = _hand_dlc(accounting, overnight, vintage=2030, payments=1, p_0=2030)
    assert expected != pytest.approx(window_only)

    assert value(model.capacity_expansion_cost) == pytest.approx(expected)
