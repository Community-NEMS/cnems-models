"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  9/18/26

Tests for CommonConfig.make_scenario_dir, which redirects a run to a new scenario
name rather than writing fresh results on top of an earlier run's output.
"""

import logging

import pytest
from pydantic import ValidationError

from cnems.common.accounting.accounting_config import DEFAULT_ACCOUNTING_CONFIG
from cnems.common.common_config import CommonConfig

BASE_SCENARIO = 'mock_scenario'


@pytest.fixture
def config_kwargs(tmp_path):
    """Minimal valid ``CommonConfig`` kwargs rooted in ``tmp_path``.

    ``check_paths`` joins the configured paths onto ``PROJECT_ROOT``; absolute paths survive that
    join unchanged, so the temp directory stays the run's output root.
    """
    (tmp_path / 'residential').mkdir()
    return {
        'mode': 'standalone',
        'models_to_run': ['electricity'],
        'common_data_path': tmp_path / 'input',
        'residential_data_path': tmp_path / 'residential',
        'output_path': tmp_path / 'output',
        'scenario_name': BASE_SCENARIO,
        'temporal_resolution': 'default',
        'aggregate_start_year': None,
        'summary_years': [2025],
    }


def test_unused_scenario_name_is_kept(config_kwargs):
    """An unclaimed scenario name is used as-is for the output folder."""
    config = CommonConfig(**config_kwargs)
    folder = config.make_scenario_dir()

    assert config.scenario_name == BASE_SCENARIO
    assert folder == config.output_folder == config.output_path / BASE_SCENARIO
    assert folder.is_dir()


def test_output_folder_requires_make_scenario_dir(config_kwargs):
    """Reading ``output_folder`` before ``make_scenario_dir`` raises and creates nothing."""
    config = CommonConfig(**config_kwargs)

    with pytest.raises(RuntimeError, match='make_scenario_dir'):
        _ = config.output_folder
    assert not (config.output_path / BASE_SCENARIO).exists()


def test_second_make_scenario_dir_call_raises(config_kwargs):
    """A config claims one folder; a repeat call raises rather than claiming another."""
    config = CommonConfig(**config_kwargs)
    folder = config.make_scenario_dir()

    with pytest.raises(RuntimeError, match='already created'):
        config.make_scenario_dir()
    assert config.output_folder == folder
    assert not (config.output_path / f'{BASE_SCENARIO}_1').exists()


def test_back_to_back_configs_reserve_distinct_dirs(config_kwargs):
    """Each config claims its own folder; ``scenario_name`` stays as given."""
    first = CommonConfig(**config_kwargs)
    first.make_scenario_dir()
    second = CommonConfig(**config_kwargs)
    second.make_scenario_dir()

    assert first.output_folder.name == BASE_SCENARIO
    assert second.output_folder.name == f'{BASE_SCENARIO}_1'
    assert first.scenario_name == second.scenario_name == BASE_SCENARIO


def test_non_directory_occupant_is_skipped(config_kwargs):
    """A plain file holding the scenario name also counts as taken."""
    output_path = config_kwargs['output_path']
    output_path.mkdir(parents=True)
    (output_path / BASE_SCENARIO).touch()

    config = CommonConfig(**config_kwargs)
    config.make_scenario_dir()

    assert config.output_folder.name == f'{BASE_SCENARIO}_1'
    assert (output_path / BASE_SCENARIO).is_file()


@pytest.mark.parametrize('taken', [1, 2, 3])
def test_existing_scenario_dir_is_enumerated(config_kwargs, caplog, capsys, taken):
    """A taken scenario folder pushes the run to the next free ``<base>_<n>`` folder."""
    output_path = config_kwargs['output_path']
    existing = [BASE_SCENARIO] + [f'{BASE_SCENARIO}_{n}' for n in range(1, taken)]
    for name in existing:
        (output_path / name / 'electricity').mkdir(parents=True)
        (output_path / name / 'electricity' / 'stale.csv').touch()

    config = CommonConfig(**config_kwargs)
    with caplog.at_level(logging.DEBUG, logger='cnems.common.common_config'):
        config.make_scenario_dir()

    assert config.scenario_name == BASE_SCENARIO
    assert config.output_folder == output_path / f'{BASE_SCENARIO}_{taken}'
    # the redirect is announced on stderr only, never logged
    assert f'{BASE_SCENARIO}_{taken}' in capsys.readouterr().err
    assert not caplog.records
    # the chosen folder is created empty, and every earlier run is left intact
    assert not any(config.output_folder.iterdir())
    for name in existing:
        assert (output_path / name / 'electricity' / 'stale.csv').is_file()


@pytest.mark.parametrize(
    ('overrides', 'aggregated', 'base_year'),
    [
        # gaps between summary years are aggregated from the start year
        ({'aggregate_start_year': 2023, 'summary_years': [2025, 2030]}, True, 2023),
        # a start year before sequential summary years opens a leading block
        ({'aggregate_start_year': 2030, 'summary_years': [2031]}, True, 2030),
        ({'aggregate_start_year': 2024, 'summary_years': [2025, 2026]}, True, 2024),
        # sequential summary years without a start year are not aggregated
        ({'aggregate_start_year': None, 'summary_years': [2025]}, False, 2025),
        ({'summary_years': [2025, 2026, 2027]}, False, 2025),
    ],
    ids=['gapped', 'single_with_start', 'sequential_with_start', 'single', 'sequential'],
)
def test_year_aggregation_settings_accepted(
    config_kwargs, overrides, aggregated: bool, base_year: int
):
    """Aggregation follows from the years; costs run from the first year to the last."""
    config = CommonConfig(**(config_kwargs | overrides))
    assert config.summary_years == overrides['summary_years']
    assert config.aggregate_years is aggregated
    assert config.discount_base_year == base_year
    assert config.horizon_end_year == overrides['summary_years'][-1]


@pytest.mark.parametrize(
    'overrides,match',
    [
        ({'aggregate_start_year': None, 'summary_years': [2025, 2030]}, 'not sequential'),
        ({'aggregate_start_year': 2025, 'summary_years': [2025, 2030]}, 'must precede'),
        ({'aggregate_start_year': 2026, 'summary_years': [2025, 2030]}, 'must precede'),
        ({'aggregate_start_year': 2025, 'summary_years': [2025]}, 'must precede'),
        ({'aggregate_years': True}, 'no longer a setting'),
        ({'aggregate_years': False}, 'no longer a setting'),
    ],
    ids=[
        'gapped_no_start',
        'start_equal',
        'start_after',
        'sequential_start_equal',
        'agg_switch_true',
        'agg_switch_false',
    ],
)
def test_year_aggregation_settings_rejected(config_kwargs, caplog, overrides, match):
    """Invalid year-aggregation settings raise a validation error and log the problem."""
    with (
        caplog.at_level(logging.ERROR, logger='cnems.common.common_config'),
        pytest.raises(ValidationError, match=match),
    ):
        CommonConfig(**(config_kwargs | overrides))
    assert any(match in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize(
    'summary_years,match',
    [
        ([], 'at least one year'),
        ([2030, 2025], 'ascending without repeats'),
        ([2025, 2025, 2030], 'ascending without repeats'),
    ],
    ids=['empty', 'unsorted', 'repeated'],
)
def test_summary_years_rejected(config_kwargs, summary_years, match):
    """Summary years must be given, ascending, and without repeats."""
    overrides = {'aggregate_start_year': 2020, 'summary_years': summary_years}
    with pytest.raises(ValidationError, match=match):
        CommonConfig(**(config_kwargs | overrides))


@pytest.mark.parametrize(
    'overrides,match',
    [
        ({'summary_years': [2025, 2026]}, r'requires a \[common.myopic\] table'),
        ({'summary_years': [2025], 'myopic': {'view': 1, 'step': 1}}, 'at least two'),
    ],
    ids=['no_myopic_table', 'one_summary_year'],
)
def test_myopic_settings_rejected(config_kwargs, overrides, match):
    """A myopic run needs its settings table and more than one summary year.

    The objective of this test is to show that a ``standalone myopic`` config is refused up front
    when it has no ``[common.myopic]`` table, or has a single summary year to step through.
    """
    with pytest.raises(ValidationError, match=match):
        CommonConfig(**(config_kwargs | {'mode': 'standalone myopic'} | overrides))


# —————————————————————————————————————————————————————————————————— Accounting

CUSTOM_ACCOUNTING = {
    'currency_base_year': 2030,
    'default_loan_life': 15,
    'default_tech_life': 25,
    'lifetime_amortization_cap': 35,
    'loan_rate': 0.07,
    'min_loan_payments': 3,
    'discount_rate': 0.04,
}


def test_accounting_defaults_to_a_copy(config_kwargs):
    """Without an ``accounting`` entry, each config gets its own copy of the defaults."""
    first = CommonConfig(**config_kwargs)
    second = CommonConfig(**config_kwargs)
    assert first.accounting == DEFAULT_ACCOUNTING_CONFIG
    assert first.accounting is not DEFAULT_ACCOUNTING_CONFIG
    assert first.accounting is not second.accounting

    first.accounting.loan_rate = 0.09
    assert DEFAULT_ACCOUNTING_CONFIG.loan_rate != 0.09
    assert second.accounting == DEFAULT_ACCOUNTING_CONFIG


def test_accounting_overrides_defaults(config_kwargs):
    """A full ``accounting`` dict replaces the defaults."""
    config = CommonConfig(**config_kwargs, accounting=CUSTOM_ACCOUNTING)
    assert config.accounting.model_dump() == CUSTOM_ACCOUNTING


@pytest.mark.parametrize(
    'override',
    [
        pytest.param({'loan_rate': 5}, id='percent_loan_rate'),
        pytest.param({'min_loan_payments': 0}, id='zero_min_payments'),
        pytest.param({'lifetime_amortization_cap': 0}, id='zero_amortization_cap'),
        pytest.param({'discount_rate': None}, id='missing_value'),
        pytest.param({'discount_rate': -0.01}, id='negative_discount_rate'),
        pytest.param({'loan_rate': -0.01}, id='negative_loan_rate'),
    ],
)
def test_accounting_invalid_values_raise(config_kwargs, override):
    """Nested ``AccountingConfig`` validation runs when ``CommonConfig`` is built."""
    with pytest.raises(ValidationError):
        CommonConfig(**config_kwargs, accounting={**CUSTOM_ACCOUNTING, **override})


@pytest.mark.parametrize(('tech_life', 'expected'), [(39, 39), (40, 40), (80, 40)])
def test_amortization_life_is_capped(tech_life, expected):
    """A tech life is used as given up to ``lifetime_amortization_cap``."""
    accounting = DEFAULT_ACCOUNTING_CONFIG.model_copy(update={'lifetime_amortization_cap': 40})
    assert accounting.amortization_life(tech_life) == expected


@pytest.mark.parametrize('rate_field', ['discount_rate', 'loan_rate'])
def test_accounting_zero_rate_allowed(config_kwargs, rate_field):
    """A zero rate is valid:  undiscounted costs, or interest-free loans."""
    config = CommonConfig(**config_kwargs, accounting={**CUSTOM_ACCOUNTING, rate_field: 0.0})
    assert getattr(config.accounting, rate_field) == 0.0


def test_accounting_partial_table_raises(config_kwargs):
    """A partial ``accounting`` table is rejected rather than filled from the defaults."""
    with pytest.raises(ValidationError):
        CommonConfig(**config_kwargs, accounting={'loan_rate': 0.06})


def test_accounting_from_toml(config_kwargs, tmp_path):
    """A ``[common.accounting]`` table is parsed by ``CommonConfig.from_toml``."""
    lines = ['[common]']
    # TOML has no null; aggregate_start_year defaults to None, so leave it out
    for key, value in config_kwargs.items():
        if value is None:
            continue
        if isinstance(value, bool):
            lines.append(f'{key} = {str(value).lower()}')
        elif isinstance(value, (int, list)):
            lines.append(f'{key} = {value!r}')
        else:
            lines.append(f"{key} = '{value}'")
    lines.append('[common.accounting]')
    lines.extend(f'{key} = {value}' for key, value in CUSTOM_ACCOUNTING.items())
    lines.append('[other_section]')
    lines.append('flag = true')
    path = tmp_path / 'config.toml'
    path.write_text('\n'.join(lines))

    config, remainder = CommonConfig.from_toml(path)
    assert config.accounting.model_dump() == CUSTOM_ACCOUNTING
    assert remainder == {'other_section': {'flag': True}}


def test_database_path_resolves_under_output_path(config_kwargs, tmp_path):
    """A relative ``database_path`` (the default included) lands under ``output_path``."""
    default = CommonConfig(**config_kwargs)
    assert default.database_path == default.output_path / 'cnems_db.sqlite'

    nested = CommonConfig(**config_kwargs | {'database_path': 'db/results.sqlite'})
    assert nested.database_path == nested.output_path / 'db' / 'results.sqlite'


def test_absolute_database_path_is_kept(config_kwargs, tmp_path):
    """An absolute ``database_path`` is kept, so re-validating a config leaves it unchanged."""
    path = tmp_path / 'elsewhere' / 'results.sqlite'
    config = CommonConfig(**config_kwargs | {'database_path': path})
    assert config.database_path == path
    assert CommonConfig.model_validate(config.model_dump()).database_path == path
