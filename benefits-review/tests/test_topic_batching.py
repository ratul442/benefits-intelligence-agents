"""Regression tests for bounded topic batching and omission retries."""

import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from src.config import settings
from src.fact_inventory import apply_fact_inventory
from src.models import DatapointEntry, InvocationRequest, TopicSlice
from src.orchestrator import (
    _model_request_parameters,
    _process_single_topic,
    _validation_policy_error,
    run_benefits_review,
)
from src.topic_slicer import slice_payloads


def _datapoint(index: int) -> DatapointEntry:
    return DatapointEntry(
        comparison_key=f"health_{index}",
        pretty_name=f"Health {index}",
        benefit_topic="Healthcare",
        company_prompt=f"Extract health datapoint {index}.",
    )


def _response_rows(keys: list[str]):
    rows = [
        {
            "comparison_key": key,
            "pretty_name": key,
            "company_provision": "Company fact",
            "market_practice": "Market fact",
            "market_alignment": "= Broadly Aligned",
        }
        for key in keys
    ]
    return SimpleNamespace(
        output_text=json.dumps({"rows": rows}),
        usage=SimpleNamespace(
            input_tokens=70,
            output_tokens=30,
            total_tokens=100,
        ),
    )


def _response_inventory(keys: list[str]):
    facts = []
    for key in keys:
        facts.extend([
            {
                "fact_id": f"company-{key}",
                "source": "company",
                "kind": "scalar",
                "statement": "Company fact",
                "evidence_quote": "Complete company section",
                "comparison_keys": [key],
            },
            {
                "fact_id": f"market-{key}",
                "source": "market",
                "kind": "scalar",
                "statement": "Market fact",
                "evidence_quote": "Complete market section",
                "comparison_keys": [key],
            },
        ])
    return SimpleNamespace(
        output_text=json.dumps({"facts": facts}),
        usage=SimpleNamespace(
            input_tokens=70,
            output_tokens=30,
            total_tokens=100,
        ),
    )


def _response_audits(keys: list[str]):
    checks = [
        "company_prompt_complete",
        "market_prompt_complete",
        "additional_comments_checked",
        "conditional_denominators_checked",
        "multiple_measures_checked",
        "shared_limits_checked",
    ]
    audits = [
        {
            "comparison_key": key,
            "status": "complete",
            "company_provision": "Company fact",
            "market_practice": "Market fact",
            "missing_facts": [],
            "company_evidence_quotes": [],
            "market_evidence_quotes": [],
            "completed_checks": checks,
        }
        for key in keys
    ]
    return SimpleNamespace(
        output_text=json.dumps({"audits": audits}),
        usage=SimpleNamespace(
            input_tokens=70,
            output_tokens=30,
            total_tokens=100,
        ),
    )


class _Responses:
    def __init__(self, outputs, delay=0):
        self.outputs = iter(outputs)
        self.calls = []
        self.delay = delay

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        output = next(self.outputs)
        if self.delay:
            await asyncio.sleep(self.delay)
        return output


class TopicBatchingTests(unittest.TestCase):
    def test_large_topic_uses_complete_source_in_batches_of_15(self):
        catalog = [_datapoint(index) for index in range(47)]
        company = "## Healthcare\n\nComplete company healthcare section"
        market = "## Healthcare\n\nComplete market healthcare section"

        slices = slice_payloads(company, market, catalog)

        self.assertEqual([len(item.datapoints) for item in slices], [15, 15, 15, 2])
        self.assertEqual([item.batch_index for item in slices], [1, 2, 3, 4])
        self.assertTrue(all(item.batch_count == 4 for item in slices))
        self.assertTrue(all(item.company_slice == slices[0].company_slice for item in slices))
        self.assertTrue(all(item.market_slice == slices[0].market_slice for item in slices))
        self.assertEqual(
            [dp.comparison_key for item in slices for dp in item.datapoints],
            [dp.comparison_key for dp in catalog],
        )

    def test_batch_size_can_be_configured(self):
        catalog = [_datapoint(index) for index in range(12)]

        slices = slice_payloads(
            "## Healthcare\n\nCompany evidence",
            "## Healthcare\n\nMarket evidence",
            catalog,
            max_datapoints_per_batch=5,
        )

        self.assertEqual([len(item.datapoints) for item in slices], [5, 5, 2])
        self.assertTrue(all(item.batch_count == 3 for item in slices))

    def test_gpt5_terra_uses_reasoning_without_sampling_parameters(self):
        parameters = _model_request_parameters("gpt-5.6-terra")

        self.assertEqual(parameters, {"reasoning": {"effort": "low"}})
        self.assertNotIn("temperature", parameters)
        self.assertNotIn("top_p", parameters)

    def test_gpt41_keeps_temperature_without_reasoning(self):
        parameters = _model_request_parameters("gpt-4.1")

        self.assertEqual(parameters["temperature"], 0.0)
        self.assertNotIn("reasoning", parameters)

    def test_audit_reasoning_can_differ_from_extraction(self):
        parameters = _model_request_parameters("gpt-5.6-sol", "medium")

        self.assertEqual(parameters, {"reasoning": {"effort": "medium"}})

    def test_strict_validation_escalates_review_rows(self):
        self.assertIsNotNone(_validation_policy_error(2, "strict"))
        self.assertIsNone(_validation_policy_error(2, "review"))


class TopicRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_omitted_key_is_retried_and_recovered(self):
        datapoints = [_datapoint(index) for index in range(3)]
        responses = _Responses([
            _response_rows(["health_0", "health_2"]),
            _response_rows(["health_1"]),
        ])
        client = SimpleNamespace(responses=responses)
        topic_slice = TopicSlice(
            topic_name="Healthcare",
            company_slice="## Healthcare\n\nComplete company section",
            market_slice="## Healthcare\n\nComplete market section",
            datapoints=datapoints,
        )

        result = await _process_single_topic(client, topic_slice, "test-model", "SGP")

        self.assertEqual(len(responses.calls), 2)
        self.assertEqual(result.initially_missing_keys, ["health_1"])
        self.assertEqual(result.recovered_keys, ["health_1"])
        self.assertEqual(result.model_omitted_keys, ["health_1"])
        self.assertEqual(result.parser_dropped_keys, [])
        self.assertEqual(result.input_tokens, 140)
        self.assertEqual(result.output_tokens, 60)
        self.assertEqual(result.token_usage, 200)
        self.assertTrue(result.started_at)
        self.assertTrue(result.ended_at)
        self.assertGreaterEqual(result.retry_time_ms, 0)
        self.assertEqual(
            {row.comparison_key for row in result.rows},
            {"health_0", "health_1", "health_2"},
        )
        retry_input = responses.calls[1]["input"][0]["content"]
        self.assertIn("health_1", retry_input)
        self.assertNotIn("health_0", retry_input)
        self.assertIn("Complete company section", retry_input)
        self.assertIn("Complete market section", retry_input)

    async def test_pipeline_publishes_rows_and_execution_telemetry(self):
        datapoints = [_datapoint(index) for index in range(16)]
        responses = _Responses(
            [
                _response_rows([f"health_{index}" for index in range(15)]),
                _response_rows(["health_15"]),
            ],
            delay=0.01,
        )
        client = SimpleNamespace(responses=responses)
        request = InvocationRequest(
            request_id="telemetry-test",
            country="SGP",
            company_payload="## Healthcare\n\nComplete company section",
            market_payload="## Healthcare\n\nComplete market section",
            datapoints_catalog=datapoints,
        )
        events = []

        async def capture(event):
            events.append(event)

        response = await run_benefits_review(
            request,
            client,
            model="test-model",
            event_callback=capture,
        )

        self.assertEqual(response.status, "completed")
        self.assertEqual([event["type"] for event in events].count("row"), 16)
        self.assertTrue(all(
            event["provisional"] for event in events if event["type"] == "row"
        ))
        self.assertEqual(response.metadata.streamed_rows, 16)
        self.assertIsNotNone(response.metadata.time_to_first_row_ms)
        self.assertEqual(response.metadata.peak_concurrency, 2)
        self.assertEqual(len(response.metadata.batch_telemetry), 2)
        batch = response.metadata.batch_telemetry[0]
        self.assertEqual(batch.input_tokens, 70)
        self.assertEqual(batch.output_tokens, 30)
        self.assertEqual(batch.total_tokens, 100)
        self.assertEqual(batch.extraction_input_tokens, 70)
        self.assertEqual(batch.extraction_output_tokens, 30)
        self.assertEqual(batch.retry_input_tokens, 0)
        self.assertEqual(batch.audit_input_tokens, 0)
        self.assertGreaterEqual(batch.extraction_llm_time_ms, 0)
        self.assertTrue(batch.started_at)
        self.assertTrue(batch.ended_at)
        self.assertEqual(
            {event.event for event in response.metadata.concurrency_timeline},
            {"queued", "started", "finished"},
        )

    async def test_fact_inventory_compacts_batches_and_skips_simple_audits(self):
        datapoints = [_datapoint(index) for index in range(16)]
        keys = [item.comparison_key for item in datapoints]
        responses = _Responses([
            _response_inventory(keys),
            _response_rows(keys[:15]),
            _response_rows(keys[15:]),
        ])
        client = SimpleNamespace(responses=responses)
        request = InvocationRequest(
            request_id="fact-inventory-test",
            country="SGP",
            company_payload="## Healthcare\n\nComplete company section",
            market_payload="## Healthcare\n\nComplete market section",
            datapoints_catalog=datapoints,
        )

        with (
            patch.object(settings, "enable_fact_inventory", True),
            patch.object(settings, "enable_semantic_audit", True),
            patch.object(settings, "enable_targeted_semantic_audit", True),
            patch.object(settings, "fact_inventory_model", "test-model"),
            patch.object(settings, "semantic_audit_model", "test-model"),
        ):
            response = await run_benefits_review(
                request,
                client,
                model="test-model",
            )

        self.assertEqual(response.status, "completed")
        self.assertEqual(len(responses.calls), 3)
        self.assertEqual(response.metadata.total_tokens, 300)
        self.assertEqual(response.metadata.fact_inventory_topics, 1)
        self.assertEqual(response.metadata.fact_inventory_facts, 32)
        self.assertEqual(response.metadata.fact_inventory_total_tokens, 100)
        self.assertEqual(response.metadata.compacted_batches, 2)
        self.assertEqual(response.metadata.full_context_fallback_batches, 0)
        self.assertEqual(response.metadata.semantic_audit_skipped_rows, 16)
        self.assertEqual(response.metadata.semantically_audited_rows, 0)
        self.assertTrue(all(
            "QUOTE-BACKED FACT INVENTORY" in call["input"][0]["content"]
            for call in responses.calls[1:]
        ))

    async def test_targeted_audit_keeps_complex_row_and_merges_subset(self):
        datapoints = [
            _datapoint(0),
            _datapoint(1).model_copy(update={
                "company_prompt": "Preserve the conditional denominator."
            }),
        ]
        topic_slice = TopicSlice(
            topic_name="Healthcare",
            company_slice="## Healthcare\n\nComplete company section",
            market_slice="## Healthcare\n\nComplete market section",
            datapoints=datapoints,
        )
        inventory = apply_fact_inventory(topic_slice, [
            {
                "fact_id": "company-simple",
                "source": "company",
                "kind": "scalar",
                "statement": "Simple fact.",
                "evidence_quote": "Complete company section",
                "comparison_keys": ["health_0"],
            },
            {
                "fact_id": "market-simple",
                "source": "market",
                "kind": "scalar",
                "statement": "Market fact",
                "evidence_quote": "Complete market section",
                "comparison_keys": ["health_0"],
            },
            {
                "fact_id": "company-conditional",
                "source": "company",
                "kind": "scalar",
                "statement": "Company fact",
                "evidence_quote": "Complete company section",
                "comparison_keys": ["health_1"],
            },
            {
                "fact_id": "market-conditional",
                "source": "market",
                "kind": "conditional_statistic",
                "statement": "Conditional fact.",
                "evidence_quote": "Complete market section",
                "comparison_keys": ["health_1"],
            },
        ])
        responses = _Responses([
            _response_rows(["health_0", "health_1"]),
            _response_audits(["health_1"]),
        ])
        client = SimpleNamespace(responses=responses)

        with (
            patch.object(settings, "enable_semantic_audit", True),
            patch.object(settings, "enable_targeted_semantic_audit", True),
            patch.object(settings, "semantic_audit_model", "test-model"),
        ):
            result = await _process_single_topic(
                client,
                topic_slice,
                "test-model",
                "SGP",
                fact_inventory=inventory,
            )

        self.assertEqual(len(responses.calls), 2)
        self.assertEqual(result.semantically_audited_rows, 1)
        self.assertEqual(result.semantic_audit_skipped_rows, 1)
        self.assertEqual(len(result.rows), 2)
        audit_input = responses.calls[1]["input"][0]["content"]
        self.assertIn("health_1", audit_input)
        self.assertNotIn('"comparison_key": "health_0"', audit_input)


if __name__ == "__main__":
    unittest.main()