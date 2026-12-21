"""Unit tests for the sandboxed toolbox."""
from __future__ import annotations

import pytest

from testpilot.tools import Toolbox


@pytest.fixture
def tb(tmp_path):
    (tmp_path / "mathx.py").write_text(
        "def add(a, b):\n    return a + b\n\ndef sign(x):\n    if x < 0:\n        return -1\n    return 1\n"
    )
    return Toolbox(tmp_path, source=".")


def test_read_file_numbers_lines(tb):
    out = tb.read_file("mathx.py")
    assert not out.is_error and "   1 | def add" in out.text


def test_cannot_read_outside_root(tb):
    out = tb.dispatch("read_file", {"path": "../../etc/passwd"})
    assert out.is_error and "escapes sandbox" in out.text


def test_cannot_write_source_or_escape(tb):
    assert tb.write_test_file("mathx.py", "x = 1").is_error
    assert tb.write_test_file("../test_evil.py", "x = 1").text.startswith("wrote")  # name is flattened
    assert (tb.tests_dir / "test_evil.py").exists()
    assert not (tb.root.parent / "test_evil.py").exists()


def test_syntax_errors_rejected(tb):
    out = tb.write_test_file("test_bad.py", "def oops(:\n")
    assert out.is_error and not (tb.tests_dir / "test_bad.py").exists()


def test_run_tests_reports_coverage_and_missing_lines(tb):
    tb.write_test_file("test_m.py", "from mathx import add, sign\n\ndef test_add():\n    assert add(1, 2) == 3\n\n"
                                    "def test_pos():\n    assert sign(5) == 1\n")
    out = tb.run_tests()
    snap = tb.coverage_history[-1]
    assert snap.passed == 2 and snap.failed == 0
    assert 0 < snap.coverage_percent < 100
    assert 6 in snap.missing_lines["mathx.py"]  # the `return -1` branch
    assert "coverage=" in out.text


def test_run_tests_counts_failures(tb):
    tb.write_test_file("test_f.py", "def test_fail():\n    assert 1 == 2\n")
    tb.run_tests()
    assert tb.coverage_history[-1].failed == 1


def test_unknown_tool_and_bad_args(tb):
    assert tb.dispatch("rm_rf", {}).is_error
    assert tb.dispatch("read_file", {"nope": 1}).is_error


def test_report_bug_and_finish(tb):
    tb.dispatch("report_bug", dict(file="mathx.py", function="sign", title="t", expected="e",
                                   actual="a", evidence_test="test_x", severity="low"))
    tb.dispatch("finish", {"summary": "done"})
    assert tb.bugs[0].id == "BUG-1" and tb.finished and tb.summary == "done"
