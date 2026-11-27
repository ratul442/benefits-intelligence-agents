"""Quote-backed topic facts used to compact evidence and target semantic audits."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field

from src.models import ReportRow, TopicSlice


_COMPLEX_FACT_KINDS = {
    "conditional_statistic",
    "shared_limit",
    "multiple_measure",
    "narrative",
}
_COMPLEX_PROMPT_TERMS = (
    "additional comment",
    "all detail",
    "combined",
    "conditional",
    "denominator",
    "each",
    "maximum",
    "multiple",
    "shared",
)
_UNCERTAIN_VALUE_TERMS = ("not provided", "not available", "unclear")
_STOP_WORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from",
    "in", "is", "of", "on", "or", "the", "to", "with",
}


def _normalized_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().casefold()


def _fact_covered_by_row(fact: EvidenceFact, row: ReportRow) -> bool:
    value = (
        row.company_provision if fact.source == "company"
        else row.market_practice
    )
    normalized_value = _normalized_text(value).replace(",", "")
    numeric_tokens = {
        token.replace(",", "")
        for token in re.findall(r"\d+(?:[.,]\d+)*%?", fact.statement)
    }
    if numeric_tokens:
        return all(token in normalized_value for token in numeric_tokens)

    fact_terms = {
        term for term in re.findall(r"[a-z0-9]+", fact.statement.casefold())
        if len(term) > 2 and term not in _STOP_WORDS
    }
    if not fact_terms:
        return False
    value_terms = set(re.findall(r"[a-z0-9]+", normalized_value))
    return len(fact_terms.intersection(value_terms)) / len(fact_terms) >= 0.5


@dataclass(frozen=True)
class EvidenceFact:
    fact_id: str
    source: str
    kind: str
    statement: str
    evidence_quote: str
    comparison_keys: tuple[str, ...]


@dataclass
class FactInventory:
    topic_name: str
    facts: list[EvidenceFact] = field(default_factory=list)
    unsupported_facts: int = 0


@dataclass
class FactInventoryResult:
    inventory: FactInventory
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    processing_time_ms: int = 0
    error: str | None = None


_FACT_INVENTORY_SCHEMA = {
    "type": "json_schema",
    "name": "benefits_review_fact_inventory",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "facts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "fact_id": {"type": "string"},
                        "source": {
                            "type": "string",
                            "enum": ["company", "market"],
                        },
                        "kind": {
                            "type": "string",
                            "enum": [
                                "scalar",
                                "conditional_statistic",
                                "shared_limit",
                                "multiple_measure",
                                "narrative",
                            ],
                        },
                        "statement": {"type": "string"},
                        "evidence_quote": {"type": "string"},
                        "comparison_keys": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                    },
                    "required": [
                        "fact_id",
                        "source",
                        "kind",
                        "statement",
                        "evidence_quote",
                        "comparison_keys",
                    ],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["facts"],
        "additionalProperties": False,
    },
}

_FACT_INVENTORY_INSTRUCTIONS = """Build an exhaustive fact inventory for one benefits topic.
Read every datapoint prompt and both complete source sections. Extract every material Company and Market fact needed to answer those prompts, including explicit absence/not-provided statements, amounts, currencies, percentages, denominators, qualifiers, additional comments, multiple measures, and shared limits.
Map each fact to every comparison_key it applies to. Use conditional_statistic when a percentage is conditional on a subset, shared_limit when one limit applies to multiple services, multiple_measure when a prompt requires more than one measure, and narrative for material non-scalar details.
Every fact must contain an exact verbatim quotation from the corresponding source. Do not infer, calculate, summarize away qualifiers, or use outside knowledge.
"""


def apply_fact_inventory(
    topic_slice: TopicSlice,
    raw_facts: list[dict],
) -> FactInventory:
    """Accept only uniquely identified facts with quotes in the stated source."""
    allowed_keys = {item.comparison_key for item in topic_slice.datapoints}
    seen_ids: set[str] = set()
    accepted: list[EvidenceFact] = []
    unsupported = 0

    for raw in raw_facts:
        fact_id = str(raw.get("fact_id", "")).strip()
        source = str(raw.get("source", "")).strip().casefold()
        kind = str(raw.get("kind", "scalar")).strip().casefold()
        statement = str(raw.get("statement", "")).strip()
        evidence_quote = str(raw.get("evidence_quote", "")).strip()
        comparison_keys = tuple(dict.fromkeys(
            str(key).strip()
            for key in raw.get("comparison_keys", [])
            if str(key).strip() in allowed_keys
        ))
        evidence = (
            topic_slice.company_slice if source == "company"
            else topic_slice.market_slice if source == "market"
            else ""
        )
        supported = bool(
            fact_id
            and fact_id not in seen_ids
            and statement
            and evidence_quote
            and comparison_keys
            and _normalized_text(evidence_quote) in _normalized_text(evidence)
        )
        if not supported:
            unsupported += 1
            continue
        seen_ids.add(fact_id)
        accepted.append(EvidenceFact(
            fact_id=fact_id,
            source=source,
            kind=kind,
            statement=statement,
            evidence_quote=evidence_quote,
            comparison_keys=comparison_keys,
        ))

    return FactInventory(
        topic_name=topic_slice.topic_name,
        facts=accepted,
        unsupported_facts=unsupported,
    )


def compact_topic_slice(
    topic_slice: TopicSlice,
    inventory: FactInventory,
) -> TopicSlice:
    """Replace repeated raw topic text with quote-backed facts for this batch."""
    batch_keys = {item.comparison_key for item in topic_slice.datapoints}

    def compact(source: str) -> str:
        facts = [
            {
                "fact_id": fact.fact_id,
                "kind": fact.kind,
                "statement": fact.statement,
                "evidence_quote": fact.evidence_quote,
                "comparison_keys": list(fact.comparison_keys),
            }
            for fact in inventory.facts
            if fact.source == source and batch_keys.intersection(fact.comparison_keys)
        ]
        return "QUOTE-BACKED FACT INVENTORY (JSON):\n" + json.dumps(
            facts, ensure_ascii=True, indent=2
        )

    return topic_slice.model_copy(update={
        "company_slice": compact("company"),
        "market_slice": compact("market"),
    })


def can_compact_topic_slice(
    topic_slice: TopicSlice,
    inventory: FactInventory,
) -> bool:
    """Require at least one verified mapped fact for every requested datapoint."""
    expected_sources = set()
    if topic_slice.company_slice.strip():
        expected_sources.add("company")
    if topic_slice.market_slice.strip():
        expected_sources.add("market")
    mapped_sources: dict[str, set[str]] = {}
    for fact in inventory.facts:
        for key in fact.comparison_keys:
            mapped_sources.setdefault(key, set()).add(fact.source)
    return bool(inventory.facts) and all(
        expected_sources.issubset(mapped_sources.get(item.comparison_key, set()))
        for item in topic_slice.datapoints
    )


async def build_fact_inventory(
    client,
    topic_slice: TopicSlice,
    model: str,
    model_parameters: dict,
    max_output_tokens: int,
) -> FactInventoryResult:
    """Build and verify one reusable inventory for a complete topic."""
    started = time.perf_counter()
    payload = {
        "topic": topic_slice.topic_name,
        "company_evidence": topic_slice.company_slice,
        "market_evidence": topic_slice.market_slice,
        "datapoints": [
            {
                "comparison_key": item.comparison_key,
                "pretty_name": item.pretty_name,
                "original_prompt": item.company_prompt,
            }
            for item in topic_slice.datapoints
        ],
    }
    try:
        response = await client.responses.create(
            model=model,
            instructions=_FACT_INVENTORY_INSTRUCTIONS,
            input=[{"role": "user", "content": json.dumps(payload, ensure_ascii=True)}],
            max_output_tokens=max_output_tokens,
            text={"format": _FACT_INVENTORY_SCHEMA},
            store=True,
            **model_parameters,
        )
        raw = json.loads(response.output_text or "{}")
        inventory = apply_fact_inventory(topic_slice, raw.get("facts", []))
        usage = response.usage
        return FactInventoryResult(
            inventory=inventory,
            input_tokens=getattr(usage, "input_tokens", 0) if usage else 0,
            output_tokens=getattr(usage, "output_tokens", 0) if usage else 0,
            total_tokens=getattr(usage, "total_tokens", 0) if usage else 0,
            processing_time_ms=int((time.perf_counter() - started) * 1000),
        )
    except Exception as exc:
        return FactInventoryResult(
            inventory=FactInventory(topic_name=topic_slice.topic_name),
            processing_time_ms=int((time.perf_counter() - started) * 1000),
            error=str(exc),
        )


def select_rows_for_semantic_audit(
    rows: list[ReportRow],
    topic_slice: TopicSlice,
    inventory: FactInventory,
) -> list[ReportRow]:
    """Select rows whose mapped evidence is absent, compound, or uncertain."""
    facts_by_key: dict[str, list[EvidenceFact]] = {}
    for fact in inventory.facts:
        for key in fact.comparison_keys:
            facts_by_key.setdefault(key, []).append(fact)
    prompts = {
        item.comparison_key: item.company_prompt.casefold()
        for item in topic_slice.datapoints
    }

    selected: list[ReportRow] = []
    for row in rows:
        facts = facts_by_key.get(row.comparison_key, [])
        values = f"{row.company_provision} {row.market_practice}".casefold()
        prompt = prompts.get(row.comparison_key, "")
        is_risky = (
            not facts
            or len(facts) > 2
            or any(fact.kind in _COMPLEX_FACT_KINDS for fact in facts)
            or any(not _fact_covered_by_row(fact, row) for fact in facts)
            or any(term in prompt for term in _COMPLEX_PROMPT_TERMS)
            or any(term in values for term in _UNCERTAIN_VALUE_TERMS)
            or row.validation_status == "review"
            or not row.customer_safe
        )
        if is_risky:
            selected.append(row)
    return selected