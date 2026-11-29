import json

import pytest

from ci import compare_guard_runs as cgr


def _run(tmp_path, name, tests, attempt_tests=None):
    d = tmp_path / name
    d.mkdir()
    (d / "patch_guards_parity.json").write_text(json.dumps({"gate": "patch_guards_parity", "tests": tests}))
    if attempt_tests:
        (d / "patch_guards_parity.attempt2.json").write_text(json.dumps({"tests": attempt_tests}))
    return d


def test_regression_blocks_and_fix_is_reported(tmp_path, capsys):
    prev = _run(tmp_path, "prev", {"patches/a.py": "pass", "patches/b.py": "fail", "patches/c.py": "fail"})
    cand = _run(tmp_path, "cand", {"patches/a.py": "fail", "patches/b.py": "pass", "patches/c.py": "fail",
                                   "patches/d.py": "pass"})
    assert cgr.main([str(prev), str(cand)]) == 1
    out = capsys.readouterr().out
    assert "Regressed (1)" in out and "patches/a.py" in out
    assert "Fixed (1)" in out and "Fail on both (1)" in out and "New guards (1)" in out
    assert "2/4 guards pass" in out


def test_waiver_needs_a_reason_and_releases(tmp_path):
    prev = _run(tmp_path, "prev", {"patches/a.py": "pass"})
    cand = _run(tmp_path, "cand", {"patches/a.py": "fail"})
    with pytest.raises(SystemExit):
        cgr.main([str(prev), str(cand), "--waive", "patches/a.py"])
    with pytest.raises(SystemExit):
        cgr.main([str(prev), str(cand), "--waive", "patches/zzz.py=typo"])
    assert cgr.main([str(prev), str(cand), "--waive", "patches/a.py=host timing, passes 3/3 alone"]) == 0


def test_a_later_attempt_that_passes_counts(tmp_path):
    prev = _run(tmp_path, "prev", {"patches/a.py": "pass"})
    cand = _run(tmp_path, "cand", {"patches/a.py": "fail"}, attempt_tests={"patches/a.py": "pass"})
    assert cgr.main([str(prev), str(cand)]) == 0


def test_a_new_guard_that_fails_blocks(tmp_path):
    prev = _run(tmp_path, "prev", {"patches/a.py": "pass"})
    cand = _run(tmp_path, "cand", {"patches/a.py": "pass", "patches/new.py": "fail"})
    assert cgr.main([str(prev), str(cand)]) == 1


def test_empty_dir_is_an_error(tmp_path):
    (tmp_path / "empty").mkdir()
    prev = _run(tmp_path, "prev", {"patches/a.py": "pass"})
    with pytest.raises(SystemExit):
        cgr.main([str(prev), str(tmp_path / "empty")])
