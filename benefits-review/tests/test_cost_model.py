"""Tests for externally configured token-cost estimates."""

import unittest

from src.cost_model import estimate_model_cost_usd, estimate_pipeline_cost_usd


class CostModelTests(unittest.TestCase):
    def setUp(self):
        self.pricing = {
            "extract-model": {
                "input_per_1m_tokens": 2.0,
                "output_per_1m_tokens": 8.0,
            },
            "audit-model": {
                "input_per_1m_tokens": 3.0,
                "output_per_1m_tokens": 9.0,
            },
        }

    def test_estimates_input_and_output_cost(self):
        estimate = estimate_model_cost_usd(
            "extract-model", 1_000_000, 500_000, self.pricing
        )

        self.assertEqual(estimate, 6.0)

    def test_missing_pricing_returns_none(self):
        self.assertIsNone(
            estimate_model_cost_usd("unknown", 100, 50, self.pricing)
        )

    def test_pipeline_does_not_report_partial_cost(self):
        estimate = estimate_pipeline_cost_usd(
            [
                ("extract-model", 100, 50),
                ("unknown", 100, 50),
            ],
            self.pricing,
        )

        self.assertIsNone(estimate)

    def test_zero_token_disabled_phase_needs_no_pricing(self):
        estimate = estimate_pipeline_cost_usd(
            [("extract-model", 100, 50), ("disabled-model", 0, 0)],
            self.pricing,
        )

        self.assertIsNotNone(estimate)