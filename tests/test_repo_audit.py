"""
The guard against the worst thing found on this project.

The test suite runs against the WORKING TREE. Nothing about a green suite
tells you what a clone contains — which is how 23 modules, all of `docs/`
and 21 test files came to exist only on one laptop while the repository
still held the pre-fix system, and still imported cleanly.

`repo_audit.py` answers the different question: does the repository
contain the system? These tests make it run in CI as well as by hand.
"""
import os
import subprocess
import sys

import pytest

import repo_audit

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="module")
def findings():
    if not repo_audit.is_git_repository():
        pytest.skip("not a git repository")
    return repo_audit.audit()


def _by_kind(findings, kind):
    return [f for f in findings if f.kind == kind]


# --- the two halves of the trap ---------------------------------------

def test_no_source_file_is_missing_from_the_repository(findings):
    """FORWARD: a file on disk but not in the index is a file their clone
    does not get. This is what actually happened."""
    untracked = _by_kind(findings, "UNTRACKED")
    assert untracked == [], (
        "these exist here but NOT in the repository, so a clone would not "
        "have them:\n" + "\n".join(f"  {f.path}" for f in untracked))


def test_no_deleted_file_is_still_in_the_repository(findings):
    """BACKWARD: a file in the index but not on disk comes BACK on clone.
    ironvalue_client.py — the fabricated-valuation model — survived its
    own deletion this way."""
    resurrected = _by_kind(findings, "RESURRECTED")
    assert resurrected == [], (
        "these are deleted here but still in the repository, so a clone "
        "would resurrect them:\n" + "\n".join(f"  {f.path}" for f in resurrected))


def test_no_secret_or_local_state_is_tracked(findings):
    leaked = _by_kind(findings, "SECRET-OR-STATE")
    assert leaked == [], "\n".join(f"  {f.path}" for f in leaked)


# --- the audit is trustworthy -----------------------------------------

def test_it_reports_a_module_that_is_not_tracked(tmp_path, monkeypatch):
    """Prove the check catches the real failure, rather than passing
    because it matches nothing."""
    monkeypatch.setattr(repo_audit, "_git",
                        lambda *a: [] if a[0] == "ls-files" else ["main"])
    monkeypatch.setattr(repo_audit, "working_tree_files",
                        lambda: ["scoring.py", "auth.py"])
    monkeypatch.setattr(repo_audit, "_ignored_by_git", lambda path: False)
    monkeypatch.setattr(os.path, "exists", lambda p: True)

    kinds = [f.kind for f in repo_audit.audit()]
    assert kinds.count("UNTRACKED") == 2


def test_it_reports_a_tracked_file_that_no_longer_exists(monkeypatch):
    """The RESURRECTED check: in the git index, absent from disk, so a
    fresh clone would bring it back.

    The fixture filename must be one that genuinely does not exist —
    `audit()` calls the real os.path.exists against the repo, which is
    the whole point of the check and is not monkeypatched here.

    This test used to name `ironvalue_client.py`, chosen because that
    was THE example of the failure mode: the deleted fabricated-valuation
    model, still in the index. A real IronValue client was added under
    the same filename on 2026-08-08, so the file now exists, the audit
    correctly reported nothing, and the test failed on a true result.
    A deliberately non-existent name keeps it pinned to the behaviour
    rather than to one historical file.
    """
    missing = "a_file_that_does_not_exist_on_disk.py"
    assert not os.path.exists(os.path.join(REPO, missing)), (
        "this fixture only works while the filename is absent")

    monkeypatch.setattr(repo_audit, "_git",
                        lambda *a: ([missing] if a[0] == "ls-files" else []))
    monkeypatch.setattr(repo_audit, "working_tree_files", lambda: [])
    resurrected = [f for f in repo_audit.audit() if f.kind == "RESURRECTED"]
    assert len(resurrected) == 1
    assert missing in resurrected[0].path
    assert "git rm --cached" in resurrected[0].detail


def test_it_does_not_flag_deliberately_ignored_files():
    """.env is untracked ON PURPOSE. Flagging it would train whoever runs
    this to ignore the output."""
    if not repo_audit.is_git_repository():
        pytest.skip("not a git repository")
    if os.path.exists(os.path.join(REPO, ".env")):
        assert repo_audit._ignored_by_git(".env")


# --- it runs standalone, which is how it is used before a delivery ----

def test_the_script_runs_standalone():
    """It must work as a plain command, because that is how it is used
    before a delivery.

    This deliberately does NOT fail on a non-zero exit. The script also
    reports UNCOMMITTED work, which is the normal state of a checkout
    mid-edit — a test that failed on it would make the suite unrunnable
    while you were writing code, and a suite you cannot run mid-edit is a
    suite people stop running. The findings that matter are asserted
    directly above, on their own.
    """
    result = subprocess.run([sys.executable, "repo_audit.py"], cwd=REPO,
                            capture_output=True, text=True, timeout=60)
    assert "REPOSITORY AUDIT" in result.stdout
    assert result.returncode in (0, 1)


def test_uncommitted_work_is_reported_but_is_not_a_test_failure(findings):
    """Surfaced so it cannot be missed before a delivery; not asserted,
    so the suite stays usable while you work."""
    uncommitted = _by_kind(findings, "UNCOMMITTED")
    if uncommitted:
        print("\nNOTE: uncommitted files — a clone gets the last COMMIT:\n"
              + "\n".join(f"  {f.path}" for f in uncommitted))


def test_it_reports_whether_a_remote_exists():
    """A repository with no remote has not been delivered anywhere,
    however clean its index is."""
    if not repo_audit.is_git_repository():
        pytest.skip("not a git repository")
    summary = repo_audit.delivery_summary()
    assert "remotes" in summary
    assert summary["commit"]
    assert summary["tracked_files"] > 0


def test_it_is_documented_as_a_pre_delivery_step():
    """A guard nobody knows to run is not a guard."""
    for path in ("README.md", "docs/HANDOVER_SOURCE.md"):
        with open(os.path.join(REPO, path), encoding="utf-8") as handle:
            assert "repo_audit" in handle.read(), (
                f"{path} does not mention repo_audit.py")
