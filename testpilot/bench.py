"""Benchmark: how many planted bugs does an agent's test suite catch, and at what cost?

Each case has a correct module and a list of bugs. We plant every bug, let the agent write tests in a
folder that holds only the buggy module, then grade the tests by RUNNING them. No model judges the result:

    caught       a test passes on the correct code and fails on the code with that one bug
    wrong test   a test fails on the correct code, so it contradicts the spec
    false alarm  a bug report whose evidence test fails on, or does not exist for, the correct code

`clean` cases give the agent the correct module. Every bug it reports there is a false alarm.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import claude_code
from .agent import AgentConfig, RunResult, TestPilotAgent
from .report import estimate_cost
from .tools import Toolbox
from .trace import Tracer

ONE_SHOT_PROMPT = """Write a pytest suite for the module `{module}` below. Treat its docstrings as the specification:
every test must assert what the specification says, even if you think the code does something else.
Reply with one Python code block and nothing else. Import the module by name.

```python
{source}
```"""


@dataclass
class Case:
    name: str
    module: str
    source: str            # the correct code
    bugs: list[dict[str, str]]
    reference: str         # one test per bug, used only to prove the bugs are real

    def with_bugs(self, *ids: str) -> str:
        src = self.source
        for b in self.bugs:
            if b["id"] in ids:
                if src.count(b["find"]) != 1:
                    raise ValueError(f"{self.name}/{b['id']}: `find` must match exactly once")
                src = src.replace(b["find"], b["replace"])
        return src

    def buggy(self) -> str:
        return self.with_bugs(*(b["id"] for b in self.bugs))


@dataclass
class Score:
    case: str
    variant: str                 # "buggy" or "clean"
    mode: str
    bugs: int = 0
    caught: list[str] = field(default_factory=list)
    missed: list[str] = field(default_factory=list)
    tests: int = 0
    wrong_tests: int = 0
    reports: int = 0
    false_alarms: int = 0
    cost_usd: float = 0.0
    turns: int = 0
    seconds: float = 0.0
    outcome: str = ""


def load_cases(root: str | Path, only: list[str] | None = None) -> list[Case]:
    cases = []
    for d in sorted(p for p in Path(root).iterdir() if (p / "bugs.json").exists()):
        if only and d.name not in only:
            continue
        meta = json.loads((d / "bugs.json").read_text(encoding="utf-8"))
        cases.append(Case(d.name, meta["module"], (d / meta["module"]).read_text(encoding="utf-8"),
                          meta["bugs"], (d / "reference_tests.py").read_text(encoding="utf-8")))
    if not cases:
        raise FileNotFoundError(f"no benchmark cases in {root}")
    return cases


def run_suite(module: str, source: str, tests: dict[str, str], timeout_s: int = 60) -> dict[str, bool]:
    """Run test files against one version of the module. Returns {file::test: passed}.

    --runxfail makes xfail markers count for nothing, so a test that documents a bug simply fails.
    """
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / module).write_text(source, encoding="utf-8")
        for name, body in tests.items():
            (work / name).write_text(body, encoding="utf-8")
        env = {**os.environ, "PYTHONPATH": str(work), "PYTHONDONTWRITEBYTECODE": "1"}
        env.pop("ANTHROPIC_API_KEY", None)  # model-written tests never see the key
        xml = work / "result.xml"
        cmd = [sys.executable, "-m", "pytest", *tests, "-q", "--runxfail", "-p", "no:cacheprovider",
               "-o", "addopts=", f"--junitxml={xml}"]
        try:
            subprocess.run(cmd, cwd=work, env=env, capture_output=True, text=True, timeout=timeout_s)
        except subprocess.TimeoutExpired:
            return {}
        if not xml.exists():
            return {}
        out: dict[str, bool] = {}
        for t in ET.parse(xml).getroot().iter("testcase"):
            if t.find("skipped") is not None:
                continue
            parts = (t.get("classname") or "").split(".")
            key = "::".join([f"{parts[0]}.py", *parts[1:], t.get("name") or ""])
            out[key] = t.find("failure") is None and t.find("error") is None
        return out


def _evidence_test(ref: str) -> str:
    """'tests_generated/test_x.py::TestA::test_b[1]' -> 'test_b'"""
    return ref.split("::")[-1].split("[")[0].strip()


def grade(case: Case, tests: dict[str, str], reports: list[dict[str, str]], variant: str, mode: str) -> Score:
    score = Score(case.name, variant, mode, reports=len(reports))
    on_clean = run_suite(case.module, case.source, tests) if tests else {}
    good = {t for t, passed in on_clean.items() if passed}
    score.tests, score.wrong_tests = len(on_clean), len(on_clean) - len(good)

    if variant == "clean":
        score.false_alarms = len(reports)
        return score

    good_names = {_evidence_test(t) for t in good}
    score.false_alarms = sum(_evidence_test(r["evidence_test"]) not in good_names for r in reports)
    score.bugs = len(case.bugs)
    for b in case.bugs:
        result = run_suite(case.module, case.with_bugs(b["id"]), tests) if good else {}
        # a hung or crashed run returns {}, which is not proof of anything, so it counts as missed
        caught = any(not result.get(t, True) for t in good)
        (score.caught if caught else score.missed).append(b["id"])
    return score


def validate(case: Case) -> list[str]:
    """Check the case itself: each reference test passes on correct code and fails on its own bug only."""
    problems = []
    ref = {"test_reference.py": case.reference}
    clean = run_suite(case.module, case.source, ref)
    if not clean or not all(clean.values()):
        problems.append(f"{case.name}: reference tests must pass on the correct code")
    for b in case.bugs:
        failed = {t.split("::")[-1] for t, ok in run_suite(case.module, case.with_bugs(b["id"]), ref).items() if not ok}
        if failed != {f"test_{b['id']}"}:
            problems.append(f"{case.name}/{b['id']}: expected only test_{b['id']} to fail, got {sorted(failed)}")
    try:
        compile(case.buggy(), case.module, "exec")
    except (ValueError, SyntaxError) as e:
        problems.append(f"{case.name}: {e}")
    return problems


def _code_block(text: str) -> str:
    if "```" not in text:
        return text
    body = text.split("```", 2)[1]
    return body.split("\n", 1)[1] if "\n" in body else body


def run_one_shot(client: Any, case: Case, source: str, cfg: AgentConfig) -> tuple[dict[str, str], RunResult]:
    """Baseline: the same model, one prompt, no tools and no feedback."""
    prompt = ONE_SHOT_PROMPT.format(module=case.module, source=source)
    if client is None:  # Claude Code
        with tempfile.TemporaryDirectory() as empty:
            out = claude_code.ask(prompt, "You write Python tests.", cfg.model, empty)
        r = claude_code.to_result(out, {"finished": not out.get("is_error")}, (out.get("duration_ms") or 0) / 1000)
        return ({} if r.error else {"test_oneshot.py": _code_block(out.get("result") or "")}), r
    resp = client.messages.create(model=cfg.model, max_tokens=cfg.max_tokens,
                                  messages=[{"role": "user", "content": prompt}])
    u = resp.usage
    text = "".join(b.text for b in resp.content if b.type == "text")
    r = RunResult(True, "finished", "", 1, 0, u.input_tokens, u.output_tokens, 0, 0, 0.0)
    return {"test_oneshot.py": _code_block(text)}, r


def run_case(client: Any, case: Case, variant: str, mode: str, cfg: AgentConfig,
             prices: tuple[float, float], out: Path) -> Score:
    source = case.buggy() if variant == "buggy" else case.source
    keep = out / f"{case.name}-{variant}-{mode}"
    shutil.rmtree(keep, ignore_errors=True)
    keep.mkdir(parents=True)
    if mode == "oneshot":
        tests, result = run_one_shot(client, case, source, cfg)
    else:
        with tempfile.TemporaryDirectory() as tmp:  # holds only the module: no answer key in reach
            (Path(tmp) / case.module).write_text(source, encoding="utf-8")
            if client is None:
                result = claude_code.run_agent(tmp, case.module, cfg, keep / "state.json")
            else:
                box = Toolbox(tmp, source=case.module)
                result = TestPilotAgent(client, box, cfg, Tracer(keep / "trace.jsonl")).run()
            tests = {p.name: p.read_text(encoding="utf-8") for p in sorted((Path(tmp) / "tests_generated").glob("test_*.py"))}
    for name, body in tests.items():
        (keep / name).write_text(body, encoding="utf-8")
    if result.error:  # nothing to grade; the caller stops here
        print(f"error: {result.error}", file=sys.stderr)
        return Score(case.name, variant, mode, outcome="api_error")
    score = grade(case, tests, result.bugs, variant, mode)
    score.cost_usd = round(estimate_cost(result, *prices), 4)
    score.turns, score.seconds, score.outcome = result.turns, result.elapsed_s, result.stop_reason
    return score


def render(scores: list[Score], model: str) -> str:
    lines = ["# TestPilot benchmark", "", f"Model: `{model}`. One run per row, so expect some variation between runs.", "",
             "| Mode | Bugs caught | Wrong tests | False alarms | Est. cost | Avg cost per run |", "|---|---|---|---|---|---|"]
    for mode in dict.fromkeys(s.mode for s in scores):
        rows = [s for s in scores if s.mode == mode]
        bugs, caught = sum(s.bugs for s in rows), sum(len(s.caught) for s in rows)
        tests, wrong = sum(s.tests for s in rows), sum(s.wrong_tests for s in rows)
        cost = sum(s.cost_usd for s in rows)
        alarms = "n/a" if mode == "oneshot" else f"{sum(s.false_alarms for s in rows)} of {sum(s.reports for s in rows)} reports"
        rate = f"{caught}/{bugs} ({100 * caught / bugs:.0f}%)" if bugs else "n/a"
        lines.append(f"| {mode} | {rate} | {wrong}/{tests} | {alarms} | ${cost:.2f} | ${cost / len(rows):.3f} |")
    lines += ["", "| Case | Code | Mode | Caught | Missed | Wrong tests | False alarms | Cost | Outcome |",
              "|---|---|---|---|---|---|---|---|---|"]
    for s in scores:
        lines.append(f"| {s.case} | {s.variant} | {s.mode} | {len(s.caught)}/{s.bugs} | {', '.join(s.missed) or '-'} "
                     f"| {s.wrong_tests}/{s.tests} | {s.false_alarms} | ${s.cost_usd:.3f} | {s.outcome} |")
    return "\n".join(lines) + "\n"


def run_benchmark(client: Any, cases: list[Case], modes: list[str], cfg: AgentConfig, out: str | Path,
                  prices: tuple[float, float], clean: bool = True, max_cost: float = 10.0,
                  resume: bool = False) -> list[Score]:
    """Run everything, saving after each case. Stops before starting a run once `max_cost` is reached.

    `client=None` runs through Claude Code. `resume` keeps the finished rows in `out` and does the rest."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    scores: list[Score] = []
    saved = out / "scores.json"
    if resume and saved.exists():
        old = json.loads(saved.read_text(encoding="utf-8"))
        if old["model"] != cfg.model:
            raise ValueError(f"{saved} was made with {old['model']}; use the same --model or another --out")
        scores = [Score(**row) for row in old["scores"]]
    done = {(s.mode, s.case, s.variant) for s in scores}
    for mode in modes:
        for case in cases:
            for variant in ["buggy", "clean"] if clean else ["buggy"]:
                if (mode, case.name, variant) in done:
                    continue
                if sum(s.cost_usd for s in scores) >= max_cost:
                    print(f"stopping: reached the ${max_cost:.2f} cost limit", file=sys.stderr)
                    return scores
                s = run_case(client, case, variant, mode, cfg, prices, out)
                if s.outcome == "api_error":  # not a result, so it is not saved
                    print("stopping early; run again with --resume to continue from here", file=sys.stderr)
                    return scores
                scores.append(s)
                print(f"{mode:8} {case.name:14} {variant:6} caught {len(s.caught)}/{s.bugs}  "
                      f"wrong tests {s.wrong_tests}/{s.tests}  ${s.cost_usd:.3f}  {s.outcome}", file=sys.stderr)
                saved.write_text(json.dumps({"model": cfg.model, "scores": [asdict(x) for x in scores]}, indent=2),
                                 encoding="utf-8")
                (out / "RESULTS.md").write_text(render(scores, cfg.model), encoding="utf-8")
    return scores
