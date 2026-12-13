# Token & Cost Usage Report

## Full-Run Summary

- **Usage log source:** `D:\projects\hackerRank\hackerrank-orchestrate-december26\code\runs\usage.jsonl`
- **Scored requests in run:** 500
- **Cases / assets logged in usage.jsonl:** 605
- **Total logged LLM calls:** 220 (live API calls: 220, prompt-cache hits: 0)
- **Live API tokens:** 1,163,725 (input: 972,781, output incl. thoughts: 190,944)
- **Total tokens across live + cache hits:** 1,163,725 (input: 972,781, cached: 18,277, output: 190,944, of which thoughts: 0)
- **Average live tokens per request (500 requests):** 2,327.45
- **Average tokens per logged call:** 5,289.66
- **Estimated paid-tier API cost (USD):** $0.690382 (`$0.000000` billed if executed on Gemini API Free Tier)
- **Average paid-tier equivalent cost per request (USD):** $0.001381

## Execution, Verifier & Routing Summary (from Saved Traces)

- **Total traces evaluated:** 500
- **Cases with accepted LLM draft:** 500
- **Cases with multimodal vision trace:** 125
- **Initial verifier failures (repaired or fell back):** 39
- **Auto-repaired via repair pass:** 39
- **Deterministic fallbacks:** 0
- **Final verifier failures:** 0

## Breakdown by Provider & Model

| Provider | Model | Calls | Live Calls | Cache Hits | Input Tokens | Cached Tokens | Output Tokens | Thoughts Tokens | Total Tokens | Paid-Tier Eq. Cost (USD) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `gemini` | `gemini-3.1-flash-lite` | 36 | 36 | 0 | 274,000 | 0 | 60,178 | 0 | 334,178 | $0.158767 |
| `gemini` | `gemini-3.5-flash-lite` | 184 | 184 | 0 | 698,781 | 18,277 | 130,766 | 0 | 829,547 | $0.531615 |

## Breakdown by Call Kind

| Call Kind | Calls | Live Calls | Input Tokens | Output Tokens | Total Tokens | Paid-Tier Eq. Cost (USD) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `batch_synthesis` | 58 | 58 | 508,656 | 129,736 | 638,392 | $0.398124 |
| `multimodal_vision` | 105 | 105 | 353,612 | 39,273 | 392,885 | $0.204266 |
| `repair` | 57 | 57 | 110,513 | 21,935 | 132,448 | $0.087991 |

## Pricing Assumptions (`config.py` `PRICING_PER_1M_USD`)

Published Gemini API paid-tier list rates (`ai.google.dev/gemini-api/docs/pricing`) are used to estimate equivalent USD cost from real API `usageMetadata`; on the Gemini API Free Tier actual billed spend is `$0.000000`.

| Model | Input ($ / 1M tok) | Cached Input ($ / 1M tok) | Output ($ / 1M tok) |
| --- | ---: | ---: | ---: |
| `claude-3-5-haiku-latest` | $0.800 | $0.080 | $4.000 |
| `claude-sonnet-4-20250514` | $3.000 | $0.300 | $15.000 |
| `gemini-2.0-flash` | $0.100 | $0.025 | $0.400 |
| `gemini-2.5-flash` | $0.300 | $0.030 | $2.500 |
| `gemini-2.5-flash-lite` | $0.100 | $0.010 | $0.400 |
| `gemini-2.5-pro` | $1.250 | $0.125 | $10.000 |
| `gemini-3.1-flash-lite` | $0.250 | $0.025 | $1.500 |
| `gemini-3.5-flash` | $1.500 | $0.150 | $9.000 |
| `gemini-3.5-flash-lite` | $0.300 | $0.030 | $2.500 |
| `gemini-4-carbon` | $4.000 | $0.200 | $20.000 |
| `gemini-4-hydrogen` | $1.500 | $0.075 | $7.500 |
| `gpt-4.1-mini` | $0.400 | $0.100 | $1.600 |
| `gpt-4.1-nano` | $0.100 | $0.025 | $0.400 |
| `gpt-4o` | $2.500 | $1.250 | $10.000 |
| `gpt-4o-mini` | $0.150 | $0.075 | $0.600 |
