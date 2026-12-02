"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/2/26

Tests that the electricity model discounts its recurring costs:  each year-weighted objective term
carries ``discount_factor_year`` beside ``weight_year``.

The factor is the mean, over the calendar years a representative year stands for, of each year's
end-of-year discount to the start of the first calendar year represented
(``discount_base_year``).  Expected values are written out year by year at the default 3% discount
rate.
"""

import pyomo.environ as pyo
import pytest

from cnems.common.accounting.accounting_config import DEFAULT_ACCOUNTING_CONFIG

D = DEFAULT_ACCOUNTING_CONFIG.discount_rate


@pytest.mark.parametrize(
    ('build_kwargs', 'expected'),
    [
        # 2030 is the first model year:  2030 is discounted 1 year, 2031 two
        pytest.param({}, {2030: (1 + D) ** -1, 2031: (1 + D) ** -2}, id='no_aggregation'),
        # 2031 stands for 2030-2031; the base is the aggregation start year, 2030, so 2030 is
        # discounted 1 year and 2031 two:  the mean of (1 + d)^-1 and (1 + d)^-2
        pytest.param(
            {'summary_years': [2031], 'aggregate_start_year': 2030},
            {2031: ((1 + D) ** -1 + (1 + D) ** -2) / 2},
            id='aggregated',
        ),
    ],
)
def test_discount_factor_year(build_mini, build_kwargs: dict, expected: dict[int, float]) -> None:
    """``discount_factor_year`` matches the year-by-year discount of each block."""
    _, model = build_mini(**build_kwargs)
    assert dict(model.discount_factor_year.items()) == pytest.approx(expected)


def test_fom_cost_is_discounted(build_mini) -> None:
    """FOM in each year is its weighted cost times that year's discount factor."""
    sequencer, model = build_mini()
    sequencer.solve_model()

    expected = sum(
        pyo.value(model.weight_year[y])
        * (1 + D) ** -(y - 2030 + 1)
        * pyo.value(model.fom_cost[r, tech, step])
        * pyo.value(model.capacity_total[r, tech, step, y])
        for (r, tech, step, y) in model.capacity_total
    )
    # the base mini model:  100 MW of Gas at $10/MW-yr in 2 regions, in 2030 and 2031
    assert expected == pytest.approx(100 * 10 * 2 * ((1 + D) ** -1 + (1 + D) ** -2))
    assert pyo.value(model.fixed_om_cost) == pytest.approx(expected)
