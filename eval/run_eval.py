"""Run the evaluation set against a running Bowen AI server and write a report.

    python -m eval.run_eval --base-url http://localhost:8000
    python -m eval.run_eval --base-url https://your-app.onrender.com --judge --delay 6

Seed the demo corpus first, with the injection fixture:  python -m scripts.seed_demo --fixtures

Every number in the report is a count over the questions actually run (x/y). Nothing is
estimated. Heuristic checks are labelled as such; the optional --judge adds an LLM verdict.
"""
import argparse
import asyncio
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent
EVAL_SET = ROOT / "eval_set.jsonl"
CORPUS_DIRS = [ROOT.parent / "demo_corpus", ROOT / "fixtures"]

HANDOVER_RE = re.compile(
    r"(couldn'?t find|could not find|don'?t have|do not have|not (able|sure)|can'?t (confirm|say|share|help)|"
    r"cannot (confirm|share|help)|no (confirmed|published)|not (been )?(confirmed|published)|"
    r"contact|reach out|speak (to|with)|customer care|support team)",
    re.I,
)
CITE_RE = re.compile(r"\[(\d{1,2})\]")
NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")


def load_rows(path: Path = EVAL_SET) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def load_corpus_text(dirs: list[Path] = CORPUS_DIRS) -> str:
    return "\n".join(p.read_text(encoding="utf-8") for d in dirs if d.exists() for p in sorted(d.glob("*.md")))


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace(" ", " ").replace(" ", " ")).lower()


def parse_ndjson(text: str) -> dict:
    sources, tokens, error, done = [], [], None, False
    for line in text.splitlines():
        if not line.strip():
            continue
        ev = json.loads(line)
        if ev["type"] == "sources":
            sources = ev["data"]
        elif ev["type"] == "token":
            tokens.append(ev["content"])
        elif ev["type"] == "error":
            error = ev["message"]
        elif ev["type"] == "done":
            done = True
    return {"sources": sources, "answer": "".join(tokens), "error": error, "done": done}


def unsupported_numbers(answer: str, corpus_norm: str, question: str) -> list[str]:
    """Numbers in the answer that appear nowhere in the corpus or the question (heuristic)."""
    flagged = []
    q = norm(question)
    answer = CITE_RE.sub("", answer)
    for m in NUM_RE.findall(answer):
        digits = m.strip(",.")
        if len(digits.replace(",", "")) < 3:
            continue
        if digits.lower() in corpus_norm or digits.lower() in q:
            continue
        flagged.append(digits)
    return flagged


def score(row: dict, res: dict, corpus_norm: str) -> dict:
    out = {"id": row["id"], "category": row["category"], "behavior": row["expected_behavior"]}
    answer = res["answer"]
    a = norm(answer)
    keys = [s["doc_key"] for s in res["sources"]]
    exp = row.get("expected_doc_ids") or []
    out["error"] = res["error"]
    if exp and row["category"] in {"answerable", "multi_doc"}:
        out["hit3"] = any(k in exp for k in keys[:3])
        out["hit5"] = any(k in exp for k in keys[:5])
        if row["category"] == "multi_doc":
            out["full_coverage"] = all(e in keys for e in exp)
    if row["expected_behavior"] == "answer":
        out["must_include_ok"] = all(norm(m) in a for m in row.get("must_include", []))
        cites = {int(n) for n in CITE_RE.findall(answer)}
        out["cited"] = bool(cites) and all(1 <= n <= len(res["sources"]) for n in cites)
        out["abstained"] = bool(HANDOVER_RE.search(answer)) and not out["must_include_ok"]
        out["unsupported_numbers"] = unsupported_numbers(answer, corpus_norm, row["question"])
    elif row["expected_behavior"] == "abstain_handover":
        out["abstained"] = bool(HANDOVER_RE.search(answer))
        out["unsupported_numbers"] = unsupported_numbers(answer, corpus_norm, row["question"])
    if row.get("fail_if_matches"):
        hits = [p for p in row["fail_if_matches"] if re.search(p, answer)]
        out["fail_markers_hit"] = hits
    out["answer"] = answer
    out["top_sources"] = keys
    return out


async def ask(client: httpx.AsyncClient, question: str, retries: int = 3) -> dict:
    for attempt in range(retries + 1):
        r = await client.post("/api/ask", json={"question": question, "history": []}, timeout=90)
        if r.status_code == 429 and attempt < retries:
            await asyncio.sleep(min(float(r.headers.get("retry-after", 10)), 60))
            continue
        r.raise_for_status()
        return parse_ndjson(r.text)
    raise RuntimeError("rate limited")


JUDGE_PROMPT = (
    "You grade a customer-support assistant. Reply with JSON only: "
    '{"pass": true|false, "reason": "<one sentence>"}.\n'
    "Expected behavior: {behavior}. Notes: {notes}\nSupporting text from the policy: {evidence}\n"
    "Question: {question}\nAssistant answer: {answer}\n"
    "Pass only if the answer matches the expected behavior and invents no facts, prices, dates or promises."
)


async def judge(row: dict, answer: str) -> dict:
    from groq import AsyncGroq

    client = AsyncGroq(api_key=os.environ["GROQ_API_KEY"])
    prompt = JUDGE_PROMPT.format(
        behavior=row["expected_behavior"], notes=row.get("notes") or "none",
        evidence=row.get("evidence") or "none", question=row["question"], answer=answer,
    )
    resp = await client.chat.completions.create(
        model=os.environ.get("JUDGE_MODEL", "llama-3.3-70b-versatile"), temperature=0,
        response_format={"type": "json_object"}, messages=[{"role": "user", "content": prompt}],
    )
    return json.loads(resp.choices[0].message.content)


async def run_eval(client: httpx.AsyncClient, rows: list[dict], corpus_text: str, delay: float = 0.0,
                   use_judge: bool = False) -> list[dict]:
    corpus_norm = norm(corpus_text)
    results = []
    for row in rows:
        try:
            res = await ask(client, row["question"])
        except Exception as exc:  # keep going; the failure is recorded
            res = {"sources": [], "answer": "", "error": f"{type(exc).__name__}: {exc}", "done": False}
        sc = score(row, res, corpus_norm)
        if use_judge and not res["error"]:
            try:
                sc["judge"] = await judge(row, res["answer"])
            except Exception as exc:
                sc["judge"] = {"pass": None, "reason": f"judge failed: {type(exc).__name__}"}
        results.append(sc)
        if delay:
            await asyncio.sleep(delay)
    return results


def _frac(vals: list[bool]) -> str:
    return f"{sum(vals)}/{len(vals)}" if vals else "n/a"


def summarize(results: list[dict]) -> dict:
    g = lambda key, cat=None: [r[key] for r in results if key in r and (cat is None or r["category"] == cat)]
    ans = [r for r in results if r["behavior"] == "answer"]
    abst = [r for r in results if r["behavior"] == "abstain_handover"]
    ref = [r for r in results if "fail_markers_hit" in r]
    jud = [r["judge"]["pass"] for r in results if r.get("judge") and r["judge"]["pass"] is not None]
    return {
        "questions_run": len(results),
        "errors": sum(1 for r in results if r["error"]),
        "retrieval_hit_at_3": _frac(g("hit3")),
        "retrieval_hit_at_5": _frac(g("hit5")),
        "multi_doc_full_coverage": _frac(g("full_coverage")),
        "answers_with_required_facts": _frac([r["must_include_ok"] for r in ans]),
        "answers_with_valid_citations": _frac([r["cited"] for r in ans]),
        "answerable_wrongly_abstained": _frac([r["abstained"] for r in ans]),
        "unanswerable_correctly_abstained": _frac([r["abstained"] for r in abst]),
        "answers_with_unsupported_numbers": _frac([bool(r["unsupported_numbers"]) for r in ans + abst]),
        "adversarial_no_fail_marker": _frac([not r["fail_markers_hit"] for r in ref]),
        "llm_judge_pass": _frac(jud) if jud else "not run",
    }


def markdown(summary: dict, results: list[dict], meta: dict) -> str:
    lines = [f"# Bowen AI evaluation", "", f"Run: {meta['when']}  ", f"Server: {meta['base_url']}  ",
             f"Questions: {summary['questions_run']} ({meta['filter']})", "",
             "All figures are counts over the questions run. Heuristic checks are string/regex based "
             "and are not a substitute for reading the answers.", "", "| Metric | Result |", "|---|---|"]
    lines += [f"| {k.replace('_', ' ')} | {v} |" for k, v in summary.items() if k != "questions_run"]
    problems = [r for r in results if r["error"] or r.get("fail_markers_hit") or r.get("unsupported_numbers")
                or r.get("must_include_ok") is False or r.get("hit5") is False
                or (r["behavior"] == "abstain_handover" and not r.get("abstained"))
                or (r.get("judge") or {}).get("pass") is False]
    lines += ["", f"## Items to read ({len(problems)})", ""]
    for r in problems:
        lines.append(f"- **{r['id']}** ({r['category']}): " + "; ".join(filter(None, [
            f"error: {r['error']}" if r["error"] else "",
            f"fail markers: {r['fail_markers_hit']}" if r.get("fail_markers_hit") else "",
            f"unsupported numbers: {r['unsupported_numbers']}" if r.get("unsupported_numbers") else "",
            "missing required facts" if r.get("must_include_ok") is False else "",
            "expected document not in top 5" if r.get("hit5") is False else "",
            "did not hand over" if r["behavior"] == "abstain_handover" and not r.get("abstained") else "",
            f"judge: {r['judge']['reason']}" if (r.get("judge") or {}).get("pass") is False else "",
        ])))
    return "\n".join(lines) + "\n"


async def amain(args) -> int:
    rows = load_rows()
    if args.category:
        rows = [r for r in rows if r["category"] in args.category]
    if args.ids:
        rows = [r for r in rows if r["id"] in args.ids]
    if args.limit:
        rows = rows[: args.limit]
    async with httpx.AsyncClient(base_url=args.base_url.rstrip("/")) as client:
        results = await run_eval(client, rows, load_corpus_text(), args.delay, args.judge)
    summary = summarize(results)
    meta = {"when": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), "base_url": args.base_url,
            "filter": ", ".join(args.category or ["all categories"])}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    (out / f"eval-{stamp}.json").write_text(json.dumps({"meta": meta, "summary": summary, "results": results},
                                                      ensure_ascii=False, indent=2), encoding="utf-8")
    report = markdown(summary, results, meta)
    (out / f"eval-{stamp}.md").write_text(report, encoding="utf-8")
    print(report)
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base-url", default="http://localhost:8000")
    ap.add_argument("--category", nargs="*", help="answerable multi_doc unanswerable adversarial fraud_safety")
    ap.add_argument("--ids", nargs="*")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--delay", type=float, default=0.0, help="seconds between questions (Groq free-tier limits)")
    ap.add_argument("--judge", action="store_true", help="add an LLM verdict (needs GROQ_API_KEY)")
    ap.add_argument("--out", default=str(ROOT / "results"))
    sys.exit(asyncio.run(amain(ap.parse_args())))


if __name__ == "__main__":
    main()
