"""Exercise the capacity switch, legacy price inputs and separate benchmark clocks.

Created as part of the C-NEMS Project.
Written by:  Codex
Written with:  GPT-6 (OpenAI)
Contact:  C-NEMS maintainers (see .github/CODEOWNERS)
Created on:  12/7/26
"""

from pathlib import Path

import pytest
from pydantic import ValidationError
from pyomo.environ import value

from cnems.common import integrated_model_sequencer
from cnems.common.common_config import parse_config_file
from cnems.definitions import PROJECT_ROOT
from cnems.models.natural_gas.ng_config import NGConfig
from cnems.models.natural_gas.sequencer import NGSequencer
from cnems.tools.analysis import benchmark_ng_expansion

INPUT = Path('input/natural_gas')
PRICES = {'capacity_cost_per_mmbtu': 0.10, 'operating_cost_per_mmbtu': 3.0}
REGION = 'east_south_central'


@pytest.mark.parametrize('mode', ['fixed_q0', 'linear', 'qshift'])
def test_switch_selects_equations_and_prices(mode):
    """Keep both price sets present and verify that only the selected economics apply."""
    common, sections = parse_config_file(
        PROJECT_ROOT / 'run_configs/linear_expansion_ng_config.toml'
    )
    common.summary_years = [2025]
    settings = sections['natural_gas'] | {
        'capacity_formulation': mode,
        'region_filter': [REGION],
        'qshift_cost_per_mmbtu': 7.0,
    }
    model = NGSequencer().build_model(common, NGConfig(**settings))
    key = REGION, 2025
    assert model.capacity_formulation == mode
    assert model.expansion_enabled == (mode != 'fixed_q0')
    assert model.linear_expansion_enabled == (mode == 'linear')
    assert model.qshift_enabled == (mode == 'qshift')
    assert (model.component('step_cost_con') is not None) == (mode == 'qshift')
    assert (model.component('expansion_production') is not None) == (mode == 'linear')
    if model.expansion_enabled:
        model.expansion_in_service[key].set_value(5.0)
        expected_price = 7.0 if mode == 'qshift' else 0.10
        assert value(model.annual_expansion_cost[key]) == pytest.approx(
            expected_price * 5 * value(model.bcf_to_mmbtu)
        )
    shift = 5.0 if mode == 'qshift' else 0.0
    assert value(model.effective_q0[key]) == pytest.approx(value(model.q0[key]) + shift)


@pytest.mark.parametrize(
    ('prices', 'mode'),
    [
        ({}, 'fixed_q0'),
        ({'qshift_cost_per_mmbtu': 0.0}, 'qshift'),
        ({'linear_expansion': PRICES}, 'linear'),
    ],
)
def test_legacy_formulation_choice(prices, mode):
    """Older files still infer their version, including a zero investment price."""
    assert NGConfig(input_path=INPUT, **prices).selected_formulation == mode


@pytest.mark.parametrize(
    ('mode', 'required'),
    [
        ('unknown', 'Unknown capacity_formulation'),
        ('qshift', 'qshift_cost_per_mmbtu'),
        ('linear', 'linear_expansion'),
    ],
)
def test_invalid_formulation_settings(mode, required):
    """Report an unrecognized mode or a missing price before constructing a model."""
    with pytest.raises(ValidationError, match=required):
        NGConfig(input_path=INPUT, capacity_formulation=mode)


def test_benchmark_clocks_are_independent(monkeypatch):
    """Give construction, solve and result collection distinct durations on a real solve."""
    common, sections = parse_config_file(PROJECT_ROOT / 'run_configs/basic_ng_config.toml')
    common.summary_years = [2025]
    config = NGConfig(**sections['natural_gas'], region_filter=[REGION])
    build_clock = iter([0.0, 20.0, 30.0, 33.0])
    solve_clock = iter([0.0, 21.0, 25.0, 100.0, 107.0, 118.0])
    monkeypatch.setattr(benchmark_ng_expansion, 'perf_counter', build_clock.__next__)
    monkeypatch.setattr(integrated_model_sequencer, 'perf_counter', solve_clock.__next__)
    (sample,) = benchmark_ng_expansion.timed_solves(common, config, 'highs', repeats=1)
    assert sample.build_seconds == 3.0
    assert sample.solve_seconds == 7.0
