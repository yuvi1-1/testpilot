"""Tests the agent loop end to end with a scripted fake Claude client (no API key, no network).

The fake model plays back a realistic session: explore -> read -> write tests -> run -> report bug ->
mutation test -> finish. Everything else (sandbox, real pytest subprocess, coverage parsing, mutation engine,
history bookkeeping, context compaction) is the real code.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from testpilot import AgentConfig, TestPilotAgent, Toolbox
from testpilot.agent import compact_history
from testpilot.report import render_markdown
from testpilot.trace import Tracer

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "shopping_cart"

TEST_SRC = '''
import pytest
from cart import Cart

def test_add_and_subtotal():
    c = Cart(); c.add("a", 100, 2)
    assert c.subtotal() == 200

@pytest.mark.xfail(strict=True, reason="BUG-1: re-adding a SKU overwrites quantity")
def test_readd_increases_qty():
    c = Cart(); c.add("a", 100, 2); c.add("a", 100, 3)
    assert c.items["a"].qty == 5
'''


def text(t): return NS(type="text", text=t)
def tool(i, name, **inp): return NS(type="tool_use", id=f"tu_{i}", name=name, input=inp)
def resp(*blocks, stop="tool_use", cache_read=0):
    return NS(content=list(blocks), stop_reason=stop,
              usage=NS(input_tokens=1000, output_tokens=200, cache_read_input_tokens=cache_read,
                       cache_creation_input_tokens=0))


class FakeClient:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []
        self.messages = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture
def project(tmp_path):
    dst = tmp_path / "proj"
    shutil.copytree(EXAMPLE, dst, ignore=shutil.ignore_patterns("tests_generated", "__pycache__"))
    return dst


def test_full_session(project, tmp_path):
    client = FakeClient([
        resp(text("Exploring the project."), tool(1, "list_files")),
        resp(tool(2, "read_file", path="cart.py")),
        resp(tool(3, "write_test_file", path="test_cart.py", content=TEST_SRC)),
        resp(tool(4, "run_tests"), cache_read=900),
        resp(tool(5, "report_bug", file="cart.py", function="Cart.add", title="re-adding overwrites qty",
                  expected="qty 5", actual="qty 3", evidence_test="test_cart.py::test_readd_increases_qty",
                  severity="high"),
             tool(6, "run_mutation_tests")),                       # two tool calls in one turn
        resp(tool(7, "finish", summary="1 bug found")),
    ])
    tb = Toolbox(project, source="cart.py")
    trace = tmp_path / "trace.jsonl"
    result = TestPilotAgent(client, tb, AgentConfig(max_turns=10), Tracer(trace)).run()

    assert result.finished and result.stop_reason == "finished"
    assert result.turns == 6 and result.tool_calls == 7
    assert len(result.bugs) == 1 and result.bugs[0]["id"] == "BUG-1"
    assert len(result.coverage_history) == 1 and result.coverage_history[0] > 0
    assert len(result.mutation_history) == 1 and 0 < result.mutation_history[0] < 100
    snap = tb.coverage_history[0]
    assert snap.passed == 1 and snap.xfailed == 1 and snap.failed == 0
    assert (project / "tests_generated" / "test_cart.py").exists()
    assert result.input_tokens == 6000 and result.cache_read_tokens == 900

    # prompt caching is requested on the static parts of every call
    first = client.calls[0]
    assert first["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert first["tools"][-1]["cache_control"] == {"type": "ephemeral"}

    # every tool_use is answered, in order, by tool_results with matching ids
    msgs = client.calls[-1]["messages"]
    for prev, nxt in zip(msgs, msgs[1:]):
        if prev["role"] == "assistant":
            ids = [b["id"] for b in prev["content"] if b["type"] == "tool_use"]
            if ids:
                assert [r["tool_use_id"] for r in nxt["content"]] == ids

    events = [json.loads(line)["event"] for line in trace.read_text().splitlines()]
    assert events.count("tool") == 7 and events[-1] == "result"

    md = render_markdown(result, "cart.py", "fake-model")
    assert "BUG-1" in md and "Mutation score" in md and "Est. cost" in md


def test_nudges_once_then_stops(project):
    client = FakeClient([resp(text("done?"), stop="end_turn"), resp(text("really done"), stop="end_turn")])
    result = TestPilotAgent(client, Toolbox(project), AgentConfig(max_turns=5)).run()
    assert not result.finished and result.stop_reason == "model_stopped" and result.turns == 2


def test_token_budget_stops_run(project):
    client = FakeClient([resp(tool(i, "list_files")) for i in range(10)])
    result = TestPilotAgent(client, Toolbox(project), AgentConfig(max_turns=10, token_budget=2500)).run()
    assert result.stop_reason == "token_budget" and result.turns == 3


def test_api_error_ends_run_cleanly_and_keeps_progress(project):
    client = FakeClient([resp(tool(1, "list_files")), RuntimeError("overloaded")])
    result = TestPilotAgent(client, Toolbox(project), AgentConfig()).run()
    assert result.stop_reason == "api_error" and "overloaded" in result.error
    assert result.turns == 1 and result.tool_calls == 1


def test_tool_errors_are_returned_not_raised(project):
    client = FakeClient([
        resp(tool(1, "read_file", path="../../etc/passwd")),
        resp(tool(2, "finish", summary="x")),
    ])
    TestPilotAgent(client, Toolbox(project), AgentConfig()).run()
    tool_result = client.calls[-1]["messages"][2]["content"][0]  # [goal, assistant, tool_result, ...]
    assert tool_result["is_error"] and "escapes sandbox" in tool_result["content"]


def test_compaction_elides_only_old_output():
    big = "x" * 5000
    msgs = [{"role": "user", "content": "goal"}]
    for i in range(10):
        msgs.append({"role": "assistant", "content": [
            {"type": "tool_use", "id": f"t{i}", "name": "write_test_file",
             "input": {"path": "test_a.py", "content": big}}]})
        msgs.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"t{i}", "content": big}]})
    saved = compact_history(msgs, keep_recent=3, limit=500)
    assert saved > 0
    assert len(msgs[2]["content"][0]["content"]) < 700                     # old result elided
    assert "elided" in msgs[1]["content"][0]["input"]["content"]          # old test body elided
    assert msgs[-1]["content"][0]["content"] == big                       # recent results intact
    assert msgs[-2]["content"][0]["input"]["content"] == big
    assert compact_history(msgs, keep_recent=3, limit=500) == 0           # idempotent
