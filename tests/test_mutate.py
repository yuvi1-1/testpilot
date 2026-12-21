"""Tests for the AST mutation engine."""
from __future__ import annotations

import ast
import shutil
from pathlib import Path

from testpilot.mutate import apply_mutant, find_mutants, run_mutation_testing
from testpilot.tools import Toolbox

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "shopping_cart"

SRC = '''
def clamp(x, lo=0, hi=10):
    """Clamp x into [lo, hi]."""
    if x < lo:
        return lo
    if x > hi and True:
        return hi
    return x + 0

if __name__ == "__main__":
    print(clamp(5))
'''


def test_finds_expected_kinds_and_skips_main_guard_and_docstrings():
    muts = find_mutants("m.py", SRC)
    kinds = {m.kind for m in muts}
    assert {"compare", "logic", "branch", "return", "constant", "arith"} <= kinds
    assert not any(m.line == 10 and m.kind == "branch" for m in muts)  # __main__ guard untouched
    assert all("Clamp" not in m.description for m in muts)              # docstrings never mutated


def test_each_mutant_is_valid_python_and_differs_from_original():
    original = ast.unparse(ast.parse(SRC))
    muts = find_mutants("m.py", SRC)
    outputs = {apply_mutant(SRC, m.index) for m in muts}
    for out in outputs:
        ast.parse(out)
    assert original not in outputs
    assert len(outputs) == len(muts)  # every mutation point produces a distinct program


def test_specific_mutation_applies():
    muts = find_mutants("m.py", SRC)
    lt = next(m for m in muts if m.description == "< -> <=")
    assert "if x <= lo" in apply_mutant(SRC, lt.index)


def _project(tmp_path: Path, tests: str) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "clampmod.py").write_text(SRC)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_c.py").write_text(tests)
    return tmp_path


def test_weak_suite_has_survivors_strong_suite_kills_more(tmp_path):
    weak = _project(tmp_path / "w", "from clampmod import clamp\n\ndef test_runs():\n    clamp(-1); clamp(50); clamp(5)\n")
    strong = _project(tmp_path / "s", (
        "from clampmod import clamp\n\n"
        "def test_values():\n"
        "    assert clamp(-1) == 0 and clamp(0) == 0 and clamp(50) == 10\n"
        "    assert clamp(10) == 10 and clamp(5) == 5 and clamp(11, hi=11) == 11\n"))
    w = run_mutation_testing(weak, [weak / "clampmod.py"], weak / "tests")
    s = run_mutation_testing(strong, [strong / "clampmod.py"], strong / "tests")
    assert w.error is None and s.error is None
    assert w.score < 20 and s.score > 60 and s.score > w.score
    assert len(w.survivors) > len(s.survivors)
    assert (weak / "clampmod.py").read_text() == SRC  # the real file is never touched


def test_refuses_red_suite(tmp_path):
    p = _project(tmp_path, "def test_bad():\n    assert False\n")
    rep = run_mutation_testing(p, [p / "clampmod.py"], p / "tests")
    assert rep.error and "must pass" in rep.error


def test_baseline_demo_suite_has_full_coverage_but_weak_mutation_score(tmp_path):
    proj = tmp_path / "cart"
    shutil.copytree(EXAMPLE, proj, ignore=shutil.ignore_patterns("tests_generated", "__pycache__"))
    tb = Toolbox(proj, source="cart.py", tests_dir="tests_baseline")
    tb.run_tests()
    assert tb.coverage_history[-1].coverage_percent == 100.0
    out = tb.run_mutation_tests()
    assert not out.is_error and tb.mutation_history[-1].score < 70
    assert "GST_RATE" in out.text  # doubling GST goes unnoticed by the weak suite
