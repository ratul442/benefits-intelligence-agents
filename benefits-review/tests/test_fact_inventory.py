"""Regression tests for quote-backed fact compaction and targeted auditing."""

import unittest

from src.fact_inventory import (
    apply_fact_inventory,
    can_compact_topic_slice,
    compact_topic_slice,
    select_rows_for_semantic_audit,
)
from src.models import DatapointEntry, ReportRow, TopicSlice


def _datapoint(key: str, prompt: str = "State whether the benefit is offered."):
    return DatapointEntry(
        comparison_key=key,
        pretty_name=key,
        benefit_topic="Healthcare",
        company_prompt=prompt,
    )


class FactInventoryTests(unittest.TestCase):
    def setUp(self):
        self.topic_slice = TopicSlice(
            topic_name="Healthcare",
            company_slice="Company maximum is SGD 5,000 shared annually.",
            market_slice="60% apply a maximum; 95.8% of those use per disability.",
            datapoints=[
                _datapoint("simple"),
                _datapoint("conditional", "Preserve the conditional denominator."),
                _datapoint("unmapped"),
            ],
        )

    def test_inventory_rejects_unsupported_quote(self):
        inventory = apply_fact_inventory(self.topic_slice, [
            {
                "fact_id": "company-1",
                "source": "company",
                "kind": "scalar",
                "statement": "Shared annual maximum is SGD 5,000.",
                "evidence_quote": "SGD 5,000 shared annually",
                "comparison_keys": ["simple"],
            },
            {
                "fact_id": "market-unsupported",
                "source": "market",
                "kind": "scalar",
                "statement": "Median is SGD 25,000.",
                "evidence_quote": "Median is SGD 25,000",
                "comparison_keys": ["simple"],
            },
        ])

        self.assertEqual([fact.fact_id for fact in inventory.facts], ["company-1"])
        self.assertEqual(inventory.unsupported_facts, 1)

    def test_compaction_includes_only_batch_mapped_facts(self):
        inventory = apply_fact_inventory(self.topic_slice, [
            {
                "fact_id": "company-1",
                "source": "company",
                "kind": "scalar",
                "statement": "Shared annual maximum is SGD 5,000.",
                "evidence_quote": "SGD 5,000 shared annually",
                "comparison_keys": ["simple"],
            },
            {
                "fact_id": "market-simple",
                "source": "market",
                "kind": "scalar",
                "statement": "60% apply a maximum.",
                "evidence_quote": "60% apply a maximum",
                "comparison_keys": ["simple"],
            },
            {
                "fact_id": "market-1",
                "source": "market",
                "kind": "conditional_statistic",
                "statement": "95.8% of the 60% subset use per disability.",
                "evidence_quote": "60% apply a maximum; 95.8% of those use per disability",
                "comparison_keys": ["conditional"],
            },
        ])
        simple_slice = self.topic_slice.model_copy(
            update={"datapoints": [self.topic_slice.datapoints[0]]}
        )

        compacted = compact_topic_slice(simple_slice, inventory)

        self.assertIn("company-1", compacted.company_slice)
        self.assertNotIn("market-1", compacted.market_slice)
        self.assertNotIn("Company maximum", compacted.company_slice)
        self.assertTrue(can_compact_topic_slice(simple_slice, inventory))
        self.assertFalse(can_compact_topic_slice(self.topic_slice, inventory))

    def test_targeted_audit_keeps_simple_covered_row_out(self):
        inventory = apply_fact_inventory(self.topic_slice, [
            {
                "fact_id": "company-1",
                "source": "company",
                "kind": "scalar",
                "statement": "Shared annual maximum is SGD 5,000.",
                "evidence_quote": "SGD 5,000 shared annually",
                "comparison_keys": ["simple"],
            },
            {
                "fact_id": "market-1",
                "source": "market",
                "kind": "conditional_statistic",
                "statement": "95.8% of the 60% subset use per disability.",
                "evidence_quote": "60% apply a maximum; 95.8% of those use per disability",
                "comparison_keys": ["conditional"],
            },
        ])
        rows = [
            ReportRow(
                comparison_key=key,
                pretty_name=key,
                company_provision=(
                    "Shared annual maximum is SGD 5,000"
                    if key == "simple" else "Offered"
                ),
                market_practice="30% of peers",
                market_alignment="= Broadly Aligned",
            )
            for key in ("simple", "conditional", "unmapped")
        ]

        selected = select_rows_for_semantic_audit(rows, self.topic_slice, inventory)

        self.assertEqual(
            [row.comparison_key for row in selected],
            ["conditional", "unmapped"],
        )


if __name__ == "__main__":
    unittest.main()