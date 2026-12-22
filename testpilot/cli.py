"""Command line entry point.

    testpilot run   examples/shopping_cart --source cart.py --target 90      # autonomous agent (needs API key)
    testpilot audit examples/shopping_cart --tests-dir tests_baseline       # grade an existing suite (no API key)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .agent import AgentConfig, TestPilotAgent
from .report import DEFAULT_PRICE_IN, DEFAULT_PRICE_OUT, estimate_cost, render_markdown
from .tools import Toolbox
from .trace import Tracer


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("project", help="path to the project root")
    p.add_argument("--source", default=".", help="file or package to test, relative to project root")
    p.add_argument("--max-mutants", type=int, default=60, help="cap on mutants per mutation run")


def cmd_run(args: argparse.Namespace) -> int:
    if not os.getenv("ANTHROPIC_API_KEY"):
        print("error: set ANTHROPIC_API_KEY (see .env.example)", file=sys.stderr)
        return 2
    import anthropic  # imported late so `audit` and --help work without the SDK configured

    toolbox = Toolbox(args.project, source=args.source, tests_dir=args.tests_dir, max_mutants=args.max_mutants)
    cfg = AgentConfig(model=args.model, max_turns=args.max_turns,
                      target_coverage=args.target, token_budget=args.token_budget)
    client = anthropic.Anthropic(max_retries=5)  # exponential backoff on 429/5xx/overloaded
    agent = TestPilotAgent(client, toolbox, cfg, Tracer(args.trace, echo=not args.quiet))

    print(f"TestPilot -> {args.project} (source={args.source}, target={args.target:.0f}%, model={args.model})",
          file=sys.stderr)
    r = agent.run()
    Path(args.out).write_text(render_markdown(r, args.source, args.model, args.price_in, args.price_out),
                              encoding="utf-8")
    print(json.dumps({
        "outcome": r.stop_reason,
        "coverage": r.coverage_history[-1] if r.coverage_history else None,
        "mutation_score": r.mutation_history[-1] if r.mutation_history else None,
        "bugs": [f"{b['id']}: {b['title']}" for b in r.bugs],
        "turns": r.turns,
        "est_cost_usd": round(estimate_cost(r, args.price_in, args.price_out), 4),
        "report": args.out,
        "tests": str(toolbox.tests_dir),
    }, indent=2))
    return 0 if r.finished else 1


def cmd_audit(args: argparse.Namespace) -> int:
    """Grade an existing test suite: coverage AND mutation score. No LLM involved."""
    tb = Toolbox(args.project, source=args.source, tests_dir=args.tests_dir, max_mutants=args.max_mutants)
    cov = tb.run_tests()
    snap = tb.coverage_history[-1]
    print(f"tests:    {snap.passed} passed, {snap.failed} failed, {snap.errors} errors, {snap.xfailed} xfailed")
    print(f"coverage: {snap.coverage_percent:.1f}% (line + branch)")
    if snap.failed or snap.errors:
        print("\nsuite is red; fix it before mutation testing:\n" + cov.text.split("--- pytest output ---")[-1])
        return 1
    print("mutating source and re-running the suite per mutant...", file=sys.stderr)
    out = tb.run_mutation_tests()
    print(out.text)
    if out.is_error:
        return 1
    score = tb.mutation_history[-1].score
    if args.fail_under is not None and score < args.fail_under:
        print(f"\nFAIL: mutation score {score:.1f}% < required {args.fail_under:.1f}%")
        return 1
    return 0


def cmd_bench(args: argparse.Namespace) -> int:
    """Measure bugs caught, wrong tests, false alarms and cost on cases with known bugs."""
    from . import bench

    cases = bench.load_cases(args.cases, args.only)
    if args.validate:
        problems = [p for c in cases for p in bench.validate(c)]
        print("\n".join(problems) or f"ok: {len(cases)} cases, {sum(len(c.bugs) for c in cases)} bugs, all detectable")
        return 1 if problems else 0
    if args.claude_code:
        client = None
    elif os.getenv("ANTHROPIC_API_KEY"):
        import anthropic
        client = anthropic.Anthropic(max_retries=5)
    else:
        print("error: set ANTHROPIC_API_KEY, or use --claude-code to run on your Claude plan", file=sys.stderr)
        return 2

    modes = ["agent", "oneshot"] if args.mode == "both" else [args.mode]
    cfg = AgentConfig(model=args.model, max_turns=args.max_turns, token_budget=args.token_budget)
    scores = bench.run_benchmark(client, cases, modes, cfg, args.out,
                                 (args.price_in, args.price_out), clean=not args.skip_clean, max_cost=args.max_cost, resume=args.resume)
    print(bench.render(scores, args.model))
    expected = len(cases) * len(modes) * (1 if args.skip_clean else 2)
    if len(scores) < expected:
        print(f"incomplete: {len(scores)} of {expected} runs done", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="testpilot",
                                 description="Autonomous Claude agent that writes strong tests and finds real bugs.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="let the agent write tests for a project (needs ANTHROPIC_API_KEY)")
    _common(run)
    run.add_argument("--tests-dir", default="tests_generated")
    run.add_argument("--target", type=float, default=90.0, help="coverage target in percent")
    run.add_argument("--model", default=os.getenv("TESTPILOT_MODEL", "claude-sonnet-5-6"))
    run.add_argument("--max-turns", type=int, default=40)
    run.add_argument("--token-budget", type=int, default=800_000)
    run.add_argument("--out", default="testpilot_report.md", help="markdown report path")
    run.add_argument("--trace", default="testpilot_trace.jsonl", help="JSONL trace path")
    run.add_argument("--price-in", type=float, default=DEFAULT_PRICE_IN, help="USD per 1M input tokens")
    run.add_argument("--price-out", type=float, default=DEFAULT_PRICE_OUT, help="USD per 1M output tokens")
    run.add_argument("--quiet", action="store_true")
    run.set_defaults(func=cmd_run)

    audit = sub.add_parser("audit", help="grade an existing test suite: coverage + mutation score (no API key)")
    _common(audit)
    audit.add_argument("--tests-dir", default="tests", help="directory holding the suite to grade")
    audit.add_argument("--fail-under", type=float, default=None, help="exit 1 if mutation score is below this")
    audit.set_defaults(func=cmd_audit)

    bn = sub.add_parser("bench", help="score the agent on code with known bugs (needs ANTHROPIC_API_KEY)")
    bn.add_argument("--cases", default="benchmarks/cases")
    bn.add_argument("--only", nargs="*", help="run only these cases")
    bn.add_argument("--validate", action="store_true", help="only check that every planted bug is detectable (no API key)")
    bn.add_argument("--claude-code", action="store_true", help="run through `claude -p` on your Claude plan, no API key")
    bn.add_argument("--resume", action="store_true", help="keep finished runs in --out and do the rest")
    bn.add_argument("--mode", choices=["agent", "oneshot", "both"], default="both")
    bn.add_argument("--skip-clean", action="store_true", help="skip the runs on correct code")
    bn.add_argument("--max-cost", type=float, default=10.0, help="start no new run after this many USD (estimated)")
    bn.add_argument("--model", default=os.getenv("TESTPILOT_MODEL", "claude-sonnet-5-6"))
    bn.add_argument("--max-turns", type=int, default=25)
    bn.add_argument("--token-budget", type=int, default=800_000)
    bn.add_argument("--out", default="benchmarks/results")
    bn.add_argument("--price-in", type=float, default=DEFAULT_PRICE_IN, help="USD per 1M input tokens")
    bn.add_argument("--price-out", type=float, default=DEFAULT_PRICE_OUT, help="USD per 1M output tokens")
    bn.set_defaults(func=cmd_bench)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
