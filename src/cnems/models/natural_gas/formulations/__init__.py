"""Capacity formulation choices used by the natural gas model and its configuration.

Created as part of the C-NEMS Project.
Written by:  Codex
Written with:  GPT-6 (OpenAI)
Contact:  C-NEMS maintainers (see .github/CODEOWNERS)
Created on:  12/7/26
"""

from collections.abc import Callable
from dataclasses import dataclass

from cnems.models.natural_gas.formulations import fixed_q0, linear, qshift


@dataclass(frozen=True)
class SupplyFormulation:
    """Install an anchor and its matching supply cost on the shared network model."""

    add_anchor: Callable
    add_step_costs: Callable
    shifts_q0: bool = False


FORMULATIONS = {
    'fixed_q0': SupplyFormulation(fixed_q0.add_anchor, fixed_q0.add_step_costs),
    'linear': SupplyFormulation(linear.add_anchor, fixed_q0.add_step_costs),
    'qshift': SupplyFormulation(qshift.add_anchor, qshift.add_step_costs, shifts_q0=True),
}
