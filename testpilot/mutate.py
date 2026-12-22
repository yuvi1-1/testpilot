"""Lightweight AST mutation testing, no external tools needed.

Coverage tells you which lines ran. Mutation testing tells you whether the tests would notice if
those lines were wrong. We make small, realistic edits to the source ("mutants"): flip `<` to `<=`,
`+` to `-`, `and` to `or`, negate an `if`, nudge a constant, drop a return value. Then we rerun
the suite once per mutant:

    killed   -> some test failed: the suite catches that kind of bug
    survived -> every test still passed: a blind spot (or, rarely, an equivalent mutant)

mutation score = killed / total. TestPilot feeds the survivors back to Claude so it can write
tests that kill them.
"""
from __future__ import annotations

import ast
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

BINOP_SWAPS: dict[type, type] = {
    ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Div, ast.Div: ast.Mult,
    ast.FloorDiv: ast.Div, ast.Mod: ast.FloorDiv, ast.Pow: ast.Mult,
}
CMP_SWAPS: dict[type, type] = {
    ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt,
    ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.In: ast.NotIn, ast.NotIn: ast.In,
    ast.Is: ast.IsNot, ast.IsNot: ast.Is,
}
SYMBOLS: dict[type, str] = {
    ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/", ast.FloorDiv: "//", ast.Mod: "%",
    ast.Pow: "**", ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">=", ast.Eq: "==",
    ast.NotEq: "!=", ast.In: "in", ast.NotIn: "not in", ast.Is: "is", ast.IsNot: "is not",
    ast.And: "and", ast.Or: "or",
}


@dataclass
class Mutant:
    file: str        # path relative to project root
    index: int       # n-th mutation point in that file (deterministic traversal order)
    line: int
    kind: str
    description: str
    source_line: str = ""

    def label(self) -> str:
        return f"{self.file}:{self.line} [{self.kind}] {self.description}"


@dataclass
class MutationReport:
    total: int = 0
    killed: int = 0
    timed_out: int = 0
    survivors: list[Mutant] = field(default_factory=list)
    candidates: int = 0           # mutation points found before sampling
    elapsed_s: float = 0.0
    error: str | None = None

    @property
    def score(self) -> float:
        return round(100.0 * self.killed / self.total, 1) if self.total else 0.0

    def render(self, max_survivors: int = 20) -> str:
        if self.error:
            return f"mutation testing not run: {self.error}"
        sampled = f" (sampled from {self.candidates})" if self.candidates > self.total else ""
        lines = [
            f"mutation score: {self.score:.1f}%  ({self.killed}/{self.total} mutants killed{sampled}, "
            f"{self.timed_out} by timeout, {self.elapsed_s:.1f}s)",
        ]
        if self.survivors:
            lines.append("surviving mutants (the suite did NOT notice these changes):")
            for m in self.survivors[:max_survivors]:
                lines.append(f"  {m.label():<55} | {m.source_line.strip()[:70]}")
            if len(self.survivors) > max_survivors:
                lines.append(f"  ... and {len(self.survivors) - max_survivors} more")
        else:
            lines.append("no survivors: every mutant was caught")
        return "\n".join(lines)


class _Mutator(ast.NodeTransformer):
    """Walks a module. With target=None it only records mutation points; otherwise it applies the
    target-th one. Both passes visit nodes in the same order, so indices are stable."""

    def __init__(self, target: int | None = None) -> None:
        self.target = target
        self.points: list[tuple[int, str, str]] = []

    def _hit(self, node: ast.AST, kind: str, desc: str) -> bool:
        self.points.append((getattr(node, "lineno", 0), kind, desc))
        return len(self.points) - 1 == self.target

    def visit_BinOp(self, node: ast.BinOp) -> ast.AST:
        self.generic_visit(node)
        new = BINOP_SWAPS.get(type(node.op))
        if new and self._hit(node, "arith", f"{SYMBOLS[type(node.op)]} -> {SYMBOLS[new]}"):
            node.op = new()
        return node

    def visit_AugAssign(self, node: ast.AugAssign) -> ast.AST:
        self.generic_visit(node)
        new = BINOP_SWAPS.get(type(node.op))
        if new and self._hit(node, "arith", f"{SYMBOLS[type(node.op)]}= -> {SYMBOLS[new]}="):
            node.op = new()
        return node

    def visit_Compare(self, node: ast.Compare) -> ast.AST:
        self.generic_visit(node)
        for i, op in enumerate(node.ops):
            new = CMP_SWAPS.get(type(op))
            if new and self._hit(node, "compare", f"{SYMBOLS[type(op)]} -> {SYMBOLS[new]}"):
                node.ops[i] = new()
        return node

    def visit_BoolOp(self, node: ast.BoolOp) -> ast.AST:
        self.generic_visit(node)
        new = ast.Or if isinstance(node.op, ast.And) else ast.And
        if self._hit(node, "logic", f"{SYMBOLS[type(node.op)]} -> {SYMBOLS[new]}"):
            node.op = new()
        return node

    def visit_If(self, node: ast.If) -> ast.AST:
        self.generic_visit(node)
        if _is_main_guard(node.test):
            return node
        if self._hit(node, "branch", "negate if-condition"):
            node.test = ast.UnaryOp(op=ast.Not(), operand=node.test)
        return node

    def visit_IfExp(self, node: ast.IfExp) -> ast.AST:
        self.generic_visit(node)
        if self._hit(node, "branch", "negate conditional expression"):
            node.test = ast.UnaryOp(op=ast.Not(), operand=node.test)
        return node

    def visit_Return(self, node: ast.Return) -> ast.AST:
        self.generic_visit(node)
        if node.value is not None and not (isinstance(node.value, ast.Constant) and node.value.value is None):
            if self._hit(node, "return", "return value -> None"):
                node.value = ast.Constant(value=None)
        return node

    def visit_Constant(self, node: ast.Constant) -> ast.AST:
        v = node.value
        if isinstance(v, bool):
            if self._hit(node, "constant", f"{v} -> {not v}"):
                return ast.copy_location(ast.Constant(value=not v), node)
        elif isinstance(v, int):
            if self._hit(node, "constant", f"{v} -> {v + 1}"):
                return ast.copy_location(ast.Constant(value=v + 1), node)
        elif isinstance(v, float):
            new = v * 2 if v else 1.0
            if self._hit(node, "constant", f"{v} -> {new}"):
                return ast.copy_location(ast.Constant(value=new), node)
        return node


def _is_main_guard(test: ast.AST) -> bool:
    return isinstance(test, ast.Compare) and isinstance(test.left, ast.Name) and test.left.id == "__name__"


def find_mutants(rel_path: str, source: str) -> list[Mutant]:
    tree = ast.parse(source)
    m = _Mutator()
    m.visit(tree)
    src_lines = source.splitlines()
    return [
        Mutant(rel_path, i, line, kind, desc, src_lines[line - 1] if 0 < line <= len(src_lines) else "")
        for i, (line, kind, desc) in enumerate(m.points)
    ]


def apply_mutant(source: str, index: int) -> str:
    tree = ast.parse(source)
    m = _Mutator(target=index)
    tree = m.visit(tree)
    ast.fix_missing_locations(tree)
    return ast.unparse(tree)


def _sample(items: list[Mutant], k: int) -> list[Mutant]:
    if len(items) <= k:
        return items
    step = len(items) / k  # evenly spread across files and lines, deterministic
    return [items[int(i * step)] for i in range(k)]


def run_mutation_testing(
    root: Path,
    source_files: list[Path],
    tests_dir: Path,
    max_mutants: int = 60,
    timeout_s: int = 20,
) -> MutationReport:
    """Run the test suite in tests_dir once per mutant, against a throwaway copy of the project."""
    start = time.time()
    report = MutationReport()
    root, tests_dir = root.resolve(), tests_dir.resolve()
    if not any(tests_dir.glob("test_*.py")):
        report.error = f"no test_*.py files in {tests_dir.name}/"
        return report

    tmp = Path(tempfile.mkdtemp(prefix="testpilot_mut_"))
    work = tmp / "proj"
    try:
        shutil.copytree(root, work, ignore=shutil.ignore_patterns(
            "__pycache__", ".git", ".venv", "venv", ".pytest_cache", "node_modules", ".coverage*"))
        work_tests = work / tests_dir.relative_to(root)
        env = {**os.environ, "PYTHONPATH": str(work), "PYTHONDONTWRITEBYTECODE": "1"}  # no stale .pyc
        env.pop("ANTHROPIC_API_KEY", None)  # generated tests never see the key
        cmd = [sys.executable, "-m", "pytest", str(work_tests), "-x", "-q", "-p", "no:cacheprovider",
               "--no-header", "-o", "addopts="]

        def suite_fails() -> bool | None:
            try:
                proc = subprocess.run(cmd, cwd=work, env=env, capture_output=True, text=True, timeout=timeout_s)
            except subprocess.TimeoutExpired:
                return None  # hung: counts as detected
            return proc.returncode != 0

        baseline = suite_fails()
        if baseline is None or baseline:
            report.error = "the test suite must pass (xfail allowed) on unmodified code before mutation testing"
            return report

        mutants: list[Mutant] = []
        originals: dict[str, str] = {}
        for f in source_files:
            rel = str(f.resolve().relative_to(root))
            originals[rel] = (work / rel).read_text(encoding="utf-8")
            mutants += find_mutants(rel, originals[rel])
        report.candidates = len(mutants)
        chosen = _sample(mutants, max_mutants)

        for m in chosen:
            target = work / m.file
            target.write_text(apply_mutant(originals[m.file], m.index), encoding="utf-8")
            outcome = suite_fails()
            target.write_text(originals[m.file], encoding="utf-8")
            report.total += 1
            if outcome is None:
                report.killed += 1
                report.timed_out += 1
            elif outcome:
                report.killed += 1
            else:
                report.survivors.append(m)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        report.elapsed_s = round(time.time() - start, 1)
    return report
