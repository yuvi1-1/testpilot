"""Sandboxed tools the agent can call.

Every tool is deliberately narrow:
  * reads are confined to the project root
  * writes are confined to the generated-tests directory (the agent can NEVER edit source code)
  * the only command it can run is pytest, with a timeout
  * mutation testing edits a throwaway copy of the project, never the real files
This is what lets the agent run autonomously without being dangerous.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any

from .mutate import MutationReport, run_mutation_testing

MAX_OUTPUT_CHARS = 6000  # keep tool results small so the context window stays healthy


@dataclass
class ToolOutput:
    text: str
    is_error: bool = False


@dataclass
class Bug:
    id: str
    file: str
    function: str
    title: str
    expected: str
    actual: str
    evidence_test: str
    severity: str


@dataclass
class CoverageSnapshot:
    passed: int
    failed: int
    errors: int
    xfailed: int
    coverage_percent: float
    missing_lines: dict[str, list[int]] = field(default_factory=dict)


# JSON schemas sent to Claude (Anthropic tool-use format)
TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "list_files",
        "description": "List files under a directory of the project (relative path). Use first to discover the code.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Directory relative to project root", "default": "."}},
        },
    },
    {
        "name": "read_file",
        "description": "Read a file from the project with line numbers. Use it to understand behaviour and the documented spec (docstrings).",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "start_line": {"type": "integer", "default": 1},
                "end_line": {"type": "integer"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "write_test_file",
        "description": (
            "Create or overwrite a pytest file inside the generated tests directory. "
            "File name must look like test_*.py. You cannot write anywhere else."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File name, e.g. test_cart.py"},
                "content": {"type": "string", "description": "Full Python source of the test file"},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "run_tests",
        "description": (
            "Run the generated test suite with pytest + coverage. Returns pass/fail counts, "
            "failure output, total coverage and uncovered line numbers per source file."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "run_mutation_tests",
        "description": (
            "Measure how strong the tests are, not just what they execute. Makes small edits to the source "
            "(e.g. < to <=, + to -, negated ifs, changed constants) and reruns the suite for each. Returns the "
            "mutation score and the SURVIVING mutants: changes no test noticed. Suite must be green first. "
            "Slower than run_tests, so call it after coverage is good."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "report_bug",
        "description": (
            "Record a genuine defect in the SOURCE code (behaviour contradicts its documented spec). "
            "Only call this after a test proves it. Do not report bugs in your own tests."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "file": {"type": "string"},
                "function": {"type": "string"},
                "title": {"type": "string"},
                "expected": {"type": "string"},
                "actual": {"type": "string"},
                "evidence_test": {"type": "string", "description": "test file::test name that proves it"},
                "severity": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
            },
            "required": ["file", "function", "title", "expected", "actual", "evidence_test", "severity"],
        },
    },
    {
        "name": "finish",
        "description": "End the session with a short summary once coverage target is met or no further progress is possible.",
        "input_schema": {
            "type": "object",
            "properties": {"summary": {"type": "string"}},
            "required": ["summary"],
        },
    },
]


def _truncate(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    return text[:half] + f"\n... [{len(text) - limit} chars truncated] ...\n" + text[-half:]


class Toolbox:
    def __init__(
        self,
        project_root: str | Path,
        source: str = ".",
        tests_dir: str = "tests_generated",
        pytest_timeout: int = 90,
        max_mutants: int = 60,
    ) -> None:
        self.root = Path(project_root).resolve()
        if not self.root.is_dir():
            raise FileNotFoundError(f"project root not found: {self.root}")
        self.source = source
        self.tests_dir = self._resolve_inside(tests_dir, self.root)
        self.tests_dir.mkdir(parents=True, exist_ok=True)
        self.pytest_timeout = pytest_timeout
        self.max_mutants = max_mutants

        self.bugs: list[Bug] = []
        self.coverage_history: list[CoverageSnapshot] = []
        self.mutation_history: list[MutationReport] = []
        self.files_written: set[str] = set()
        self.finished = False
        self.summary = ""

    # ---------- what counts as "source" ----------
    def source_files(self) -> list[Path]:
        target = self._resolve_inside(self.source, self.root)
        if target.is_file():
            return [target]
        skip = {"__pycache__", ".git", ".venv", "venv", "node_modules", "build", "dist", "site-packages"}
        files = []
        for p in sorted(target.rglob("*.py")):
            rel_parts = p.relative_to(self.root).parts
            if any(part in skip or part.startswith(".") for part in rel_parts[:-1]):
                continue
            if self.tests_dir in p.parents or p.name.startswith("test_") or p.name in {"conftest.py", "setup.py"}:
                continue
            if any(part.startswith("tests") for part in rel_parts[:-1]):
                continue
            files.append(p)
        return files

    def _cov_target(self) -> str:
        """pytest-cov wants a directory or an importable module name, not a .py path."""
        target = self._resolve_inside(self.source, self.root)
        if target.is_file() and target.suffix == ".py":
            return ".".join(target.relative_to(self.root).with_suffix("").parts)
        return str(target)

    # ---------- sandbox helpers ----------
    def _resolve_inside(self, rel: str, base: Path) -> Path:
        p = (base / rel).resolve()
        if p != base and base not in p.parents:
            raise PermissionError(f"path escapes sandbox: {rel}")
        return p

    # ---------- tools ----------
    def list_files(self, path: str = ".") -> ToolOutput:
        base = self._resolve_inside(path, self.root)
        if not base.is_dir():
            return ToolOutput(f"not a directory: {path}", True)
        skip = {"__pycache__", ".git", ".venv", "venv", "node_modules", ".pytest_cache"}
        lines = []
        for p in sorted(base.rglob("*")):
            if any(part in skip for part in p.parts) or p.is_dir():
                continue
            rel = p.relative_to(self.root)
            lines.append(f"{rel}  ({p.stat().st_size} bytes)")
            if len(lines) >= 300:
                lines.append("... (truncated)")
                break
        return ToolOutput("\n".join(lines) or "(empty)")

    def read_file(self, path: str, start_line: int = 1, end_line: int | None = None) -> ToolOutput:
        p = self._resolve_inside(path, self.root)
        if not p.is_file():
            return ToolOutput(f"file not found: {path}", True)
        src = p.read_text(encoding="utf-8", errors="replace").splitlines()
        end = end_line or len(src)
        numbered = [f"{i:4d} | {line}" for i, line in enumerate(src[start_line - 1 : end], start=start_line)]
        return ToolOutput(_truncate("\n".join(numbered)))

    def write_test_file(self, path: str, content: str) -> ToolOutput:
        name = Path(path).name
        if not re.fullmatch(r"test_[A-Za-z0-9_]+\.py", name):
            return ToolOutput("file name must match test_*.py", True)
        target = self._resolve_inside(name, self.tests_dir)
        try:
            compile(content, name, "exec")  # reject syntax errors before they waste a test run
        except SyntaxError as e:
            return ToolOutput(f"SyntaxError, file not written: {e}", True)
        target.write_text(content, encoding="utf-8")
        self.files_written.add(name)
        return ToolOutput(f"wrote {target.relative_to(self.root)} ({len(content.splitlines())} lines)")

    def run_tests(self) -> ToolOutput:
        with tempfile.TemporaryDirectory() as tmp:
            cov_json = Path(tmp) / "coverage.json"
            cmd = [
                sys.executable, "-m", "pytest", str(self.tests_dir),
                "-q", "--tb=short", "-p", "no:cacheprovider",
                f"--cov={self._cov_target()}", "--cov-branch",
                f"--cov-report=json:{cov_json}", "--cov-report=", "-o", "addopts=",
            ]
            env = {**os.environ, "PYTHONPATH": str(self.root), "PYTHONDONTWRITEBYTECODE": "1",
                   "COVERAGE_FILE": str(Path(tmp) / ".coverage")}  # don't litter the user's project
            env.pop("ANTHROPIC_API_KEY", None)  # generated tests never see the key
            try:
                proc = subprocess.run(
                    cmd, cwd=self.root, env=env, capture_output=True, text=True, timeout=self.pytest_timeout
                )
            except subprocess.TimeoutExpired:
                return ToolOutput(f"pytest timed out after {self.pytest_timeout}s (infinite loop?)", True)
            output = proc.stdout + proc.stderr
            snap = self._snapshot(output, cov_json)
        self.coverage_history.append(snap)

        missing = "\n".join(f"  {f}: {lines}" for f, lines in snap.missing_lines.items() if lines) or "  none"
        report = (
            f"passed={snap.passed} failed={snap.failed} errors={snap.errors} xfailed={snap.xfailed}\n"
            f"coverage={snap.coverage_percent:.1f}%\n"
            f"uncovered lines:\n{missing}\n\n"
            f"--- pytest output ---\n{output}"
        )
        return ToolOutput(_truncate(report))

    def _snapshot(self, output: str, cov_json: Path) -> CoverageSnapshot:
        def count(word: str) -> int:
            m = re.search(rf"(\d+) {word}\b", output)
            return int(m.group(1)) if m else 0

        pct, missing = 0.0, {}
        if cov_json.exists():
            data = json.loads(cov_json.read_text())
            stmts = covered = 0
            for fname, info in data.get("files", {}).items():
                fpath = (self.root / fname).resolve()
                if self.tests_dir in fpath.parents or fpath.name.startswith("test_") or fpath.name == "conftest.py":
                    continue  # never count the tests themselves
                s = info["summary"]
                stmts += s["num_statements"] + s.get("num_branches", 0)
                covered += s["covered_lines"] + s.get("covered_branches", 0)
                missing[fname] = info.get("missing_lines", [])
            pct = 100.0 * covered / stmts if stmts else 0.0
        return CoverageSnapshot(
            passed=count("passed"), failed=count("failed"),
            errors=count("errors?"), xfailed=count("xfailed"),
            coverage_percent=round(pct, 2), missing_lines=missing,
        )

    def run_mutation_tests(self) -> ToolOutput:
        files = self.source_files()
        if not files:
            return ToolOutput(f"no Python source files found under {self.source}", True)
        report = run_mutation_testing(self.root, files, self.tests_dir,
                                      max_mutants=self.max_mutants, timeout_s=min(self.pytest_timeout, 30))
        if report.error:
            return ToolOutput(report.render(), True)
        self.mutation_history.append(report)
        return ToolOutput(_truncate(report.render()))

    def report_bug(self, **kw: Any) -> ToolOutput:
        bug = Bug(id=f"BUG-{len(self.bugs) + 1}", **{k: str(kw[k]) for k in Bug.__dataclass_fields__ if k != "id"})
        self.bugs.append(bug)
        return ToolOutput(f"recorded {bug.id}: {bug.title}")

    def finish(self, summary: str) -> ToolOutput:
        self.finished = True
        self.summary = summary
        return ToolOutput("session finished")

    # ---------- dispatcher ----------
    def dispatch(self, name: str, args: dict[str, Any]) -> ToolOutput:
        handlers = {
            "list_files": self.list_files,
            "read_file": self.read_file,
            "write_test_file": self.write_test_file,
            "run_tests": self.run_tests,
            "run_mutation_tests": self.run_mutation_tests,
            "report_bug": self.report_bug,
            "finish": self.finish,
        }
        fn = handlers.get(name)
        if fn is None:
            return ToolOutput(f"unknown tool: {name}", True)
        try:
            return fn(**(args or {}))
        except (PermissionError, TypeError, KeyError, ValueError, OSError) as e:
            return ToolOutput(f"{type(e).__name__}: {e}", True)

    def bugs_as_dicts(self) -> list[dict[str, str]]:
        return [asdict(b) for b in self.bugs]
