"""
Created as part of the C-NEMS Project.

Written by:  Sauleh Siddiqui
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  sauleh@american.edu
Created on:  12/24/26

Regional build bans:  a function that turns the raw ``regional_build_ban`` read
into the (region, tech, step) locations where the run may not build.  Every problem found in the
table is collected and raised as a single ``ValueError``.
"""

import logging
from collections.abc import Collection, Mapping

logger = logging.getLogger(__name__)

type BuildLocation = tuple[str, str, int]
"""(region, tech, step)"""


def resolve_build_bans(
    raw: Mapping[BuildLocation, float],
    techs: Collection[str],
    buildable: Collection[tuple[str, int]],
    regions: Collection[str],
    domestic: Collection[str],
    region_analyze: Collection[str],
) -> frozenset[BuildLocation]:
    """Check the ``regional_build_ban`` rows and return the banned locations in the run.

    A row with ``is_banned`` 1 stops new builds at its (region, tech, step); a row with 0 has no
    effect.  Rows for a known region that the region filter excludes are skipped (logged at INFO).

    Parameters
    ----------
    raw : Mapping[BuildLocation, float]
        ``(region, tech, step) -> is_banned``, as read.
    techs : Collection[str]
        every tech in tech.csv.
    buildable : Collection[tuple[str, int]]
        the (tech, step) pairs flagged buildable in tech_build.csv.
    regions : Collection[str]
        every region in region.csv.
    domestic : Collection[str]
        the domestic regions; bans apply only to these.
    region_analyze : Collection[str]
        the regions in the run.

    Returns
    -------
    frozenset[BuildLocation]
        the banned (region, tech, step) locations in ``region_analyze``.

    Raises
    ------
    ValueError
        if there are no rows, or listing every row with an unknown or international region, an
        unknown tech, a (tech, step) not flagged buildable, or an ``is_banned`` other than 0 or 1.
    """
    if not raw:
        msg = 'build_bans is set, but no regional build bans were found'
        logger.error(msg)
        raise ValueError(msg)

    buildable_pairs = set(buildable)
    banned: set[BuildLocation] = set()
    errors = []
    for (region, tech, step), is_banned in raw.items():
        row = f'row {(region, tech, step)}'
        problems = []
        if region not in regions:
            problems.append(f'unknown region {region!r}')
        elif region not in domestic:
            problems.append(f'region {region!r} is not domestic')
        if tech not in techs:
            problems.append(f'unknown tech {tech!r}')
        elif (tech, step) not in buildable_pairs:
            problems.append(f'(tech, step) {(tech, step)} is not buildable in tech_build.csv')
        if is_banned not in (0.0, 1.0):
            problems.append(f'is_banned {is_banned} is not 0 or 1')
        if problems:
            errors.append(f'{row}: ' + '; '.join(problems))
            continue

        if region not in region_analyze:
            logger.info('Build ban %s: region %s is not in this run; skipped', row, region)
            continue
        if is_banned:
            banned.add((region, tech, step))

    if errors:
        for error in errors:
            logger.error('regional_build_ban: %s', error)
        raise ValueError(
            f'{len(errors)} problem(s) in regional_build_ban:\n  ' + '\n  '.join(errors)
        )
    logger.info('Regional build bans in this run: %s', sorted(banned))
    return frozenset(banned)
