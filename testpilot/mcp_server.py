"""Expose TestPilot as an MCP server, so Claude Code / Claude Desktop can call it as a tool.

    pip install -e ".[mcp]"
    claude mcp add testpilot -- testpilot-mcp

Then in Claude Code: "audit the tests in ./my_project" or "use testpilot to write tests for ./my_project".
"""
from __future__ import annotations

import os

try:  # MCP Python SDK 2.x
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # MCP Python SDK 1.x
    from mcp.server.fastmcp import FastMCP as _Server

from .agent import AgentConfig, TestPilotAgent
from .report import render_markdown
from .tools import Toolbox

server = _Server("testpilot")


@server.tool()
def audit_tests(project_path: str, tests_dir: str = "tests", source: str = ".", max_mutants: int = 60) -> dict:
    """Grade an existing pytest suite: line+branch coverage and mutation score, plus surviving mutants
    (code changes the tests failed to notice). Does not call any LLM."""
    tb = Toolbox(project_path, source=source, tests_dir=tests_dir, max_mutants=max_mutants)
    cov = tb.run_tests()
    snap = tb.coverage_history[-1]
    result = {"passed": snap.passed, "failed": snap.failed, "errors": snap.errors,
              "coverage_percent": snap.coverage_percent}
    if snap.failed or snap.errors:
        result["note"] = "suite is red; mutation testing skipped"
        result["pytest_output"] = cov.text[-3000:]
        return result
    mut = tb.run_mutation_tests()
    if tb.mutation_history:
        rep = tb.mutation_history[-1]
        result["mutation_score"] = rep.score
        result["surviving_mutants"] = [f"{m.label()} | {m.source_line.strip()}" for m in rep.survivors[:30]]
    else:
        result["note"] = mut.text
    return result


@server.tool()
def generate_tests(project_path: str, source: str = ".", target_coverage: float = 90.0,
                   max_turns: int = 40) -> str:
    """Run the autonomous TestPilot agent: writes pytest tests into <project>/tests_generated, drives coverage
    and mutation score up, and reports real bugs. Returns a Markdown QA report. Needs ANTHROPIC_API_KEY."""
    if not os.getenv("ANTHROPIC_API_KEY"):
        return "ANTHROPIC_API_KEY is not set in the MCP server's environment."
    import anthropic

    tb = Toolbox(project_path, source=source)
    cfg = AgentConfig(model=os.getenv("TESTPILOT_MODEL", "claude-sonnet-5-5"),
                      target_coverage=target_coverage, max_turns=max_turns)
    r = TestPilotAgent(anthropic.Anthropic(max_retries=5), tb, cfg).run()
    return render_markdown(r, source, cfg.model)


def main() -> None:
    server.run()  # stdio transport


if __name__ == "__main__":
    main()
