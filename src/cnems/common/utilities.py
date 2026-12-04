"""A gathering of utility functions for dealing with model interconnectivity."""

import argparse
from collections.abc import Collection, Sequence
from datetime import datetime
from logging import getLogger
from pathlib import Path

import numpy as np
import pandas as pd

# Establish logger
logger = getLogger(__name__)


def get_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse the command-line arguments for the ``cnems`` CLI (``cnems.main.cli``).

    Parameters
    ----------
    argv : Sequence[str] | None, optional
        Arguments to parse; ``None`` (default) parses ``sys.argv[1:]``.

    Returns
    -------
    argparse.Namespace
        ``config_path`` (``Path | None``) and ``debug`` (``bool``).
    """
    parser = argparse.ArgumentParser(
        description="Build and run the models as set in a run config file.  The config's "
        '[common] mode selects standalone or integrated runs, and models_to_run selects the '
        'models run standalone.',
    )
    parser.add_argument(
        'config_path',
        type=Path,
        nargs='?',
        default=None,
        help='path to the run config file (TOML or JSON)',
    )
    parser.add_argument('--debug', action='store_true', help='run in debug mode')
    return parser.parse_args(argv)


def scale_load(data_root):
    """Scales the base-year load out to every model year.

    Reads in base_load.csv (load in MWh for all regions/hours for first year) and load_scalar.csv (a
    multiplier for all model years). Merges the data and multiplies the load by the scalar to
    generate new load estimates for all model years.

    Returns
    -------
    pandas.core.frame.DataFrame
        dataframe that contains load for all regions/years/hours
    """
    # combine first year baseload data with scalar data for all years
    baseload = pd.read_csv(data_root / 'base_load.csv').rename(columns={'base_load_mwh': 'Load'})
    scalar = pd.read_csv(data_root / 'load_scalar.csv').rename(
        columns={'load_scalar_frac': 'scalar'}
    )
    df = pd.merge(scalar, baseload, how='cross')

    # scale load in each year by scalar
    df['Load'] = round(df['Load'] * df['scalar'], 3)
    df = df.drop(columns=['scalar'])

    # reorder columns
    df = df[['region', 'year', 'hour', 'Load']]
    # convert region names to strings
    df['region'] = df['region'].astype(str)
    return df


def scale_load_with_enduses(data_root: Path, regions: Collection[str]) -> pd.DataFrame:
    """Scales the base-year load out to every model year using per-enduse scalars.

    Reads base_load.csv (MWh by region/hour in the base year), enduse_base_share.csv (each
    enduse's share of base-year demand), enduse_scalar.csv (annual growth by year/enduse, as a
    fraction of that enduse's base load) and enduse_shape.csv (each enduse's share of its annual
    load in each hour).  The future load is

    ``Load[r, h, y] = base[r, h] + total[r] * F[y, h]``,
    ``F[y, h] = sum_e scalar[y, e] * base_share[e] * shape[e, h]``

    where ``total[r]`` is the region's annual base load.  ``F`` is region-independent, so it is
    one (year x enduse) @ (enduse x hour) product rather than a merge across every
    enduse/year/region/hour combination.

    Parameters
    ----------
    data_root : Path
        Directory holding the four CSVs.
    regions : Collection[str]
        Regions to keep.

    Returns
    -------
    pandas.DataFrame
        Columns ``region, year, hour, Load``: every base-load row (in file order), repeated for
        each year in ascending order.  Empty if ``regions`` is empty.

    Raises
    ------
    ValueError
        If the end uses in enduse_base_share.csv are empty or differ from those in
        enduse_scalar.csv, or if a base-load hour is missing from enduse_shape.csv.
    """
    tic = datetime.now().astimezone()

    if len(regions) == 0:
        logger.warning('No regions specified, returning empty Load DataFrame when scaling end uses')
        return pd.DataFrame()

    # share of total base load that is assigned to each enduse cat
    base_share = pd.read_csv(data_root / 'enduse_base_share.csv').set_index('enduse_cat')[
        'enduse_base_share_frac'
    ]
    enduses = base_share.index

    # annual incremental growth (fraction of the enduse's base load): year x enduse
    scalar = pd.read_csv(data_root / 'enduse_scalar.csv')
    share_enduses = set(enduses)
    scalar_enduses = set(scalar['enduse_cat'])
    if not share_enduses:
        raise ValueError('enduse_base_share.csv lists no end uses')
    if share_enduses != scalar_enduses:
        raise ValueError(
            'End uses differ between enduse_base_share.csv and enduse_scalar.csv; '
            f'only in base share: {sorted(share_enduses - scalar_enduses)}, '
            f'only in scalar: {sorted(scalar_enduses - share_enduses)}'
        )
    scalar = (
        scalar.pivot(index='year', columns='enduse_cat', values='enduse_scalar_frac')
        .reindex(columns=enduses)
        .fillna(0.0)
    )

    # each enduse's share of its annual load by hour: enduse x hour
    shape = (
        pd.read_csv(data_root / 'enduse_shape.csv')
        .pivot(index='enduse_cat', columns='hour', values='enduse_shape_frac')
        .reindex(index=enduses)
        .fillna(0.0)
    )

    # hourly increment as a fraction of the region's annual base load: year x hour
    frac = (scalar.to_numpy() * base_share.to_numpy()) @ shape.to_numpy()

    load = pd.read_csv(data_root / 'base_load.csv').rename(columns={'base_load_mwh': 'Load'})
    load['region'] = load['region'].astype(str)
    load = load[load['region'].isin(regions)].reset_index(drop=True)

    hour_pos = shape.columns.get_indexer(pd.Index(load['hour']))
    if (hour_pos < 0).any():
        missing = sorted(set(load['hour'][hour_pos < 0]))
        raise ValueError(f'base_load hours missing from enduse_shape.csv: {missing[:10]}')
    region_total = load['region'].map(load.groupby('region')['Load'].sum()).to_numpy()

    # (base-load row) x year, raveled row-major so each row's years are contiguous
    future = load['Load'].to_numpy()[:, None] + region_total[:, None] * frac[:, hour_pos].T
    years = scalar.index.to_numpy()
    n_years = len(years)
    out = pd.DataFrame(
        {
            'region': load['region'].repeat(n_years).to_numpy(),
            'year': np.tile(years, len(load)),
            'hour': load['hour'].repeat(n_years).to_numpy(),
            'Load': future.ravel(),
        }
    )

    toc = datetime.now().astimezone()
    logger.info(f'Time to scale load: {(toc - tic).total_seconds():0.2f} sec')

    return out
