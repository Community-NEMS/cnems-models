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
expansion cost is compared to the loan payments summed and discounted one at a time.  The number
of payments counted is given per case rather than derived, so the minimum-payment, horizon, and
loan-life limits are each checked against a hand count.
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

    Returns
    -------
    PowerModel
        The built model.
    """
    add_solar_expansion(mini_data)
    patch_loaders(monkeypatch, mini_data)
    common_config, elec_config = mini_configs(tmp_path, mini_data.years, capacity_expansion=True)
    common_config.accounting = accounting
    return ElectricitySequencer().build_model(common_config, elec_config)


def _hand_dlc(accounting: AccountingConfig, overnight: float, vintage: int, payments: int) -> float:
    """
    Loan payments on ``overnight`` from ``vintage``, discounted one at a time.

    Payments are level, made at the end of each year, and discounted to the start of
    ``currency_base_year``.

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

    Returns
    -------
    float
        Sum of the discounted payments.
    """
    r, n, d = accounting.loan_rate, accounting.default_loan_life, accounting.discount_rate
    payment = overnight * r / (1 - (1 + r) ** -n)
    first = vintage - accounting.currency_base_year + 1
    return sum(payment * (1 + d) ** -(first + k) for k in range(payments))


@pytest.mark.parametrize(
    ('accounting', 'payments'),
    [
        # the horizon ends in 2031, short of 5 payments for either vintage
        pytest.param(DEFAULT_ACCOUNTING_CONFIG, {2030: 5, 2031: 5}, id='minimum_payments'),
        # with a minimum of 1, payments run to the end of the horizon
        pytest.param(
            DEFAULT_ACCOUNTING_CONFIG.model_copy(update={'min_loan_payments': 1}),
            {2030: 2, 2031: 1},
            id='horizon',
        ),
        # a 3-year loan has only 3 payments, whatever the minimum
        pytest.param(
            DEFAULT_ACCOUNTING_CONFIG.model_copy(update={'default_loan_life': 3}),
            {2030: 3, 2031: 3},
            id='loan_life',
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

    expected = sum(
        _hand_dlc(accounting, mw * CAPITAL_COST, vintage=key[3], payments=payments[key[3]])
        for key, mw in BUILDS.items()
    )
    overnight = sum(mw * CAPITAL_COST for mw in BUILDS.values())

    assert value(model.capacity_expansion_cost) == pytest.approx(expected)
    # Not a general property: a fully counted 5% loan discounted at 3% costs more than overnight.
    # Here the 2030+ builds are discounted back to 2025, which keeps each case below it.
    assert value(model.capacity_expansion_cost) < overnight
