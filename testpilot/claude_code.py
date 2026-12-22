"""Run the agent through Claude Code (`claude -p`) with your Claude plan, instead of the API with a key.

Claude Code runs the model loop. This module hands it the same system prompt and the same sandboxed Toolbox as the
API agent, through a small MCP server, and switches off every built-in tool (no shell, no file access of its own).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from .agent import SYSTEM_PROMPT, AgentConfig, RunResult
from .tools import TOOL_SCHEMAS, Toolbox, ToolOutput

SERVER = "testpilot"


def serve(schemas: list[dict[str, Any]], call: Callable[[str, dict], tuple[str, bool]],
          stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
    """Minimal MCP server over stdio: one JSON message per line."""
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    for line in stdin:
        if not line.strip():
            continue
        msg = json.loads(line)
        if "id" not in msg or "method" not in msg:
            continue  # notifications need no answer
        method, params = msg["method"], msg.get("params") or {}
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": msg["id"]}
        if method == "initialize":
            reply["result"] = {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                               "capabilities": {"tools": {}}, "serverInfo": {"name": SERVER, "version": "1.0"}}
        elif method == "ping":
            reply["result"] = {}
        elif method == "tools/list":
            reply["result"] = {"tools": [{"name": t["name"], "description": t["description"],
                                          "inputSchema": t["input_schema"]} for t in schemas]}
        elif method == "tools/call":
            text, bad = call(params.get("name", ""), params.get("arguments") or {})
            reply["result"] = {"content": [{"type": "text", "text": text}], "isError": bad}
        else:
            reply["error"] = {"code": -32601, "message": f"unknown method {method}"}
        stdout.write(json.dumps(reply) + "\n")
        stdout.flush()


def ask(prompt: str, system: str, model: str, cwd: str | Path, server_args: list[str] | None = None,
        max_turns: int = 1, timeout_s: int = 1800) -> dict[str, Any]:
    """One `claude -p` run. Returns its JSON result; `is_error` is true if it failed for any reason."""
    exe = shutil.which("claude")
    if not exe:
        return {"is_error": True, "result": "Claude Code is not installed (the `claude` command was not found)"}
    servers = {SERVER: {"type": "stdio", "command": sys.executable, "args": server_args}} if server_args else {}
    cmd = [exe, "-p", prompt, "--output-format", "json", "--model", model, "--system-prompt", system,
           "--max-turns", str(max_turns), "--no-session-persistence", "--permission-mode", "dontAsk",
           "--setting-sources", "project",       # ignore personal settings, hooks and CLAUDE.md
           "--tools", "",                        # no built-in tools
           "--strict-mcp-config", "--mcp-config", json.dumps({"mcpServers": servers})]
    if servers:
        cmd += ["--allowedTools", f"mcp__{SERVER}"]
    # Without a key in the environment, Claude Code uses the plan you are signed in with.
    env = {k: v for k, v in os.environ.items() if k not in {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"}}
    env |= {"CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1", "MCP_TOOL_TIMEOUT": "900000"}
    try:
        proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout_s,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {"is_error": True, "result": f"timed out after {timeout_s}s"}
    try:
        out = json.loads(proc.stdout)
        out = out[-1] if isinstance(out, list) else out
        assert isinstance(out, dict)
        return out
    except (ValueError, IndexError, AssertionError):
        return {"is_error": True, "result": (proc.stdout + proc.stderr).strip()[-500:] or f"exit code {proc.returncode}"}


def to_result(out: dict[str, Any], state: dict[str, Any], seconds: float) -> RunResult:
    usage = out.get("usage") or {}
    finished = bool(state.get("finished"))
    hit_limit = str(out.get("subtype", "")).startswith("error_max")
    failed = bool(out.get("is_error")) and not finished and not hit_limit
    return RunResult(
        finished=finished,
        stop_reason="finished" if finished else "api_error" if failed else "max_turns" if hit_limit else "model_stopped",
        summary=state.get("summary", ""), turns=out.get("num_turns") or 0, tool_calls=state.get("tool_calls", 0),
        input_tokens=usage.get("input_tokens") or 0, output_tokens=usage.get("output_tokens") or 0,
        cache_read_tokens=usage.get("cache_read_input_tokens") or 0,
        cache_write_tokens=usage.get("cache_creation_input_tokens") or 0, elapsed_s=round(seconds, 1),
        bugs=state.get("bugs", []), coverage_history=state.get("coverage", []), mutation_history=state.get("mutation", []),
        error=str(out.get("result") or out.get("subtype") or "unknown error")[:500] if failed else None,
        cost_usd=float(out.get("total_cost_usd") or 0.0))


def run_agent(root: str | Path, source: str, cfg: AgentConfig, state_file: str | Path) -> RunResult:
    """The TestPilot agent, driven by Claude Code. The toolbox lives in the server process and saves its state."""
    state_file = Path(state_file).resolve()
    goal = (f"Target source: `{source}` in the project. Coverage target: {cfg.target_coverage:.0f}%. "
            "Then maximise mutation score and report any real bugs. Begin.")
    start = time.time()
    with tempfile.TemporaryDirectory() as empty:  # Claude Code starts in an empty folder, not in the project
        out = ask(goal, SYSTEM_PROMPT, cfg.model, empty,
                  ["-m", "testpilot.claude_code", str(Path(root).resolve()), source, str(state_file)], cfg.max_turns)
    state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
    if not state and not out.get("is_error"):
        out = {**out, "is_error": True, "result": "Claude Code did not use the TestPilot tools"}
    return to_result(out, state, time.time() - start)


def main(argv: list[str] | None = None) -> None:
    root, source, state_file = argv or sys.argv[1:]
    box, calls = Toolbox(root, source=source), 0

    def call(name: str, args: dict[str, Any]) -> tuple[str, bool]:
        nonlocal calls
        calls += 1
        out = ToolOutput("the session is finished", True) if box.finished else box.dispatch(name, args)
        Path(state_file).write_text(json.dumps({
            "tool_calls": calls, "finished": box.finished, "summary": box.summary, "bugs": box.bugs_as_dicts(),
            "coverage": [s.coverage_percent for s in box.coverage_history],
            "mutation": [m.score for m in box.mutation_history]}), encoding="utf-8")
        return out.text, out.is_error

    serve(TOOL_SCHEMAS, call)


if __name__ == "__main__":
    main()
