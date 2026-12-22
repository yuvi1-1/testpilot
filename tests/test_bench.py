"""Benchmark tests. The grader runs real pytest; only the Claude client is scripted."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from testpilot.agent import AgentConfig
from testpilot.bench import Case, grade, load_cases, render, run_benchmark, validate
from testpilot.cli import main

CASES = Path(__file__).resolve().parents[1] / "benchmarks" / "cases"

CASE = Case(
    name="mini", module="mini.py",
    source="def is_adult(age):\n    return age >= 18\n\ndef double(x):\n    return x * 2\n",
    bugs=[{"id": "adult", "find": ">= 18", "replace": "> 18", "description": ""},
          {"id": "double", "find": "x * 2", "replace": "x + 2", "description": ""}],
    reference="from mini import *\ndef test_adult():\n    assert is_adult(18)\ndef test_double():\n    assert double(5) == 10\n",
)
GOOD = """import pytest
from mini import is_adult, double

@pytest.mark.xfail(strict=True, reason="BUG-1")
def test_boundary():
    assert is_adult(18)

def test_wrong_idea():
    assert double(5) == 7
"""
REPORT = {"evidence_test": "tests_generated/test_mini.py::test_boundary"}


def test_grade_separates_caught_missed_and_wrong_tests():
    s = grade(CASE, {"test_mini.py": GOOD}, [REPORT, {"evidence_test": "test_mini.py::test_wrong_idea"}], "buggy", "agent")
    assert s.caught == ["adult"] and s.missed == ["double"]
    assert (s.tests, s.wrong_tests) == (2, 1)
    assert (s.reports, s.false_alarms) == (2, 1)


def test_every_report_on_correct_code_is_a_false_alarm():
    s = grade(CASE, {"test_mini.py": GOOD}, [REPORT], "clean", "agent")
    assert s.false_alarms == 1 and s.bugs == 0


def test_no_tests_or_broken_tests_catch_nothing():
    assert grade(CASE, {}, [], "buggy", "agent").missed == ["adult", "double"]
    assert grade(CASE, {"test_x.py": "import nope\n"}, [], "buggy", "agent").caught == []


def test_validate_flags_an_undetectable_bug():
    bad = Case(CASE.name, CASE.module, CASE.source,
               [{"id": "noop", "find": "x * 2", "replace": "2 * x", "description": ""}], CASE.reference)
    assert validate(CASE) == []
    assert "noop" in validate(bad)[0]


def test_shipped_cases_load_and_hide_the_answers():
    cases = load_cases(CASES)
    assert len(cases) == 6 and sum(len(c.bugs) for c in cases) == 20
    for c in cases:
        assert "bug" not in c.buggy().lower()


class FakeClient:
    """Plays one scripted reply per call; repeats the last one."""
    def __init__(self, *replies):
        self.replies, self.calls, self.messages = list(replies), [], self

    def create(self, **kw):
        self.calls.append(kw)
        content = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        return NS(content=content, stop_reason="tool_use", usage=NS(input_tokens=100_000, output_tokens=0))


def test_agent_run_end_to_end_saves_results(tmp_path):
    use = lambda i, name, **inp: NS(type="tool_use", id=str(i), name=name, input=inp)
    client = FakeClient([use(1, "list_files"), use(2, "write_test_file", path="test_mini.py", content=GOOD)],
                        [use(3, "report_bug", file="mini.py", function="is_adult", title="t", expected="e", actual="a",
                             evidence_test="test_mini.py::test_boundary", severity="high")],
                        [use(4, "finish", summary="done")])
    scores = run_benchmark(client, [CASE], ["agent"], AgentConfig(), tmp_path, (3.0, 15.0), clean=False)
    assert scores[0].caught == ["adult"] and scores[0].false_alarms == 0 and scores[0].cost_usd == pytest.approx(0.9)
    listing = client.calls[1]["messages"][2]["content"][0]["content"]
    assert "mini.py" in listing and "bugs.json" not in listing and "reference" not in listing
    assert json.loads((tmp_path / "scores.json").read_text())[0]["case"] == "mini"
    assert "1/2 (50%)" in (tmp_path / "RESULTS.md").read_text()


def test_one_shot_baseline_and_cost_limit(tmp_path):
    client = FakeClient([NS(type="text", text=f"```python\n{GOOD}```")])
    scores = run_benchmark(client, [CASE, CASE], ["oneshot"], AgentConfig(), tmp_path, (3.0, 15.0), max_cost=0.5)
    assert len(scores) == 2 == len(client.calls)  # third run never starts
    assert scores[0].caught == ["adult"] and "tools" not in client.calls[0]
    assert "oneshot" in render(scores, "m")


def test_cli_needs_a_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert main(["bench", "--cases", str(CASES)]) == 2


def test_thinking_blocks_go_back_unchanged_until_history_is_edited():
    from testpilot.agent import _block_to_param, _with_cache_marker, drop_thinking
    block = NS(type="thinking", thinking="", signature="abc")
    assert _block_to_param(block) == {"type": "thinking", "thinking": "", "signature": "abc"}
    history = [{"role": "user", "content": "go"}, {"role": "assistant", "content": [_block_to_param(block)]},
               {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "1", "content": "x"}]}]
    marked = _with_cache_marker(history)
    assert "cache_control" in marked[-1]["content"][-1] and "cache_control" not in history[-1]["content"][-1]
    assert marked[:-1] == history[:-1]
    drop_thinking(history)
    assert [b["type"] for b in history[1]["content"]] == ["text"]
