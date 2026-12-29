#!/usr/bin/env python3
"""Deduplicate mutation records (keeping the latest run per id), rebuild the
summary JSON and render docs/mutation-report.md."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from run_mutations import MUTANTS  # noqa: E402


def main() -> int:
    jsonl = ROOT / "docs" / "ac3-mutation.jsonl"
    records = {}
    for line in jsonl.read_text(encoding="utf-8").splitlines():
        if line.strip():
            item = json.loads(line)
            records[item["id"]] = item
    order = [m["id"] for m in MUTANTS]
    ordered = [records[mid] for mid in order if mid in records]
    missing = [mid for mid in order if mid not in records]
    jsonl.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in ordered) + "\n", encoding="utf-8")
    summary = {
        "total": len(ordered),
        "killed": sum(1 for r in ordered if r.get("killed")),
        "killed_by_judge": sum(1 for r in ordered if r.get("killed_by") == "judge"),
        "killed_by_reference": sum(1 for r in ordered if r.get("killed_by") == "reference"),
        "survived": [r["id"] for r in ordered if r.get("killed") is False],
        "build_errors": [r["id"] for r in ordered if r.get("killed") is None],
        "missing": missing,
    }
    (ROOT / "docs" / "ac3-mutation-summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "# AC3 — Mutation testing report",
        "",
        "Judge suite: `tests/` (12 tests, gate = reward 1 only if all pass). Mutation target:",
        "`solution/finmid_recover.py` (the oracle reference implementation). Each mutant is a",
        "semantic change (no formatting-only edits). For every mutant the synthetic database is",
        "reset and reseeded, the mutated recovery script is executed, then the judge suite is run.",
        "If the judge survives, the reference-behaviour suite (`tests_reference/test_reference_behaviour.py`:",
        "second-run no-op, two concurrent runs, active-lock refusal, lease/event, approver gate)",
        "is executed to check operational guarantees outside the judge gate.",
        "",
        f"- total non-equivalent mutants: **{summary['total']}**",
        f"- killed: **{summary['killed']}** (judge: {summary['killed_by_judge']}, reference-behaviour: {summary['killed_by_reference']})",
        f"- survived: {summary['survived'] or 'none'}",
        f"- build errors: {summary['build_errors'] or 'none'}; missing: {summary['missing'] or 'none'}",
        "",
        "## Equivalence analysis",
        "",
        "A mutant is non-equivalent when some observable end state or operational behaviour differs",
        "from the oracle under the fixture data or the concurrent/rerun scenarios. The table lists",
        "the intended difference and the killing test(s). During preparation one candidate mutation",
        "(`GREATEST(last_value + 1, ...)` in the sequence repair) turned out to be equivalent on this",
        "dataset because `GREATEST` still returned the existing maximum; it was replaced by a real",
        "off-by-one (`max + 1` stored as the sequence), which the contiguous-numbering test kills.",
        "",
        "| ID | Category | Mutation | Observable difference | Killing tests | Killed by |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    judge = (ROOT / "tests" / "test_recovery.py").read_text(encoding="utf-8")
    for r in ordered:
        tests = ", ".join(f"`{t.split('::')[-1]}`" for t in r.get("judge_failed_tests", [])) or "-"
        if r.get("killed_by") == "reference" or r.get("ref_failed_tests"):
            ref = ", ".join(f"`{t.split('::')[-1]}`" for t in r.get("ref_failed_tests", [])) or "-"
            tests = (tests if tests != "-" else "") + " | ref: " + ref
        lines.append(
            f"| {r['id']} | {r['category']} | {r['name']} | {r['hypothesis']} | {tests} | {r.get('killed_by')} |"
        )
    lines += [
        "",
        "## Notes",
        "",
        "- Killed by *judge* means the 12-test judge suite failed (pytest exit 1) on the mutant end state.",
        "  Killed by *reference* means the judge suite passed but an operational guarantee test failed",
        "  (a reference-behaviour test).",
        "- Two mutants crash the recovery script during the transaction (M10 duplicate numbering,",
        "  M07 NOT NULL violation) — the judge still fails, which is a kill; `recover_exit=1` is recorded.",
        "- M09 leaves the ledger parseable but without reversal journal lines; pytest exits 1 on the",
        "  judge suite (assertion/collection failure), recorded as killed by the judge with no PASSED",
        "  summary line.",
        "- Raw per-mutant records (exit codes, failed test ids, recover tails, timestamps):",
        "  `docs/ac3-mutation.jsonl`. Summary: `docs/ac3-mutation-summary.json`.",
        "",
        "## Reproduce",
        "",
        "```bash",
        "# provide FINMID_PG_DSN, FINMID_REDIS_URL, FINMID_PG_ADMIN_DSN for a disposable seeded environment",
        "python tools/run_mutations.py                 # all 24 mutants, fresh seed each",
        "python tools/run_mutations.py --ids M01,M12   # a subset",
        "python tools/finalize_mutations.py            # dedupe + rebuild this report",
        "```",
        "",
    ]
    (ROOT / "docs" / "mutation-report.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["total"] == len(order) and summary["killed"] == summary["total"] else 1


if __name__ == "__main__":
    sys.exit(main())
