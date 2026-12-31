"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/11/26

Settings for myopic execution, read from the optional ``[common.myopic]`` table

"""

from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class MyopicConfig(BaseModel):
    """Settings for a myopic run.

    Required (as ``[common.myopic]``) only by the myopic run modes.  Unknown keys are rejected.

    Attributes
    ----------
    view : int
        Number of analysis years optimized in each window, including its base year.
    step : int
        Number of analysis years advanced between windows; ``1 <= step <= view``.
    unmet_load_reversion : bool
        Whether a solve that leans on unmet load (``IterationStatus.PENALTY``) reverts the window
        like a failed solve.  If False, it is accepted and the run steps forward.
    """

    model_config = ConfigDict(extra='forbid')

    view: int = Field(ge=1)
    step: int = Field(ge=1)
    unmet_load_reversion: bool = False

    @model_validator(mode='after')
    def check_step_within_view(self) -> Self:
        """Require ``step <= view``, so consecutive windows leave no analysis year unsolved."""
        if self.step > self.view:
            raise ValueError(f'myopic step ({self.step}) must not exceed view ({self.view})')
        return self
