"""The agent loop: Claude plans, calls tools, observes results, and repeats.

    goal -> [Claude] -> tool_use -> [Toolbox] -> tool_result -> [Claude] -> ... -> finish

Production concerns handled here:
  * prompt caching   - the system prompt, tool schemas and earlier turns are cached
  * thinking blocks  - sent back unchanged, and dropped if the history before them is ever edited
  * context control  - old tool output and old test-file bodies are elided once the prompt gets large
  * hard limits      - max turns and a total token budget cap cost; API failures end the run cleanly
  * observability    - every thought, tool call and result goes to the tracer
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from .tools import TOOL_SCHEMAS, Toolbox
from .trace import Tracer

SYSTEM_PROMPT = """You are TestPilot, an autonomous senior QA engineer.

Mission: make the target code's test suite genuinely strong. That means (1) reach the coverage target,
(2) get a high mutation score, and (3) find real bugs. Coverage only says a line ran;
mutation score says the tests would notice if that line were wrong.

Workflow:
1. list_files, then read_file on the source. Treat docstrings, comments and module notes as the SPECIFICATION.
2. Write focused pytest tests (happy paths, edge cases, invalid input, boundaries) with write_test_file.
   Assert exact values computed from the spec (e.g. totals to the paisa), not vague checks like `> 0`.
3. run_tests. For EACH failure decide:
   a. My test is wrong (bad import, expectation that contradicts the spec) -> fix the test.
   b. The source violates its spec -> REAL BUG. Keep the test asserting the SPEC'D behaviour, decorate it with
      @pytest.mark.xfail(strict=True, reason="BUG-n: <short title>") and call report_bug with evidence.
   Never weaken an assertion to make a test pass. Never assert buggy behaviour as correct.
4. Use the uncovered line numbers from run_tests to target missing branches. Repeat 2-4 until the target.
5. With the suite green (0 failed, 0 errors; xfailed is fine), call run_mutation_tests. For each surviving
   mutant, add a test that would fail under that change. If a survivor is equivalent (cannot change behaviour,
   e.g. an unused default) or only "survives" because the code is already buggy there, skip it and say so.
   Re-run run_mutation_tests once to confirm the improvement.
6. Call finish with a short summary: coverage, mutation score, bugs, and any equivalent mutants you skipped.

Rules: import code under test by module name (the project root is on PYTHONPATH). Keep tests small and named
after the behaviour they check. Prefer one well-organised test file per source module, rewritten as it grows.
Be economical with turns: batch several tool calls in one turn when they don't depend on each other."""


@dataclass
class AgentConfig:
    model: str = "claude-sonnet-5-6"
    max_turns: int = 40
    max_tokens: int = 16000          # includes the model's thinking
    target_coverage: float = 90.0
    token_budget: int = 800_000      # hard stop on total tokens to cap cost
    keep_recent_turns: int = 6       # tool output older than this many turns gets elided
    elide_over_chars: int = 600
    compact_above_tokens: int = 100_000  # leave the history alone until a prompt is this large


@dataclass
class RunResult:
    finished: bool
    stop_reason: str
    summary: str
    turns: int
    tool_calls: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    elapsed_s: float
    bugs: list[dict[str, str]] = field(default_factory=list)
    coverage_history: list[float] = field(default_factory=list)
    mutation_history: list[float] = field(default_factory=list)
    error: str | None = None
    cost_usd: float | None = None    # set when the runner reports a cost itself


THINKING = {"thinking", "redacted_thinking"}


def _block_to_param(block: Any) -> dict[str, Any] | None:
    """Convert an SDK content block into the dict form we send back as history."""
    if block.type == "text":
        return {"type": "text", "text": block.text}
    if block.type == "tool_use":
        return {"type": "tool_use", "id": block.id, "name": block.name, "input": dict(block.input or {})}
    if block.type in THINKING:  # must go back exactly as received
        return block.model_dump() if hasattr(block, "model_dump") else dict(vars(block))
    return None


def drop_thinking(messages: list[dict[str, Any]]) -> None:
    """Thinking blocks are signed against the history before them, so they are invalid once it is edited."""
    for m in messages:
        if m["role"] == "assistant":
            m["content"] = ([b for b in m["content"] if b.get("type") not in THINKING]
                            or [{"type": "text", "text": "(no text)"}])  # the API rejects empty messages


def _with_cache_marker(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Copy of the history with a cache marker on the newest message, so each turn reuses the last one."""
    last = messages[-1]
    content = [{"type": "text", "text": last["content"]}] if isinstance(last["content"], str) else list(last["content"])
    content[-1] = {**content[-1], "cache_control": {"type": "ephemeral"}}
    return [*messages[:-1], {**last, "content": content}]


def _cached_request_parts() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """System prompt and tools never change during a run: mark them cacheable (prompt caching)."""
    system = [{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}]
    tools = [dict(t) for t in TOOL_SCHEMAS]
    tools[-1] = {**tools[-1], "cache_control": {"type": "ephemeral"}}
    return system, tools


_ELIDED = "\n[... older output elided to save context; re-run the tool if you need it again ...]"


def compact_history(messages: list[dict[str, Any]], keep_recent: int, limit: int) -> int:
    """Shrink stale tool results and old test-file bodies in place. Returns chars saved.

    Claude keeps its own reasoning about earlier results, so the raw output only needs to stay
    for the last few turns. Test files can always be read back from disk with read_file.
    """
    saved = 0
    turn_idx = [i for i, m in enumerate(messages) if m["role"] == "assistant"]
    cutoff = turn_idx[-keep_recent] if len(turn_idx) > keep_recent else 0
    for m in messages[1:cutoff]:
        if not isinstance(m["content"], list):
            continue
        for b in m["content"]:
            if b.get("type") == "tool_result" and isinstance(b.get("content"), str):
                c = b["content"]
                if len(c) > limit and not c.endswith(_ELIDED):
                    b["content"] = c[:limit] + _ELIDED
                    saved += len(c) - len(b["content"])
            elif b.get("type") == "tool_use" and b.get("name") == "write_test_file":
                body = b["input"].get("content", "")
                if len(body) > limit:
                    b["input"] = {"path": b["input"].get("path", ""),
                                  "content": f"<{body.count(chr(10)) + 1} lines elided; read_file to view>"}
                    saved += len(body)
    return saved


class TestPilotAgent:
    __test__ = False  # stop pytest from trying to collect this class

    def __init__(self, client: Any, toolbox: Toolbox, config: AgentConfig | None = None, tracer: Tracer | None = None):
        self.client = client
        self.tools = toolbox
        self.cfg = config or AgentConfig()
        self.tracer = tracer or Tracer(None)

    def run(self, task: str | None = None) -> RunResult:
        start = time.time()
        goal = task or (
            f"Target source: `{self.tools.source}` in the project. Coverage target: "
            f"{self.cfg.target_coverage:.0f}%. Then maximise mutation score and report any real bugs. Begin."
        )
        system, tools = _cached_request_parts()
        messages: list[dict[str, Any]] = [{"role": "user", "content": goal}]
        in_tok = out_tok = cache_r = cache_w = tool_calls = turns = 0
        stop_reason, error = "max_turns", None
        nudged = False
        prompt_tokens = 0  # size of the previous request

        for turns in range(1, self.cfg.max_turns + 1):
            saved = 0
            if prompt_tokens > self.cfg.compact_above_tokens:
                saved = compact_history(messages, self.cfg.keep_recent_turns, self.cfg.elide_over_chars)
            if saved:
                drop_thinking(messages)
                self.tracer.log("compact", turn=turns, chars_saved=saved)
            try:
                resp = self.client.messages.create(
                    model=self.cfg.model, max_tokens=self.cfg.max_tokens,
                    system=system, tools=tools, messages=_with_cache_marker(messages),
                )
            except Exception as e:  # SDK already retried transient errors (max_retries); give up cleanly
                stop_reason, error = "api_error", f"{type(e).__name__}: {e}"
                self.tracer.log("error", turn=turns, error=error)
                turns -= 1
                break

            u = resp.usage
            in_tok += u.input_tokens
            out_tok += u.output_tokens
            cache_r += getattr(u, "cache_read_input_tokens", 0) or 0
            cache_w += getattr(u, "cache_creation_input_tokens", 0) or 0

            prompt_tokens = (u.input_tokens + (getattr(u, "cache_read_input_tokens", 0) or 0)
                             + (getattr(u, "cache_creation_input_tokens", 0) or 0))

            messages.append({"role": "assistant",
                             "content": [p for p in (_block_to_param(b) for b in resp.content) if p]})
            for b in resp.content:
                if b.type == "text" and b.text.strip():
                    self.tracer.log("thought", turn=turns, text=b.text)

            tool_uses = [b for b in resp.content if b.type == "tool_use"]
            if not tool_uses:
                if resp.stop_reason == "max_tokens":
                    messages.append({"role": "user", "content": "Your reply was cut off. Continue, in smaller steps."})
                    continue
                if nudged:  # stopped twice without calling finish
                    stop_reason = "model_stopped"
                    break
                nudged = True
                messages.append({"role": "user", "content": "Continue working. Call `finish` when you are done."})
                continue

            results = []
            for tu in tool_uses:
                tool_calls += 1
                t0 = time.time()
                out = self.tools.dispatch(tu.name, tu.input)
                self.tracer.log("tool", turn=turns, name=tu.name, input=tu.input, is_error=out.is_error,
                                ms=int((time.time() - t0) * 1000), output=out.text[:2000])
                results.append({"type": "tool_result", "tool_use_id": tu.id, "content": out.text,
                                "is_error": out.is_error})
            messages.append({"role": "user", "content": results})

            if self.tools.finished:
                stop_reason = "finished"
                break
            if in_tok + out_tok + cache_r + cache_w > self.cfg.token_budget:
                stop_reason = "token_budget"
                break

        result = RunResult(
            finished=self.tools.finished, stop_reason=stop_reason, summary=self.tools.summary,
            turns=turns, tool_calls=tool_calls, input_tokens=in_tok, output_tokens=out_tok,
            cache_read_tokens=cache_r, cache_write_tokens=cache_w,
            elapsed_s=round(time.time() - start, 1), bugs=self.tools.bugs_as_dicts(),
            coverage_history=[s.coverage_percent for s in self.tools.coverage_history],
            mutation_history=[m.score for m in self.tools.mutation_history],
            error=error,
        )
        self.tracer.log("result", **result.__dict__)
        return result
