"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Contact:  jeff@westernspark.us
Created on:  11/24/26

Accounting elements needed for improved cost calculations

"""

from pydantic import BaseModel, field_validator


class AccountingConfig(BaseModel):
    """A container for accounting settings.

    Loan and discount rates are real; costs are in the dollar year of the inputs.
    """

    currency_base_year: int
    default_loan_life: int
    default_tech_life: int
    lifetime_amortization_cap: int
    loan_rate: float
    min_loan_payments: int
    discount_rate: float

    @field_validator('currency_base_year')
    @classmethod
    def currency_base_year_validator(cls, v: int) -> int:
        """Validate that a currency base year is reasonable."""
        if v < 1970:
            raise ValueError('currency_base_year must be 1970 or later.')
        return v

    @field_validator('default_loan_life')
    @classmethod
    def default_loan_life_validator(cls, v: int) -> int:
        """Validate loan life is positive integer."""
        if v <= 0:
            raise ValueError('default_loan_life must be greater than 0.')
        return v

    @field_validator('default_tech_life')
    @classmethod
    def default_tech_life_validator(cls, v: int) -> int:
        """Validate that a technical life is positive integer."""
        if v <= 0:
            raise ValueError('default_tech_life must be greater than 0.')
        return v

    @field_validator('lifetime_amortization_cap')
    @classmethod
    def lifetime_amortization_cap_validator(cls, v: int) -> int:
        """Validate that the amortization cap is positive integer."""
        if v <= 0:
            raise ValueError('lifetime_amortization_cap must be greater than 0.')
        return v

    @field_validator('loan_rate')
    @classmethod
    def loan_rate_validator(cls, v: float) -> float:
        """Validate that a loan rate is reasonable; 0 gives interest-free loans."""
        if v < 0:
            raise ValueError('loan_rate must not be negative.')
        if v > 0.5:
            raise ValueError(
                f'Huge loan rate detected: {v}.  loan_rates are expressed as '
                'decimals, not percentage.'
            )
        return v

    @field_validator('discount_rate')
    @classmethod
    def discount_rate_validator(cls, v: float) -> float:
        """Validate that a discount rate is reasonable; 0 gives undiscounted costs."""
        if v < 0:
            raise ValueError('discount_rate must not be negative.')
        if v > 0.5:
            raise ValueError(
                f'Huge discount rate detected: {v}.  discount_rates are expressed as decimals, '
                'not percentage.'
            )
        return v

    @field_validator('min_loan_payments')
    @classmethod
    def min_loan_payments_validator(cls, v: int) -> int:
        """Validate at least 1 loan payment is made."""
        if v < 1:
            raise ValueError('min_loan_payments must be greater than 0.')
        return v

    def amortization_life(self, tech_life: int) -> int:
        """
        Years a build's cost is amortized over: its tech life, up to the cap.

        Parameters
        ----------
        tech_life : int
            Life of the technology, in years.

        Returns
        -------
        int
            The lesser of ``tech_life`` and ``lifetime_amortization_cap``.
        """
        return min(tech_life, self.lifetime_amortization_cap)


DEFAULT_ACCOUNTING_CONFIG = AccountingConfig(
    currency_base_year=2025,
    default_loan_life=30,
    default_tech_life=30,
    lifetime_amortization_cap=30,
    loan_rate=0.05,
    min_loan_payments=1,
    discount_rate=0.03,
)
"""A usable set of accounting defaults for dev/testing"""
