"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.6 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/28/26

Existing capacity locked by a planned retirement, and the capacity carried between myopic windows.

"""

import pandas as pd
import pytest

from cnems.models.electricity.param_data import ParamData

INDEX = ['region', 'tech', 'step', 'year']
GAS = ('R1', 'Gas', 1)


def capacity_frame(by_year: dict[int, float]) -> pd.DataFrame:
    """Build an ``available_capacity`` frame (plain columns) for one location."""
    return pd.DataFrame([(*GAS, y, mw) for y, mw in by_year.items()], columns=[*INDEX, 'mw'])


@pytest.mark.parametrize(
    ('existing', 'locked'),
    [
        pytest.param([100.0, 100.0, 100.0], {}, id='no drop'),
        pytest.param([100.0, 150.0, 150.0], {}, id='rise'),
        pytest.param([100.0, 70.0, 70.0], {2030: 30.0}, id='drop'),
        pytest.param([100.0, 60.0, 20.0], {2030: 80.0, 2031: 40.0}, id='two drops'),
        pytest.param([100.0, 0.0, 50.0], {2030: 100.0}, id='drop then rise'),
        pytest.param([50.0, 100.0, 70.0], {2031: 30.0}, id='rise then drop'),
    ],
)
def test_locked_capacity(existing: list[float], locked: dict[int, float]) -> None:
    """Locked MW are those above the lowest existing capacity still to come.

    EX 1:  'no drop' has NO planned retirements, so nothing locked
    EX 2:  'drop' retires 30 after the first year, so 30 is locked in 2030

    """
    years = [2030, 2031, 2032]
    frame = capacity_frame(dict(zip(years, existing, strict=True)))
    result = ParamData.find_locked_capacity(frame, {y: y for y in years})
    assert result == {(*GAS, y): mw for y, mw in locked.items()}


def test_locked_capacity_aggregated() -> None:
    """With aggregated years, the block averages are compared:  90 MW, then 40 MW."""
    frame = capacity_frame({2030: 100.0, 2031: 80.0, 2032: 40.0, 2033: 40.0})
    year_map = {2030: 2031, 2031: 2031, 2032: 2033, 2033: 2033}
    assert ParamData.find_locked_capacity(frame, year_map) == {(*GAS, 2031): 50.0}


def test_locked_capacity_empty() -> None:
    """No existing capacity locks nothing."""
    assert ParamData.find_locked_capacity(capacity_frame({}), {2030: 2030}) == {}


@pytest.mark.parametrize(('net', 'expected'), [(-40.0, 30.0), (25.0, 95.0), (-70.0 - 1e-6, 0.0)])
def test_add_carried_capacity(net: float, expected: float) -> None:
    """The net is added in each year; noise below zero is set to 0."""
    available = capacity_frame({2031: 70.0}).set_index(INDEX)
    total = ParamData.add_carried_capacity(available, {GAS: net}, years=[2031])
    assert total['mw'].to_dict() == pytest.approx({(*GAS, 2031): expected})


def test_add_carried_capacity_rejects_negative() -> None:
    """Retiring more than the existing capacity still there is an error, not a floor."""
    available = capacity_frame({2031: 70.0}).set_index(INDEX)
    with pytest.raises(ValueError, match='available capacity negative'):
        ParamData.add_carried_capacity(available, {GAS: -80.0}, years=[2031])
