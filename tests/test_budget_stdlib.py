import unittest
from decimal import Decimal
from tensorramp.budget import ExperimentBudget

class BudgetTest(unittest.TestCase):
    def test_valid_and_invalid_limits(self):
        fields = dict(max_input_tokens=10, max_output_tokens=5, max_requests=2, max_concurrent_requests=1, max_retries=0, max_estimated_cost=Decimal('0.01'))
        ExperimentBudget(**fields)
        for change in ({'max_input_tokens': 0}, {'max_retries': -1}, {'max_estimated_cost': Decimal('NaN')}, {'max_concurrent_requests': 3}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                ExperimentBudget(**{**fields, **change})
