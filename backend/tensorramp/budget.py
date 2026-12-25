"""Validation contract only; no billing authorization or accounting is implemented."""
from dataclasses import dataclass
from decimal import Decimal

@dataclass(frozen=True)
class ExperimentBudget:
    max_input_tokens: int
    max_output_tokens: int
    max_requests: int
    max_concurrent_requests: int
    max_retries: int
    max_estimated_cost: Decimal

    def __post_init__(self):
        for name in ('max_input_tokens', 'max_output_tokens', 'max_requests', 'max_concurrent_requests'):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f'{name} must be a positive integer')
        if type(self.max_retries) is not int or self.max_retries < 0:
            raise ValueError('max_retries must be a nonnegative integer')
        if not isinstance(self.max_estimated_cost, Decimal) or not self.max_estimated_cost.is_finite() or self.max_estimated_cost <= 0:
            raise ValueError('max_estimated_cost must be a positive finite Decimal')
        if self.max_concurrent_requests > self.max_requests:
            raise ValueError('concurrency cannot exceed total requests')
