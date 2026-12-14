"""Standalone Golombek supply experiment for the C-NEMS gas network.

Copied from ng_model.py. The regional balances, transport, gathering, storage, trade and
LNG demand use the same equations. Domestic production and capacity investment follow
Huppmann (2012), corrected version, section 2, equations (1) and (3a–c).
Source: https://d-nb.info/1192758153/34#page=7

For annual production q and capacity K, C = (alpha + gamma) q + beta q²
+ gamma (K - q) log(1 - q/K). Investment enters K one model period after the decision.
The trial charges installed additions annually using C-NEMS period discount weights.
Regional shape coefficients are illustrative and anchored to the input reference prices.

Created as part of the C-NEMS Project.
Written by:  C-NEMS contributors and Codex
Written with:  GPT-6 (OpenAI)
Contact:  C-NEMS maintainers (see .github/CODEOWNERS)
Created on:  12/7/26
"""

import argparse
import logging
from collections import defaultdict
from collections.abc import Iterable
from math import log1p
from pathlib import Path
from time import perf_counter
from typing import cast

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pyomo.core.base.set import SetProduct
from pyomo.environ import (
    ConcreteModel,
    Constraint,
    Expression,
    NonNegativeReals,
    Objective,
    Param,
    PositiveReals,
    Set,
    Suffix,
    Var,
    log,
    minimize,
    quicksum,
    value,
)
from pyomo.opt import SolverFactory, check_optimal_termination

from cnems.common.accounting.cost_calculators import discount_factor
from cnems.common.common_config import CommonConfig, parse_config_file
from cnems.common.integrated_model import IntegratedModel
from cnems.common.validators import region_check
from cnems.definitions import PROJECT_ROOT
from cnems.models.natural_gas.constants import (
    UNSERVED_DEMAND_PENALTY,
    UNSERVED_PENALTY_TOL,
    ZERO_CAPACITY_P0,
)
from cnems.models.natural_gas.data import NGData, interp_by_year, load_all
from cnems.models.natural_gas.data_validation import validate_all
from cnems.models.natural_gas.ng_config import NGConfig

logger = logging.getLogger(__name__)

# Ipopt evaluates log(s) for spare fraction s = 1 - q/K. This bound leaves at most
# one trillionth of physical capacity unavailable and permits exact zero-capacity regions.
MIN_SPARE_FRACTION = 1e-12


def numeric_value(component) -> float:
    """Evaluate a populated numeric Pyomo component in physical or monetary units."""
    result = value(component)
    if result is None:
        raise ValueError(f'Missing numeric value for {component}')
    return float(result)


class GolombekSettings(BaseModel):
    """Trial calibration and annual price of new capacity in service."""

    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    inputs: NGConfig
    capacity_cost_per_mmbtu: float = Field(gt=0)
    reference_utilization: float = Field(gt=0, le=1 - MIN_SPARE_FRACTION)
    intercept_share: float = Field(gt=0, lt=1)
    quadratic_marginal_share: float = Field(gt=0, lt=1)
    greenfield_reference_bcf_per_year: float = Field(gt=0)

    @model_validator(mode='after')
    def check_logarithmic_share(self) -> GolombekSettings:
        """Reserve part of the reference marginal price for the logarithmic term."""
        if self.intercept_share + self.quadratic_marginal_share >= 1:
            raise ValueError('intercept_share + quadratic_marginal_share must be less than 1')
        return self


###############################################################################
# Units
# ---------------------------------------------------------------------------
# All quantities in BCF/year (billion cubic feet per year).
# All prices in $/MMBtu.
# total_cost is in DOLLARS.
#
# ``bcf_to_mmbtu`` is the physical conversion, read from ng_scalars.csv as
# ``mmbtu_per_bcf`` (1.036e6, EIA average heat content of gas delivered to
# consumers, ~1036 Btu/cf). It multiplies every cost term in the objective, so
# BCF x $/MMBtu lands in dollars, and poll_gas_price() divides it back out of the
# demand-balance duals so prices come back as $/MMBtu.
#
###############################################################################


###############################################################################
# Natural Gas Market Model
###############################################################################


class GolombekNGModel(ConcreteModel, IntegratedModel):
    """Standalone natural gas market with continuous production and lagged capacity investment."""

    @property
    def label(self) -> str:
        """Display name."""
        return 'Natural Gas (Golombek prototype)'

    @property
    def regions(self) -> frozenset[str]:
        """The regions this model solves (``region_analyze``), as ``str`` ids."""
        return frozenset(str(r) for r in self.region_analyze)

    def __init__(
        self,
        model_data: NGData,
        common_config: CommonConfig,
        settings: GolombekSettings,
        *args,
        **kwargs,
    ):
        """Build the experimental producer and the copied C-NEMS gas network."""
        ConcreteModel.__init__(self, *args, **kwargs)

        # ── SUPPORTING DATA ───────────────────────────────────────────────────

        analysis_regions = model_data['regions_analyze']
        self.region_labels = model_data['region_labels']
        # International trade, each keyed (domestic region, international partner)
        lng_export_demand: dict[tuple[str, str], dict[int, float]] = model_data['lng_export']
        """LNG export capacity in BCF, {(region, partner): {year: bcf}}"""
        lng_import_data = model_data['lng_import']
        pipe_trade_import = model_data['pipe_trade_import']
        pipe_trade_export = model_data['pipe_trade_export']
        # ── Pipeline Network ─────────────────────────────────────────────────────────
        pipeline_arcs_raw = model_data['pipeline_arcs']

        # ── Underground Storage ───────────────────────────────────────────────────────
        storage_data = model_data['storage']
        storage_opex_value = model_data['storage_opex']
        # Pipeline tariff curve shape (NGMM Eq 6, Fig 3.5). Utilisation breakpoints and
        # tariff multipliers on the base tariff per arc.
        tariff_curve_shape = model_data['tariff_curve_shape']

        # LNG export demand curve shape (NGMM Eq 14, Fig 3.6). World LNG price and
        # downward-sloping demand factors over fractional capacity.
        lng_demand_curve_shape = model_data['lng_demand_curve']

        # Per-region losses (NGMM Eq 10, 11): distribution, intrastate, storage, and
        # plant-fuel fraction. {region: {distribution_loss, intrastate_loss,
        # storage_loss, plant_fuel_frac}}.
        losses = model_data['losses']

        # Per-region gathering charges in $/MMBtu (NGMM Eq 7 term).
        gathering_charges = model_data['gathering']

        # Per-arc pipeline fuel-loss fractions (NGMM Eq 11 f^pip). Sparse, arcs not
        # listed use the QP scalar default (~0.005).
        pipe_loss_by_arc = model_data['pipe_loss']

        # Other NGMM-QP scalars (default values, overridable via ng_scalars.csv).
        self.qp_scalars = model_data['qp_scalars']

        # Tariff-curve segments (one fewer than the number of breakpoints in tariff_curve_shape).
        tariff_segments = list(range(1, len(tariff_curve_shape['util_break'])))

        # LNG demand-curve segments.
        lng_q_frac = cast(list[float], lng_demand_curve_shape['q_frac'])
        lng_p_factor = cast(list[float], lng_demand_curve_shape['p_factor'])
        lng_world_p = cast(float, lng_demand_curve_shape['world_price'])
        lng_segments = list(range(1, len(lng_q_frac)))

        projected_demand = model_data['demand'].copy()

        # ── build pipeline arc index ─────────────────────────────────────────
        # Keep only arcs INTERNAL to the active regions.
        # An arc with one endpoint outside the subset has no counterparty balance constraint, so
        # leaving it in would let gas appear from or vanish into a region the model no longer
        _active = set(analysis_regions)
        _arcs_raw = [
            (o, d, cap, tar)
            for o, d, cap, tar in pipeline_arcs_raw
            if o in _active and d in _active
        ]
        arc_list = [(o, d) for o, d, _, _ in _arcs_raw]
        arc_cap = {(o, d): cap for o, d, cap, _ in _arcs_raw}
        arc_tariff = {(o, d): tar for o, d, _, tar in _arcs_raw}

        # International trade pairs (domestic region, international partner).  Only pairs whose
        # domestic end is analysed are kept:  like an arc to a dropped region, a pair without its
        # domestic balance constraint would let gas appear or vanish.  Only the pairs listed in
        # the input carry a variable or Param; every other (region, partner) trades nothing.
        _intl = set(model_data['regions_international'])
        _domestic = set(model_data['regions_domestic'])

        def _trade_pairs(source: str, keys: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
            """Keep the ``(region, partner)`` keys this model carries.

            Parameters
            ----------
            source : str
                Input file the keys came from, for the log.
            keys : Iterable[tuple[str, str]]
                ``(region, partner)`` keys from that file.

            Returns
            -------
            list[tuple[str, str]]
                Keys whose region is analysed and whose partner is international.  A key outside
                ``region_filter`` is dropped quietly; one naming an unknown region or partner
                (reachable only with validation off) is dropped with a warning.
            """
            kept = []
            for r, i in keys:
                if r in _active and i in _intl:
                    kept.append((r, i))
                elif r in _domestic and i in _intl:
                    logger.debug('%s: (%s, %s) outside region_filter, dropped', source, r, i)
                else:
                    logger.warning(
                        '%s: (%s, %s) names an unknown region or partner, dropped', source, r, i
                    )
            return kept

        lng_export_pairs = _trade_pairs('ng_lng_export.csv', lng_export_demand)
        lng_import_pairs = _trade_pairs('ng_lng_import.csv', lng_import_data)
        # imports and exports come from the same file rows, so they share their keys
        pipe_trade_pairs = _trade_pairs('ng_pipeline_trade.csv', pipe_trade_import)
        # partners of each analysed region, for the per-region trade totals
        lng_export_partners = partners_by_region(lng_export_pairs)
        lng_import_partners = partners_by_region(lng_import_pairs)
        pipe_trade_partners = partners_by_region(pipe_trade_pairs)

        # -

        # ── SETS ──────────────────────────────────────────────────────────────
        # Region subsetting. Every region-keyed Param below
        # is built from a rule function indexed off this Set, so subsetting here propagates
        # automatically; only arcs and LNG regions needed explicit filtering.
        # region_analyze is the input region filter, or the complete domestic market.
        self.region = Set(initialize=model_data['regions'], validate=region_check)
        self.region_dom = Set(initialize=model_data['regions_domestic'], within=self.region)
        self.region_analyze = Set(initialize=analysis_regions, within=self.region_dom)
        self.region_int = Set(initialize=model_data['regions_international'], within=self.region)

        self.tariff_segs = Set(initialize=tariff_segments, ordered=True)
        self.tariff_breaks = Set(
            initialize=list(range(1, len(tariff_curve_shape['util_break']) + 1)), ordered=True
        )
        self.lng_export_pairs = Set(
            initialize=lng_export_pairs,
            dimen=2,
            within=SetProduct(self.region_analyze, self.region_int),
        )
        self.lng_import_pairs = Set(
            initialize=lng_import_pairs,
            dimen=2,
            within=SetProduct(self.region_analyze, self.region_int),
        )
        self.pipe_trade_pairs = Set(
            initialize=pipe_trade_pairs,
            dimen=2,
            within=SetProduct(self.region_analyze, self.region_int),
        )
        self.lng_segs = Set(initialize=lng_segments, ordered=True)
        self.lng_breaks = Set(initialize=list(range(1, len(lng_q_frac) + 1)), ordered=True)
        self.sectors = Set(initialize=model_data['sectors'])
        self.arcs = Set(
            initialize=arc_list,
            dimen=2,
            within=SetProduct(self.region_analyze, self.region_analyze),
        )
        self.year = Set(initialize=model_data['years'], ordered=True)

        # Suffix for dual (shadow price) extraction
        self.dual = Suffix(direction=Suffix.IMPORT)

        # ── PARAMETERS ────────────────────────────────────────────────────────
        #
        # Huppmann (2012), eqs. (1), (3a) and (3b). Regional initial capacity stays
        # fixed. All subsequent physical additions come from prior investment decisions.
        region_year = (self.region_analyze, self.year)
        first, last = model_data['years'][0], model_data['years'][-1]
        anchors = model_data['supply_anchors']
        reference_q = {}
        tier_prices = {}
        for r in self.region_analyze:
            tiers = model_data['supply_cost_tiers'][r]
            total = sum(quantity for quantity, _ in tiers)
            reference_q[r] = total * anchors.get((r, first), (1.0, 1.0))[0]
            tier_prices[r] = (
                sum(q * price for q, price in tiers) / total if total > 0 else ZERO_CAPACITY_P0
            )
        self.reference_production = Param(self.region_analyze, initialize=reference_q)
        self.reference_price = Param(
            *region_year,
            within=PositiveReals,
            initialize=lambda m, r, y: tier_prices[r] * anchors.get((r, y), (1.0, 1.0))[1],
        )
        self.base_capacity = Param(
            self.region_analyze,
            initialize=lambda m, r: reference_q[r] / settings.reference_utilization,
        )
        # Split marginal cost at the reference output into intercept, quadratic and log terms.
        # The greenfield scale calibrates beta only. It adds zero physical capacity.
        reference_log = -log1p(-settings.reference_utilization)
        log_share = 1 - settings.intercept_share - settings.quadratic_marginal_share
        self.alpha = Param(
            *region_year,
            initialize=lambda m, r, y: settings.intercept_share * m.reference_price[r, y],
        )
        self.beta = Param(
            *region_year,
            initialize=lambda m, r, y: (
                settings.quadratic_marginal_share
                * m.reference_price[r, y]
                / (2 * (reference_q[r] or settings.greenfield_reference_bcf_per_year))
            ),
        )
        self.gamma = Param(
            *region_year,
            initialize=lambda m, r, y: log_share * m.reference_price[r, y] / reference_log,
        )
        self.bcf_to_mmbtu = Param(initialize=self.qp_scalars['mmbtu_per_bcf'])

        def build_bounds(m, r, y):
            return (0, 0) if y == last else (0, None)

        def stock_bounds(m, r, y):
            return (0, 0) if y == first else (0, None)

        self.capacity_expansion = Var(*region_year, bounds=build_bounds, initialize=0)
        self.expansion_in_service = Var(*region_year, bounds=stock_bounds, initialize=0)

        def carry_investment(m, r, y):
            if y == first:
                return Constraint.Skip
            prior = m.year.prev(y)
            return (
                m.expansion_in_service[r, y]
                == m.expansion_in_service[r, prior] + m.capacity_expansion[r, prior]
            )

        self.expansion_balance = Constraint(*region_year, rule=carry_investment)
        self.available_capacity = Expression(
            *region_year, rule=lambda m, r, y: m.base_capacity[r] + m.expansion_in_service[r, y]
        )
        self.production_total = Var(
            *region_year, within=NonNegativeReals, initialize=lambda m, r, y: reference_q[r]
        )

        # Use a bounded fraction s and q = K(1-s). The log argument stays positive at
        # every solver iterate, including when K = q = 0. No artificial capacity is added.
        def spare_bounds(m, r, y):
            if y == first and reference_q[r] == 0:
                return (1.0, 1.0)
            return (MIN_SPARE_FRACTION, 1.0)

        self.spare_fraction = Var(
            *region_year,
            bounds=spare_bounds,
            initialize=lambda m, r, y: (
                1.0 if y == first and reference_q[r] == 0 else 1.0 - settings.reference_utilization
            ),
        )
        self.production_capacity = Constraint(
            *region_year,
            rule=lambda m, r, y: (
                m.production_total[r, y]
                == m.available_capacity[r, y] * (1 - m.spare_fraction[r, y])
            ),
        )

        def annual_production_cost(m, r, y):
            q, capacity = m.production_total[r, y], m.available_capacity[r, y]
            spare = m.spare_fraction[r, y]
            return m.bcf_to_mmbtu * (
                m.alpha[r, y] * q
                + m.beta[r, y] * q**2
                + m.gamma[r, y] * (q + capacity * spare * log(spare))
            )

        self.annual_production_cost = Expression(*region_year, rule=annual_production_cost)
        self.marginal_production_cost = Expression(
            *region_year,
            rule=lambda m, r, y: (
                m.alpha[r, y]
                + 2 * m.beta[r, y] * m.production_total[r, y]
                - m.gamma[r, y] * log(m.spare_fraction[r, y])
            ),
        )
        self.annual_expansion_cost = Expression(
            *region_year,
            rule=lambda m, r, y: (
                settings.capacity_cost_per_mmbtu * m.bcf_to_mmbtu * m.expansion_in_service[r, y]
            ),
        )

        # Gathering charge (NGMM Eq 7 P^gath term, $/MMBtu)
        # Indexed directly, not .get(): ng_gathering.csv is a required input covering every
        # region, so a missing one is a broken input file rather than a case to default away.
        self.gathering_charge = Param(
            self.region_analyze,
            initialize=lambda m, r: gathering_charges[r],
        )

        # LNG import (coastal terminals only):  a flat-cost supply up to capacity, per
        # (domestic region, partner).  Mutable so an integrator can move either.
        self.lng_capacity = Param(
            self.lng_import_pairs,
            initialize=lambda m, r, i: lng_import_data[r, i][0],
            mutable=True,
        )
        self.lng_cost = Param(
            self.lng_import_pairs,
            initialize=lambda m, r, i: lng_import_data[r, i][1],
            mutable=True,
        )

        # Pipeline tariff curve (NGMM Eq 6, Fig 3.5).  PTAR[o, d, k] / QTAR[o, d, k]
        # are 7 breakpoint pairs per directed arc, computed from the base tariff
        # and capacity using tariff_curve_shape multipliers.  Quadratic on each
        # segment between consecutive breakpoints (NGMM Fig 3.5 hurdle behaviour).
        util_breaks = tariff_curve_shape['util_break']
        tariff_mults = tariff_curve_shape['tariff_mult']

        def _qtar_init(m, o, d, k, y):
            return arc_cap[(o, d)] * util_breaks[k - 1]

        def _ptar_init(m, o, d, k, y):
            return arc_tariff[(o, d)] * tariff_mults[k - 1]

        self.q_tar = Param(
            self.arcs, self.tariff_breaks, self.year, initialize=_qtar_init, mutable=False
        )
        self.p_tar = Param(
            self.arcs, self.tariff_breaks, self.year, initialize=_ptar_init, mutable=False
        )

        # Pipeline fuel-loss fraction per directed arc (NGMM Eq 11 f^pip)
        pipe_loss_scalar = self.qp_scalars['pipe_fuel_loss']
        self.pipe_loss = Param(
            self.arcs,
            initialize=lambda m, o, d: pipe_loss_by_arc.get((o, d), pipe_loss_scalar),
        )

        # Pipeline network base info (kept for reporting and capacity bounds)
        self.pipe_capacity = Param(self.arcs, initialize=lambda m, o, d: arc_cap[(o, d)])
        self.pipe_tariff = Param(self.arcs, initialize=lambda m, o, d: arc_tariff[(o, d)])

        # LNG export demand curve (NGMM Fig 3.6).  Per LNG export pair and year,
        # PLNG / QLNG breakpoints span a linear demand curve from world price up
        # to max_factor × world price at zero export volume.  The QLNG anchor is
        # the lng_export_demand capacity for that (region, partner, year),
        # previously labeled as LNG_EXPORT_DEMAND_BCF in reference models.
        def _qlng_init(m, r, i, k, y):
            cap = interp_by_year(lng_export_demand, (r, i), y)
            return cap * lng_q_frac[k - 1]

        def _plng_init(m, r, i, k, y):
            return lng_world_p * lng_p_factor[k - 1]

        self.q_lng = Param(
            self.lng_export_pairs,
            self.lng_breaks,
            self.year,
            initialize=_qlng_init,
            mutable=True,
        )
        self.p_lng = Param(
            self.lng_export_pairs,
            self.lng_breaks,
            self.year,
            initialize=_plng_init,
            mutable=True,
        )

        # Coefficients of the area under each LNG export demand segment.
        _lng_coeffs = {
            (r, i, k, y): self._lng_surplus_coeffs(r, i, k, y)
            for r, i in self.lng_export_pairs
            for k in self.lng_segs
            for y in self.year
        }
        self.lng_surplus_intercept = Param(
            self.lng_export_pairs,
            self.lng_segs,
            self.year,
            initialize={key: coeffs[0] for key, coeffs in _lng_coeffs.items()},
            mutable=True,
        )
        self.lng_surplus_slope = Param(
            self.lng_export_pairs,
            self.lng_segs,
            self.year,
            initialize={key: coeffs[1] for key, coeffs in _lng_coeffs.items()},
            mutable=True,
        )

        # Storage
        def _stor_working(m, r):
            return storage_data[r]['working']

        def _stor_inject(m, r):
            return storage_data[r]['inject']

        def _stor_withdraw(m, r):
            return storage_data[r]['withdraw']

        self.storage_working_cap = Param(self.region_analyze, initialize=_stor_working)
        self.storage_inject_cap = Param(self.region_analyze, initialize=_stor_inject)
        self.storage_withdraw_cap = Param(self.region_analyze, initialize=_stor_withdraw)
        self.storage_opex = Param(initialize=storage_opex_value)

        # NGMM losses (Eq 10, 11): distribution, intrastate, storage, plant fuel
        self.distribution_loss = Param(
            self.region_analyze,
            initialize=lambda m, r: losses.get(r, {}).get(
                'distribution_loss', self.qp_scalars['distribution_loss']
            ),
        )
        self.intrastate_loss = Param(
            self.region_analyze,
            initialize=lambda m, r: losses.get(r, {}).get(
                'intrastate_loss', self.qp_scalars['intrastate_loss']
            ),
        )
        self.storage_loss = Param(
            self.region_analyze,
            initialize=lambda m, r: losses.get(r, {}).get(
                'storage_loss', self.qp_scalars['storage_loss']
            ),
        )
        self.plant_fuel_frac = Param(
            self.region_analyze,
            initialize=lambda m, r: losses.get(r, {}).get(
                'plant_fuel_frac', self.qp_scalars['plant_fuel_frac']
            ),
        )

        # Demand, mutable so the integrator can update it each iteration
        self.demand = Param(
            self.region_analyze,
            self.sectors,
            self.year,
            initialize=lambda m, r, s, y: projected_demand.get((r, s, y), 0.0),
            mutable=True,
        )

        base_year = common_config.discount_base_year
        block_start = base_year
        weights = {}
        for year in self.year:
            years_in_block = year - block_start + 1
            weights[year] = years_in_block * discount_factor(
                common_config.accounting.discount_rate, base_year, year, years_in_block
            )
            block_start = year + 1
        self.year_cost_weight = Param(self.year, initialize=weights)

        # Fixed international pipeline volumes per (domestic region, partner) and year.
        self.pipe_import = Param(
            self.pipe_trade_pairs,
            self.year,
            initialize=lambda m, r, i, y: interp_by_year(pipe_trade_import, (r, i), y),
            mutable=True,
        )
        self.pipe_export = Param(
            self.pipe_trade_pairs,
            self.year,
            initialize=lambda m, r, i, y: interp_by_year(pipe_trade_export, (r, i), y),
            mutable=True,
        )
        self.pipe_import_total = Expression(
            self.region_analyze,
            self.year,
            rule=lambda m, r, y: quicksum(m.pipe_import[r, i, y] for i in pipe_trade_partners[r]),
        )
        self.pipe_export_total = Expression(
            self.region_analyze,
            self.year,
            rule=lambda m, r, y: quicksum(m.pipe_export[r, i, y] for i in pipe_trade_partners[r]),
        )

        # ── VARIABLES ─────────────────────────────────────────────────────────
        # LNG export per-step volume (NGMM Eq 14): price-responsive variable on
        # the LNG demand curve.  Indexed by LNG export pair × segment × year.
        self.lng_export_step = Var(
            self.lng_export_pairs,
            self.lng_segs,
            self.year,
            within=NonNegativeReals,
        )

        # Total LNG export per (region, year), summed over partners and segments; zero for a
        # region with no LNG export pair.
        def _lng_export_total_rule(m, r, y):
            return quicksum(
                m.lng_export_step[r, i, k, y] for i in lng_export_partners[r] for k in m.lng_segs
            )

        self.lng_export_demand = Expression(
            self.region_analyze, self.year, rule=_lng_export_total_rule
        )

        # Pipeline tariff-curve per-step volume (NGMM Eq 15)
        self.tar_step = Var(self.arcs, self.tariff_segs, self.year, within=NonNegativeReals)

        # Pipeline flow per (arc, year), derived from tariff-curve segments
        # (NGMM Eq 15: FLOWH2H = Σ_step TAR_step).
        def _pipe_flow_rule(m, o, d, y):
            return quicksum(m.tar_step[o, d, k, y] for k in m.tariff_segs)

        self.pipe_flow = Expression(self.arcs, self.year, rule=_pipe_flow_rule)

        # LNG import per (domestic region, partner) and year, capped by lng_capacity
        self.lng_import = Var(self.lng_import_pairs, self.year, within=NonNegativeReals)
        self.lng_import_total = Expression(
            self.region_analyze,
            self.year,
            rule=lambda m, r, y: quicksum(m.lng_import[r, i, y] for i in lng_import_partners[r]),
        )

        # Storage injection / withdrawal [BCF/yr seasonal cycle]
        self.stor_inject = Var(self.region_analyze, self.year, within=NonNegativeReals)
        self.stor_withdraw = Var(self.region_analyze, self.year, within=NonNegativeReals)

        # Fixed pipeline imports can exceed regional uses in low-demand periods.
        self.slack_demand = Var(
            self.region_analyze, self.year, within=NonNegativeReals, initialize=0.0
        )

        # UNSERVED-DEMAND BACKSTOP, the shortfall counterpart of `slack_demand`. It sits on the
        # SUPPLY side of demand_balance and is priced at UNSERVED_DEMAND_PENALTY in the objective,
        # so the solver uses it only for demand that cannot be delivered to a region, and the
        # demand-balance dual in a short region comes back at the penalty, within solver tolerance.
        # Without it, demand above what can reach a region in a year (local production, pipeline
        # inflow up to the tariff curve's last breakpoint, LNG and pipeline imports; storage nets to
        # zero over the year and adds none) makes the whole model infeasible, as does a region
        # subset that is a net importer once its supplying neighbours are dropped. It is created for
        # every run. It is the counterpart of the electricity model's `unmet_load`; the electricity
        # demand balance is an equality and has no counterpart to `slack_demand`. Its presence also
        # lets HiGHS solve cut-demand cases it otherwise reports as `unknown` or `unbounded` on long
        # horizons, although it is zero in those cases; why is not known.
        self.unserved = Var(self.region_analyze, self.year, within=NonNegativeReals, initialize=0.0)

        # ── CONSTRAINTS ───────────────────────────────────────────────────────

        # (NGMM Eq 19) Tariff-curve segment range: 0 ≤ TAR_k ≤ QTAR_{k+1} − QTAR_k
        def tariff_step_cap_rule(m, o, d, k, y):
            return m.tar_step[o, d, k, y] <= m.q_tar[o, d, k + 1, y] - m.q_tar[o, d, k, y]

        self.tariff_step_cap_con = Constraint(
            self.arcs,
            self.tariff_segs,
            self.year,
            rule=tariff_step_cap_rule,
        )

        # (NGMM Eq 21) Total pipeline flow ≤ arc capacity.  Implied by tariff
        # step caps for the standard 6-segment curve (final breakpoint is at
        # 140 % capacity, allowing virtual capacity-expansion flow), but we keep
        # an explicit cap at 100 % when capacity expansion is disabled.  Skipped
        # by default; uncomment if you want hard capacity cuts.
        # def pipe_total_cap_rule(m, o, d, y):
        #     return m.pipe_flow[o, d, y] <= m.pipe_capacity[o, d]
        # self.pipe_cap_con = Constraint(self.arcs, self.year, rule=pipe_total_cap_rule)

        # (NGMM Eq 20) LNG demand-curve segment range
        def lng_step_cap_rule(m, r, i, k, y):
            return m.lng_export_step[r, i, k, y] <= m.q_lng[r, i, k + 1, y] - m.q_lng[r, i, k, y]

        self.lng_step_cap_con = Constraint(
            self.lng_export_pairs,
            self.lng_segs,
            self.year,
            rule=lng_step_cap_rule,
        )

        # LNG import capacity
        def lng_cap_rule(m, region, partner, year):
            return m.lng_import[region, partner, year] <= m.lng_capacity[region, partner]

        self.lng_cap_con = Constraint(self.lng_import_pairs, self.year, rule=lng_cap_rule)

        # Storage injection / withdrawal capacities
        def inject_cap_rule(m, r, y):
            return m.stor_inject[r, y] <= m.storage_inject_cap[r]

        self.inject_cap_con = Constraint(self.region_analyze, self.year, rule=inject_cap_rule)

        def withdraw_cap_rule(m, r, y):
            return m.stor_withdraw[r, y] <= m.storage_withdraw_cap[r]

        self.withdraw_cap_con = Constraint(self.region_analyze, self.year, rule=withdraw_cap_rule)

        # Annual storage balance, net seasonal cycle closes within each year.
        def storage_balance_rule(m, r, y):
            return m.stor_inject[r, y] == m.stor_withdraw[r, y]

        self.storage_balance_con = Constraint(
            self.region_analyze, self.year, rule=storage_balance_rule
        )

        # Precompute arc adjacency for the demand-balance closure (NGMM Eq 10, 11).
        _inc: dict = defaultdict(list)
        _out: dict = defaultdict(list)
        for o, d in arc_list:
            _inc[d].append((o, d))
            _out[o].append((o, d))

        # (NGMM Eq 10 + 11 combined into the regional demand balance, with the
        # 9-region structure replacing NGMM's separate hub + demand-node layers.
        # The dual of this constraint is the regional citygate gas price.)
        #
        # LHS (sources arriving in region r):
        #     production × (1 − intrastate_loss)        ← Eq 11 f^pip on intra-region
        #   + LNG import, summed over partners
        #   + pipeline import, summed over partners (fixed)
        #   + Σ pipe_in × (1 − pipe_loss)                ← Eq 11 fuel loss on inbound arcs
        #   + storage withdrawal × (1 − storage_loss)    ← Eq 10 Q^store on withdrawn gas
        #   + unserved                                   ← unmet demand, priced at the penalty
        #
        # RHS (uses):
        #     Σ_sector demand                           ← Eq 10 CONS_d
        #   + distribution_loss × (residential + commercial)  ← Eq 10 Q^dist_d
        #   + plant_fuel_frac × total demand            ← Eq 10 PLT_d
        #   + Σ pipe_out                                ← Eq 11 outbound to other hubs
        #   + storage injection                         ← Eq 11 hub-to-storage
        #   + Σ_k lng_export_step                       ← Eq 14 hub-to-LNG demand
        #   + pipeline export, summed over partners (fixed)
        #   + slack_demand                              ← surplus disposal, free
        # THE PRICE-FORMING CONSTRAINT. Everything else in the model exists to give this one
        # equality something to balance. Three things to hold in mind reading it:
        #
        # 1. It is an EQUALITY, and its dual is the regional gas price, the marginal cost of
        # one more unit delivered into region r in year y. poll_gas_price() reads exactly
        # these duals, and they are what crosses into the electricity model. Relaxing this
        # to an inequality would destroy the price signal, not merely loosen the model.
        # 2. Losses are applied ASYMMETRICALLY, and correctly: gas ARRIVING is derated
        # (inbound pipe flow, storage withdrawal, production leaving the field), gas
        # LEAVING is not (outbound flow, injection). The loss is on delivery, so charging
        # it at both ends would double-count.
        # 3. NGMM splits this across three constraints, supply mass balance (Eq 9), hub flow
        # balance (Eq 11), demand mass balance (Eq 10), because it models supply regions,
        # hubs, and demand regions as separate layers. Here each census division is all
        # three at once, so the three equations merge into this one. The consequence is
        # that there is no separate hub price: this dual does the job NGMM's hub-balance
        # dual does for Henry Hub.
        def demand_balance_rule(m, r, y):
            prod = m.production_total[r, y]
            lng_b = m.lng_import_total[r, y]
            pipe_in_eff = quicksum(
                m.pipe_flow[o, d, y] * (1.0 - m.pipe_loss[o, d]) for (o, d) in _inc[r]
            )
            pipe_out = quicksum(m.pipe_flow[o, d, y] for (o, d) in _out[r])
            wd_eff = m.stor_withdraw[r, y] * (1.0 - m.storage_loss[r])
            inj = m.stor_inject[r, y]

            sector_demand = quicksum(m.demand[r, s, y] for s in m.sectors)
            # TODO:  We need to either remove this hard-coding and make a subset of sectors
            #        that are subject to losses (more generic) in the data files or make an
            #        enumeration of sectors and brutally enforce it rather than read
            #        them from data and expect a match
            res_comm = m.demand[r, 'residential', y] + m.demand[r, 'commercial', y]
            dist_loss_term = m.distribution_loss[r] * res_comm
            plant_fuel = m.plant_fuel_frac[r] * sector_demand
            lng_export = m.lng_export_demand[r, y]

            return (
                prod * (1.0 - m.intrastate_loss[r])
                + lng_b
                + m.pipe_import_total[r, y]
                + pipe_in_eff
                + wd_eff
                + m.unserved[r, y]
                == sector_demand
                + dist_loss_term
                + plant_fuel
                + pipe_out
                + inj
                + lng_export
                + m.pipe_export_total[r, y]
                + m.slack_demand[r, y]
            )

        self.demand_balance = Constraint(self.region_analyze, self.year, rule=demand_balance_rule)

        self.expansion_cost = Expression(
            rule=lambda m: quicksum(
                cost * m.year_cost_weight[y] for (_, y), cost in m.annual_expansion_cost.items()
            )
        )

        def market_cost(m):
            # Market cost net of LNG surplus in present-value dollars.
            # Convert annual Bcf × $/MMBtu into objective dollars for the represented period.
            cost_scale = {y: m.bcf_to_mmbtu * m.year_cost_weight[y] for y in m.year}

            prod_cost = quicksum(
                cost * m.year_cost_weight[y] for (r, y), cost in m.annual_production_cost.items()
            )
            # 2) Gathering charge (NGMM Eq 7, P^gath term)
            gathering_cost = quicksum(
                m.gathering_charge[r] * m.production_total[r, y] * cost_scale[y]
                for r in m.region_analyze
                for y in m.year
            )

            # 3) LNG import cost, flat per (region, partner)
            lng_backstop_cost = quicksum(
                m.lng_import[r, i, y] * m.lng_cost[r, i] * cost_scale[y]
                for r, i in m.lng_import_pairs
                for y in m.year
            )

            # 4) Transport cost, area under the pipeline tariff curve (NGMM Eq 7)
            transport_cost = 0
            for o, d in arc_list:
                for y in m.year:
                    for k_seg in m.tariff_segs:
                        qt_k_v = numeric_value(m.q_tar[o, d, k_seg, y])
                        qt_k1_v = numeric_value(m.q_tar[o, d, k_seg + 1, y])
                        width_v = qt_k1_v - qt_k_v
                        if width_v <= 1e-9:
                            continue
                        pt_k_v = numeric_value(m.p_tar[o, d, k_seg, y])
                        pt_k1_v = numeric_value(m.p_tar[o, d, k_seg + 1, y])
                        slope_v = (pt_k1_v - pt_k_v) / width_v
                        q = m.tar_step[o, d, k_seg, y]
                        transport_cost = (
                            transport_cost + (pt_k_v * q + 0.5 * slope_v * q * q) * cost_scale[y]
                        )

            # 5) Storage opex (linear)
            storage_cost = quicksum(
                m.stor_inject[r, y] * m.storage_opex * cost_scale[y]
                for r in m.region_analyze
                for y in m.year
            )

            # 6) LNG consumer surplus, area under the LNG export demand curve
            #    (NGMM Eq 7, LNG block).  Demand-curve slope is negative
            #    (PLNG decreases with QLNG), so the quadratic term contributes a
            #    *concave* surplus that we ADD to consumer surplus and therefore
            #    SUBTRACT from total_cost.
            lng_consumer_surplus = quicksum(
                (
                    m.lng_surplus_intercept[r, i, k, y] * m.lng_export_step[r, i, k, y]
                    + 0.5
                    * m.lng_surplus_slope[r, i, k, y]
                    * m.lng_export_step[r, i, k, y]
                    * m.lng_export_step[r, i, k, y]
                )
                * cost_scale[y]
                for r, i in m.lng_export_pairs
                for k in m.lng_segs
                for y in m.year
            )

            # Price the unserved-demand backstop. UNSERVED_DEMAND_PENALTY is ~100x any plausible gas
            # price, so the solver uses it only when a region cannot source the gas, and the
            # demand-balance dual in a short region comes back at the penalty level, an unmistakable
            # "this region is supply-short" signal instead of an opaque infeasibility. Zero whenever
            # every region is supplied, which is why adding it left the pinned objective unchanged.
            unserved_cost = quicksum(
                m.unserved[r, y] * UNSERVED_DEMAND_PENALTY * cost_scale[y]
                for r in m.region_analyze
                for y in m.year
            )

            return (
                prod_cost
                + m.expansion_cost
                + gathering_cost
                + lng_backstop_cost
                + transport_cost
                + storage_cost
                - lng_consumer_surplus
                + unserved_cost
            )

        self.total_cost = Objective(rule=market_cost, sense=minimize)

    def _lng_surplus_coeffs(
        self, region: str, partner: str, k_seg: int, year: int
    ) -> tuple[float, float]:
        """Return the LNG consumer-surplus trapezoid coefficients for one demand-curve segment.

        The slope is the price change over the segment width. A zero-width segment
        carries no volume and contributes zero surplus.

        Parameters
        ----------
        region : str
            LNG exporting region.
        partner : str
            International region the export goes to.
        k_seg : int
            1-based LNG demand-curve segment index.
        year : int
            Model year.

        Returns
        -------
        tuple[float, float]
            Intercept (PLNG at the lower breakpoint) and slope (price change per BCF).
        """
        ql_k = numeric_value(self.q_lng[region, partner, k_seg, year])
        ql_k1 = numeric_value(self.q_lng[region, partner, k_seg + 1, year])
        width = ql_k1 - ql_k
        if width <= 1e-9:
            return 0.0, 0.0
        pl_k = numeric_value(self.p_lng[region, partner, k_seg, year])
        pl_k1 = numeric_value(self.p_lng[region, partner, k_seg + 1, year])
        return pl_k, (pl_k1 - pl_k) / width

    def poll_gas_price(self) -> dict[tuple[str, int], float]:
        """Convert solved regional balance duals to undiscounted dollars per MMBtu."""
        return {
            (r, y): abs(self.dual[balance])
            / (numeric_value(self.bcf_to_mmbtu) * numeric_value(self.year_cost_weight[y]))
            for (r, y), balance in self.demand_balance.items()
        }


def partners_by_region(pairs: Iterable[tuple[str, str]]) -> dict[str, list[str]]:
    """Group ``(region, partner)`` trade pairs by region."""
    partners: dict[str, list[str]] = defaultdict(list)
    for region, partner in pairs:
        partners[region].append(partner)
    return partners


def build_model(common: CommonConfig, settings: GolombekSettings) -> GolombekNGModel:
    """Build the isolated prototype from the normal gas-market inputs."""
    data = load_all(common_config=common, ng_config=settings.inputs)
    # A zero-base region can supply gas after investing, so its price anchor matters.
    validate_all(data, strict=common.strict_validation, qshift_enabled=True)
    return GolombekNGModel(data, common, settings)


def solve_model(model: GolombekNGModel) -> str:
    """Solve the smooth nonlinear market and distinguish physical shortages from solver failure."""
    solver = SolverFactory('ipopt')
    solver.options['bound_relax_factor'] = 0
    result = solver.solve(model, load_solutions=False)
    if not check_optimal_termination(result):
        raise RuntimeError(f'Golombek solve ended with {result.solver.termination_condition}')
    model.solutions.load_from(result)
    return (
        'PENALTY'
        if any(numeric_value(q) > UNSERVED_PENALTY_TOL for q in model.unserved.values())
        else 'USABLE'
    )


def regional_results(model: GolombekNGModel) -> pd.DataFrame:
    """Return physical quantities, calibration and annual/PV costs for each region and period."""
    rows = []
    prices = model.poll_gas_price()
    for (r, y), production in model.production_total.items():
        q, capacity = numeric_value(production), numeric_value(model.available_capacity[r, y])
        cost, payment = (
            numeric_value(model.annual_production_cost[r, y]),
            numeric_value(model.annual_expansion_cost[r, y]),
        )
        weight = numeric_value(model.year_cost_weight[y])
        rows.append(
            {
                'region': r,
                'year': y,
                'reference_production_bcf_per_year': numeric_value(model.reference_production[r]),
                'reference_price_per_mmbtu': numeric_value(model.reference_price[r, y]),
                'base_capacity_bcf_per_year': numeric_value(model.base_capacity[r]),
                'build_decision_bcf_per_year': numeric_value(model.capacity_expansion[r, y]),
                'added_capacity_in_service_bcf_per_year': numeric_value(
                    model.expansion_in_service[r, y]
                ),
                'available_capacity_bcf_per_year': capacity,
                'production_bcf_per_year': q,
                'utilization': q / capacity if capacity > 0 else None,
                'marginal_production_cost_per_mmbtu': numeric_value(
                    model.marginal_production_cost[r, y]
                )
                if capacity > 0
                else None,
                'regional_gas_price_per_mmbtu': prices[r, y],
                'unserved_bcf_per_year': numeric_value(model.unserved[r, y]),
                'alpha': numeric_value(model.alpha[r, y]),
                'beta': numeric_value(model.beta[r, y]),
                'gamma': numeric_value(model.gamma[r, y]),
                'annual_production_cost_usd': cost,
                'pv_production_cost_usd': weight * cost,
                'annual_capacity_payment_usd': payment,
                'pv_capacity_payment_usd': weight * payment,
            }
        )
    return pd.DataFrame(rows)


def timed_run(common: CommonConfig, settings: GolombekSettings):
    """Build a fresh gas market and time construction and solving independently."""
    start = perf_counter()
    model = build_model(common, settings)
    built = perf_counter()
    status = solve_model(model)
    solved = perf_counter()
    return model, {
        'solver': 'ipopt',
        'status': status,
        'capacity_cost_per_mmbtu': settings.capacity_cost_per_mmbtu,
        'build_seconds': built - start,
        'solve_seconds': solved - built,
        'objective_pv_usd': numeric_value(model.total_cost),
        'final_added_bcf_per_year': sum(
            numeric_value(model.expansion_in_service[r, common.summary_years[-1]])
            for r in model.region_analyze
        ),
    }


def main() -> None:
    """Run and time the standalone prototype with the supplied trial calibration."""
    parser = argparse.ArgumentParser(
        description='Solve the isolated Golombek gas model with Ipopt.'
    )
    parser.add_argument(
        'config', nargs='?', type=Path, default=PROJECT_ROOT / 'run_configs/golombek_ng_config.toml'
    )
    parser.add_argument(
        '--capacity-cost', type=float, help='Annual $/MMBtu of added capacity in service.'
    )
    parser.add_argument(
        '--repeats', type=int, default=1, help='Measured fresh builds and solves after one warm-up.'
    )
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error('--repeats must be positive')
    common, sections = parse_config_file(args.config)
    options = sections['golombek']
    if args.capacity_cost is not None:
        options['capacity_cost_per_mmbtu'] = args.capacity_cost
        common.scenario_name += f'_cost_{args.capacity_cost:g}'
    settings = GolombekSettings.model_validate(options)
    model, sample = timed_run(common, settings)  # warm-up
    measured = []
    for trial in range(1, args.repeats + 1):
        model, sample = timed_run(common, settings)
        measured.append({'trial': trial, **sample})
    timings = pd.DataFrame(measured)
    output = common.make_scenario_dir()
    timings.to_csv(output / 'timings.csv', index=False)
    regional_results(model).to_csv(output / 'golombek_region_year.csv', index=False)
    print(
        f'Ipopt {sample["status"]}. Median build {timings.build_seconds.median():.3f} s, '
        f'solve {timings.solve_seconds.median():.3f} s '
        f'over {args.repeats} measured runs.'
    )
    print(
        f'Final added capacity {timings.final_added_bcf_per_year.iloc[-1]:,.3f} Bcf/year. '
        f'Results in {output}'
    )


if __name__ == '__main__':
    main()
