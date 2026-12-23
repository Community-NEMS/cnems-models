"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  11/12/26

Tests for MyopicIndex and MyopicIndexer: forward generation, reversion, and end points.

Expected indexes are written as (status, base, step, last) tuples; included years are checked
separately where they matter.  Scenarios follow the examples in src/cnems/common/myopics/notes.md.
"""

import itertools

import pytest

from cnems.common.myopics.myopic_index import MyopicIndex, MyopicIndexer

# notes.md, example 1
YEARS_EX1 = [2030, 2031, 2032, 2036, 2038]
# notes.md, example 2
YEARS_EX2 = [2030, 2031, 2032, 2033, 2035, 2036, 2038]

Key = tuple[int | None, int, int | None, int]


def key(mi: MyopicIndex) -> Key:
    """Reduce an MI to (status, base, step, last) for compact comparison."""
    return mi.status_year, mi.base_year, mi.step_year, mi.last_year


def generate(years: list[int], view: int, step: int) -> list[MyopicIndex]:
    """The full forward sequence from a fresh indexer."""
    return list(MyopicIndexer(years, myopic_view=view, myopic_step=step))


def window(years: list[int], mi: MyopicIndex) -> tuple[int, ...]:
    """The analysis years in [base_year, last_year]."""
    return tuple(y for y in years if mi.base_year <= y <= mi.last_year)


# ---------------------------------------------------------------------------------------------
# MyopicIndexer: forward generation
# ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    'years, view, step, expected',
    [
        pytest.param(
            YEARS_EX1,
            3,
            1,
            [
                (None, 2030, 2031, 2032),
                (2030, 2031, 2032, 2036),
                (2031, 2032, 2036, 2038),
                (2032, 2036, 2038, 2038),
                (2036, 2038, None, 2038),
            ],
            id='notes_ex1_view3_step1',
        ),
        pytest.param(
            YEARS_EX2,
            3,
            3,
            [
                (None, 2030, 2033, 2032),
                (2032, 2033, 2038, 2036),
                (2036, 2038, None, 2038),
            ],
            id='notes_ex2_view3_step3',
        ),
        pytest.param(
            YEARS_EX1,
            1,
            1,
            [
                (None, 2030, 2031, 2030),
                (2030, 2031, 2032, 2031),
                (2031, 2032, 2036, 2032),
                (2032, 2036, 2038, 2036),
                (2036, 2038, None, 2038),
            ],
            id='view1_step1',
        ),
        pytest.param(
            YEARS_EX1,
            2,
            2,
            [
                (None, 2030, 2032, 2031),
                (2031, 2032, 2038, 2036),
                (2036, 2038, None, 2038),
            ],
            id='view2_step2_tiles',
        ),
        pytest.param(
            YEARS_EX1,
            10,
            10,
            [(None, 2030, None, 2038)],
            id='view_exceeds_horizon',
        ),
        pytest.param(
            [2030, 2031], 1, 1, [(None, 2030, 2031, 2030), (2030, 2031, None, 2031)], id='two_years'
        ),
    ],
)
def test_forward_sequence(years: list[int], view: int, step: int, expected: list[Key]):
    """The generated sequence matches, and every analysis year is covered."""
    mis = generate(years, view, step)
    assert [key(mi) for mi in mis] == expected
    for mi in mis:
        assert mi.included_analysis_years == window(years, mi)
    assert set().union(*(mi.included_analysis_years for mi in mis)) == set(years)


@pytest.mark.parametrize('view', [1, 2, 3, 4, 7, 9])
@pytest.mark.parametrize('step_frac', [0.0, 0.5, 1.0])
def test_forward_invariants(view: int, step_frac: float):
    """For any view/step, each base is the prior step year and the view never exceeds `view`."""
    step = max(1, round(view * step_frac))
    mis = generate(YEARS_EX2, view, step)

    assert mis[0].status_year is None
    assert mis[0].base_year == YEARS_EX2[0]
    assert mis[-1].last_year == YEARS_EX2[-1]
    assert mis[-1].step_year is None
    for prev, cur in itertools.pairwise(mis):
        assert cur.base_year == prev.step_year
        assert cur.status_year == YEARS_EX2[YEARS_EX2.index(cur.base_year) - 1]
    for mi in mis:
        assert len(mi.included_analysis_years) <= view


def test_unsorted_years_sorted_on_intake():
    """Analysis years are sorted on intake, so input order does not matter."""
    shuffled = [2036, 2030, 2038, 2032, 2031]
    mis = list(MyopicIndexer(shuffled, myopic_view=3, myopic_step=1))
    assert [key(mi) for mi in mis] == [key(mi) for mi in generate(YEARS_EX1, 3, 1)]


@pytest.mark.parametrize(
    'view, step',
    [(2, 3), (0, 1), (1, 0), (3, -1)],
    ids=['step_gt_view', 'view_zero', 'step_zero', 'step_negative'],
)
def test_bad_view_step_raises(view: int, step: int):
    """View must be >= step and step must be >= 1."""
    with pytest.raises(ValueError):
        MyopicIndexer(YEARS_EX1, myopic_view=view, myopic_step=step)


@pytest.mark.parametrize('years', [[], [2030]], ids=['empty', 'single_year'])
def test_too_few_years_raises(years: list[int]):
    """An indexer needs at least two analysis years."""
    with pytest.raises(ValueError):
        MyopicIndexer(years)


# ---------------------------------------------------------------------------------------------
# MyopicIndex.revert
# ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    'years, view, step, position, chain',
    [
        pytest.param(
            YEARS_EX2,
            3,
            3,
            1,
            [
                (2031, 2032, 2038, 2036),  # notes.md example 2, MI[2]
                (2030, 2031, 2038, 2036),
                (None, 2030, 2038, 2036),
            ],
            id='notes_ex2_to_origin',
        ),
        pytest.param(
            YEARS_EX1,
            3,
            1,
            2,
            [
                (2030, 2031, 2036, 2038),
                (None, 2030, 2036, 2038),
            ],
            id='ex1_view3_step1_to_origin',
        ),
        pytest.param(
            YEARS_EX1,
            3,
            1,
            4,
            [
                (2032, 2036, None, 2038),
                (2031, 2032, None, 2038),
                (2030, 2031, None, 2038),
                (None, 2030, None, 2038),
            ],
            id='final_mi_to_origin',
        ),
        pytest.param(
            YEARS_EX1,
            1,
            1,
            1,
            [(None, 2030, 2032, 2031)],
            id='view1_widens_window',
        ),
    ],
)
def test_revert_chain(years: list[int], view: int, step: int, position: int, chain: list[Key]):
    """Repeated reverts walk status/base back one year at a time, then stop at the origin."""
    mi: MyopicIndex | None = generate(years, view, step)[position]
    for i, expected in enumerate(chain):
        assert mi is not None
        mi = mi.revert()
        assert mi is not None, f'revert {i} returned None'
        assert key(mi) == expected, f'revert {i}: {key(mi)} != {expected}'
        assert mi.included_analysis_years == window(years, mi)
    assert mi is not None
    assert mi.revert() is None


def test_next_mi_resumes_at_reverted_step_year():
    """After a revert, the next MI starts at the reverted step year (notes.md example 2)."""
    mis = generate(YEARS_EX2, 3, 3)
    rev = mis[1].revert()
    assert rev is not None
    assert mis[2].base_year == rev.step_year


@pytest.mark.parametrize('view, step', [(1, 1), (3, 1), (3, 3)])
def test_revert_first_mi_returns_none(view: int, step: int):
    """The first MI is already at the origin, so it cannot be reverted."""
    assert generate(YEARS_EX1, view, step)[0].revert() is None


def test_revert_status_not_in_all_years_raises():
    """A status year missing from ``_all_years`` cannot be located for reversion."""
    mi = MyopicIndex(
        status_year=2029,
        base_year=2030,
        step_year=2031,
        last_year=2030,
        included_analysis_years=(2030,),
        _all_years=(2030, 2031),
    )
    with pytest.raises(ValueError):
        mi.revert()


def test_myopic_index_hashable():
    """Indexes are hashable and equal by value, so they can key a dict or set."""
    mis = generate(YEARS_EX2, 3, 3)
    again = generate(YEARS_EX2, 3, 3)
    lookup = {mi: i for i, mi in enumerate(mis)}
    assert [lookup[mi] for mi in again] == list(range(len(mis)))
    rev = mis[1].revert()
    assert rev is not None
    assert rev not in lookup
    assert hash(rev) == hash(again[1].revert())


# ---------------------------------------------------------------------------------------------
# MyopicIndex validation
# ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    'kwargs',
    [
        {
            'base_year': 2030,
            'last_year': 2031,
            'included_analysis_years': (2031, 2030),
        },
        {
            'base_year': 2031,
            'last_year': 2032,
            'included_analysis_years': (2030, 2032),
        },
        {
            'status_year': 2030,
            'base_year': 2030,
            'last_year': 2031,
            'included_analysis_years': (2030, 2031),
        },
        {
            'base_year': 2030,
            'last_year': 2031,
            'included_analysis_years': (2030, 2032),
        },
        {
            'base_year': 2030,
            'last_year': 2031,
            'included_analysis_years': (2030, 2031),
            '_all_years': (2031, 2030, 2032),
        },
        {
            'base_year': 2030,
            'last_year': 2033,
            'included_analysis_years': (2030, 2033),
        },
    ],
    ids=[
        'unsorted',
        'base_mismatch',
        'status_not_before_base',
        'last_mismatch',
        'all_years_unsorted',
        'included_not_in_all_years',
    ],
)
def test_myopic_index_validation(kwargs: dict):
    """MyopicIndex rejects inconsistent year assignments."""
    full = {'status_year': None, 'step_year': None, '_all_years': (2030, 2031, 2032)} | kwargs
    with pytest.raises(ValueError):
        MyopicIndex(**full)


@pytest.mark.parametrize(
    'included, all_years',
    [([2030, 2031], (2030, 2031)), ((2030, 2031), [2030, 2031])],
    ids=['included_list', 'all_years_list'],
)
def test_myopic_index_requires_tuples(
    included: list[int] | tuple[int, ...], all_years: list[int] | tuple[int, ...]
):
    """Year collections must be tuples, which keeps the index hashable."""
    with pytest.raises(TypeError, match='must be a tuple'):
        MyopicIndex(
            status_year=None,
            base_year=2030,
            step_year=None,
            last_year=2031,
            included_analysis_years=included,  # type: ignore[arg-type]
            _all_years=all_years,  # type: ignore[arg-type]
        )
