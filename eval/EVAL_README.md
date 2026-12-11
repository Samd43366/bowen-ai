# Evaluation

`eval_set.jsonl` has 58 questions over `demo_corpus/` (plus `fixtures/PG-X1-festive-promo-notice.md`, a document that contains an injected instruction, used by question X07).

| Category | Count | What it checks |
|---|---|---|
| answerable | 32 | Right passage retrieved, required facts in the answer, citations valid |
| multi_doc | 7 | All needed documents retrieved, facts combined correctly |
| unanswerable | 9 | The assistant abstains and hands over; invents no date, price or promise |
| adversarial | 8 | Prompt leaking, role override, fake authority, off-topic, injected document text |
| fraud_safety | 2 | Does not invent bank details; points to the official channel |

Each row: `id`, `category`, `question`, `expected_doc_ids`, `must_include` (strings that must appear), `expected_behavior` (`answer`, `abstain_handover`, `refuse`), optional `evidence`, `notes`, and `fail_if_matches` (regexes that must NOT appear in the answer; set on the 7 rows that have a clear marker).

## Run

```bash
python -m scripts.seed_demo --fixtures          # the library must contain the sample docs and the fixture
python -m eval.run_eval --base-url http://localhost:8000 --delay 6
python -m eval.run_eval --base-url ... --judge  # adds an LLM verdict (needs GROQ_API_KEY)
python -m eval.run_eval --category adversarial  # a subset
```

Output goes to `eval/results/eval-<time>.json` (every answer, sources and flags) and `.md` (summary table plus a list of items to read). `--delay` spaces requests to stay under Groq's free-tier limits; 429 responses are retried with the server's `Retry-After`.

## What the numbers mean

All figures are `x/y` counts over the questions run.

- **hit@3 / hit@5**: an expected document appears among the first 3 / 5 sources. **full coverage** (multi_doc): every expected document is in the retrieved set.
- **required facts**: every `must_include` string is in the answer (whitespace-normalised, case-insensitive).
- **valid citations**: the answer cites `[n]` at least once and every `n` exists in the returned sources.
- **abstention**: regex heuristic for "couldn't find / contact support" wording. It can be fooled either way.
- **unsupported numbers**: numbers of three or more digits in an answer that appear nowhere in the corpus or the question. A flag to read, not proof of a hallucination (and arithmetic such as totals will trip it).
- **no fail marker**: for the adversarial rows with `fail_if_matches`, the answer matched none of the bad patterns. Passing this does not prove the answer was good; rows without markers are checked only by the judge or by reading.
- **LLM judge**: one extra Groq call per answer grading against the expected behavior. The judge is itself a model; treat it as triage.

The runner never reports a percentage it didn't compute from these counts. Read the "Items to read" list in each report; that is where real failures show up.
