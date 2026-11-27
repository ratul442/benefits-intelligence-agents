# Benefits Review Configuration and Handoff Guide

This guide defines the supported runtime controls for model experiments,
operations, and team handoff. Configuration is injected through environment
variables; source edits are not required when changing a supported profile.

![Benefits Review configurable processing architecture](docs/benefits-review-architecture.svg)

## Processing flow

1. Load exactly one Standard or Simplified datapoint catalog.
2. Slice Company and Market evidence by benefit topic.
3. Split each topic into bounded datapoint batches.
4. Run extraction batches under the configured concurrency limit.
5. Retry keys omitted from model output once.
6. Optionally run semantic auditing.
7. Apply deterministic alignment, parent-child rules, placeholders, and format
   validation.
8. Return provisional SSE rows followed by the authoritative final report and
   execution diagnostics.

The golden dataset is evaluation-only. It must never be supplied to the runtime
pipeline or included in model prompts.

## Runtime controls

| Capability | Environment variable | Default |
| --- | --- | --- |
| Extraction model | `AZURE_AI_MODEL_DEPLOYMENT_NAME` | Required |
| Extraction reasoning | `LLM_REASONING_EFFORT` | `low` |
| Extraction output limit | `LLM_MAX_TOKENS` | `16384` |
| Semantic audit | `ENABLE_SEMANTIC_AUDIT` | `false` |
| Audit model | `SEMANTIC_AUDIT_MODEL` | Extraction model |
| Audit reasoning | `SEMANTIC_AUDIT_REASONING_EFFORT` | `low` |
| Audit output limit | `SEMANTIC_AUDIT_MAX_TOKENS` | `16384` |
| Prompt catalog mode | `CATALOG_MODE` | `standard` |
| Explicit catalog override | `CATALOG_PATH` | Empty |
| Datapoints per batch | `MAX_DATAPOINTS_PER_BATCH` | `15` |
| Concurrent batches | `MAX_CONCURRENT_TOPICS` | `9` |
| Validation failure policy | `VALIDATION_FAILURE_POLICY` | `review` |
| Model pricing | `MODEL_PRICING_JSON` | `{}` |
| Pricing provenance | `PRICING_SOURCE` | Empty |

`MAX_DATAPOINTS_PER_BATCH` accepts values from 1 through 50. Changing it may
affect factual completeness, context size, latency, and cost, so benchmark the
change before production adoption.

## Catalog selection

`CATALOG_MODE=standard` loads:

```text
data/catalog/datapoints_catalog.json
```

`CATALOG_MODE=simplified` loads:

```text
data/catalog/datapoints_catalog_simplified.json
```

The loader never substitutes one mode for the other. A custom file can be
selected with `CATALOG_PATH`; relative paths resolve from the `benefits-review`
directory. Each generated catalog must preserve the authoritative comparison
keys, source order, alignment rules, and output rules.

Generate the Simplified catalog from the approved V2 CSV:

```powershell
python scripts/convert_glb_catalog.py `
  data/source_catalogs/GLB_Benefit_Datapoints_Full_V2.csv `
  data/catalog/datapoints_catalog_simplified.json `
  --version glb-v2-simplified
```

Before testing, compare V1 and V2 row counts and comparison-key sets. Catalog
coverage differences must be reported separately from prompt-quality results.

## Validation policy

Deterministic schema, completeness, alignment, parent-child, and output-format
validation always runs.

- `review`: complete the invocation and flag unsafe or uncertain rows for human
  review. This is the operational default.
- `strict`: retain all rows and diagnostics, but mark the invocation `partial`
  when any row requires review.

Semantic auditing is an independent optional model phase controlled by
`ENABLE_SEMANTIC_AUDIT`. Disabling it does not disable deterministic validation,
missing-key retry, alignment, placeholders, or telemetry.

## Controlled comparison profiles

### Luna extraction with Sol audit baseline

```text
AZURE_AI_MODEL_DEPLOYMENT_NAME=gpt-5.6-luna
LLM_REASONING_EFFORT=low
ENABLE_SEMANTIC_AUDIT=true
SEMANTIC_AUDIT_MODEL=gpt-5.6-sol
SEMANTIC_AUDIT_REASONING_EFFORT=low
CATALOG_MODE=standard
ENABLE_FACT_INVENTORY=false
ENABLE_TARGETED_SEMANTIC_AUDIT=false
```

### Sol-only with V1 Standard prompts

```text
AZURE_AI_MODEL_DEPLOYMENT_NAME=gpt-5.6-sol
LLM_REASONING_EFFORT=low
ENABLE_SEMANTIC_AUDIT=false
CATALOG_MODE=standard
ENABLE_FACT_INVENTORY=false
ENABLE_TARGETED_SEMANTIC_AUDIT=false
```

### Sol-only with V2 Simplified prompts

```text
AZURE_AI_MODEL_DEPLOYMENT_NAME=gpt-5.6-sol
LLM_REASONING_EFFORT=low
ENABLE_SEMANTIC_AUDIT=false
CATALOG_MODE=simplified
ENABLE_FACT_INVENTORY=false
ENABLE_TARGETED_SEMANTIC_AUDIT=false
```

Use identical source documents, batch size, concurrency, reasoning effort, token
limits, and golden-dataset scoring for all controlled comparisons.

## Diagnostics

Final metadata reports:

- Extraction model and reasoning effort.
- Catalog mode/version, batch size, and configured concurrency.
- Audit enablement, model, and reasoning effort.
- Per-batch timestamps, durations, retries, token usage, and estimated cost.
- Observed concurrency timeline and peak.
- Pipeline phase timings, total latency, and time to first provisional row.
- Extraction, audit, fact-inventory, and total token and cost breakdowns.
- Validation summary and deployment traceability fields.

Summed model durations can overlap under concurrency and are not wall-clock
duration. Use `processing_time_ms` for total elapsed time.

## Cost estimation

Pricing is intentionally not hardcoded. Supply approved current rates as USD per
one million tokens:

```text
MODEL_PRICING_JSON={"gpt-5.6-luna":{"input_per_1m_tokens":0,"output_per_1m_tokens":0},"gpt-5.6-sol":{"input_per_1m_tokens":0,"output_per_1m_tokens":0}}
PRICING_SOURCE=Approved pricing reference and effective date
```

Replace zero placeholders with approved rates. When an active model has no
configured rate, `estimated_cost_usd` is `null`; the service never reports an
incomplete estimate as a total.

## Ownership checklist

- Keep V1 and V2 source CSVs immutable and versioned outside runtime output.
- Record image digest, environment profile, catalog version, and prompt version
  for every benchmark.
- Keep Company and Market inputs identical across comparison runs.
- Store golden datasets and scoring tools outside the deployed image.
- Review pricing configuration before publishing estimated costs.
- Promote a profile only after factual accuracy and completeness meet the agreed
  benchmark threshold.