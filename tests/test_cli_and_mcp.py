"""CLI and MCP server surface tests (no API key needed)."""
from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from testpilot.cli import main

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "shopping_cart"


@pytest.fixture
def project(tmp_path):
    dst = tmp_path / "proj"
    shutil.copytree(EXAMPLE, dst, ignore=shutil.ignore_patterns("tests_generated", "__pycache__"))
    return dst


def test_audit_command(project, capsys):
    rc = main(["audit", str(project), "--source", "cart.py", "--tests-dir", "tests_baseline"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "coverage: 100.0%" in out and "mutation score:" in out and "surviving mutants" in out


def test_audit_fail_under_gate(project, capsys):
    rc = main(["audit", str(project), "--tests-dir", "tests_baseline", "--fail-under", "95"])
    assert rc == 1 and "FAIL: mutation score" in capsys.readouterr().out


def test_run_requires_api_key(project, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert main(["run", str(project)]) == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_mcp_server_exposes_tools_and_audit_works(project):
    pytest.importorskip("mcp")
    from testpilot import mcp_server

    tools = asyncio.run(mcp_server.server.list_tools())
    assert {t.name for t in tools} == {"audit_tests", "generate_tests"}
    res = mcp_server.audit_tests(str(project), tests_dir="tests_baseline", source="cart.py")
    assert res["coverage_percent"] == 100.0 and res["mutation_score"] < 70 and res["surviving_mutants"]
