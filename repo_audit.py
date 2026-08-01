"""
Does the repository contain the system?

RUN THIS BEFORE ANY DELIVERY.

    python repo_audit.py        # exits non-zero on any finding

WHY THIS EXISTS
---------------
On 2026-08-01 this repository tracked 35 files. Twenty-three modules, the
whole of `docs/`, and twenty-one test files existed only in the working
tree. A `git clone` therefore produced a system that:

  * had `SEARCH_CITY = "Nebraska"` — the original geo-targeting defect,
    which returned zero Nebraska listings out of 431
  * resurrected `ironvalue_client.py`, deleted locally but still in the
    index, whose hand-typed valuation table was quoted to sellers as an
    appraisal under a third party's trademark
  * had no authentication, no credential gate, no in-market filter, no
    suppression stamps and no attribution trail

**And it imported cleanly and ran.** A clone that fails announces itself.
That one would not have. Every defect found over a month of work would
have shipped, and every fix would have stayed on one laptop.

The trap is symmetric, and both halves are checked here:

  FORWARD   a file on disk but not in the index — their clone lacks it
  BACKWARD  a file in the index but not on disk — their clone RESURRECTS it

Neither shows up in the test suite, because the suite runs against the
working tree. Nothing about a passing test run tells you what a clone
contains. That is the whole point.

WHY A SCRIPT AND NOT ONLY A TEST
--------------------------------
This needs `git`, which the test suite otherwise never requires. It is
therefore a standalone script that `tests/test_repo_audit.py` invokes, so
it runs both ways: in CI with everything else, and by hand before a
delivery, where it is the last thing anyone should run.
"""
import os
import subprocess
import sys
from typing import Dict, List

REPO = os.path.dirname(os.path.abspath(__file__))

# Extensions that constitute the deliverable. A stray .png or .log going
# untracked is not a delivery failure; a missing module is.
TRACKED_SUFFIXES = (".py", ".md", ".txt", ".json", ".cfg", ".toml", ".yml",
                    ".yaml", ".example")

# Directories that legitimately hold untracked content.
IGNORED_DIRS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache",
                "data", "build", "dist", "logs", "node_modules", ".idea",
                ".vscode", "build_venv"}

# Files that must NEVER be tracked, whatever else is true.
MUST_NOT_BE_TRACKED = (".env",)
MUST_NOT_BE_TRACKED_PREFIXES = ("data/",)


class Finding:
    def __init__(self, kind: str, path: str, detail: str):
        self.kind = kind
        self.path = path
        self.detail = detail

    def __str__(self) -> str:
        return f"[{self.kind}] {self.path}\n      {self.detail}"


def _git(*args) -> List[str]:
    result = subprocess.run(["git", *args], cwd=REPO,
                            capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return [line for line in result.stdout.splitlines() if line.strip()]


def is_git_repository() -> bool:
    try:
        _git("rev-parse", "--git-dir")
        return True
    except (RuntimeError, FileNotFoundError):
        return False


def _ignored_by_git(path: str) -> bool:
    """Whether git deliberately ignores this path.

    A file matching .gitignore is untracked ON PURPOSE — `.env` is the
    obvious one — and reporting it would train whoever runs this to
    ignore the output.
    """
    result = subprocess.run(["git", "check-ignore", "-q", path],
                            cwd=REPO, capture_output=True)
    return result.returncode == 0


def working_tree_files() -> List[str]:
    found = []
    for root, dirs, names in os.walk(REPO):
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS]
        for name in names:
            if not name.endswith(TRACKED_SUFFIXES):
                continue
            absolute = os.path.join(root, name)
            found.append(os.path.relpath(absolute, REPO))
    return sorted(found)


def audit() -> List[Finding]:
    findings: List[Finding] = []
    tracked = set(_git("ls-files"))
    on_disk = working_tree_files()

    # FORWARD: on disk, not in the index. Their clone would not have it.
    for path in on_disk:
        if path in tracked:
            continue
        if _ignored_by_git(path):
            continue
        findings.append(Finding(
            "UNTRACKED", path,
            "Present here but NOT in the repository. A clone would not "
            "contain it. If it is part of the system, `git add` it; if it "
            "is local scratch, add it to .gitignore."))

    # BACKWARD: in the index, not on disk. Their clone would resurrect it.
    for path in sorted(tracked):
        if not os.path.exists(os.path.join(REPO, path)):
            findings.append(Finding(
                "RESURRECTED", path,
                "In the repository but NOT on disk. A clone would bring it "
                "back. This is how ironvalue_client.py — the deleted "
                "fabricated-valuation model — survived its own deletion. "
                "Run `git rm --cached` on it."))

    # Secrets and local state must never be in the index.
    for path in sorted(tracked):
        if path in MUST_NOT_BE_TRACKED or path.startswith(MUST_NOT_BE_TRACKED_PREFIXES):
            findings.append(Finding(
                "SECRET-OR-STATE", path,
                "Tracked, and must not be. Remove it from the index and "
                "rotate anything it contained."))

    # Uncommitted changes: the index can be perfect while the commit is not.
    dirty = _git("status", "--porcelain")
    for line in dirty:
        status, _, path = line.partition(" ")
        path = path.strip().strip('"')
        if not path.endswith(TRACKED_SUFFIXES):
            continue
        findings.append(Finding(
            "UNCOMMITTED", path,
            f"Modified or staged but not committed ({status.strip()}). A "
            "clone gets the last COMMIT, not the working tree."))

    return findings


def delivery_summary() -> Dict:
    """Facts about what a clone would actually receive."""
    head = _git("rev-parse", "HEAD")[0]
    branch = _git("rev-parse", "--abbrev-ref", "HEAD")[0]
    tracked = _git("ls-files")
    try:
        remotes = _git("remote")
    except RuntimeError:
        remotes = []
    return {
        "commit": head,
        "branch": branch,
        "tracked_files": len(tracked),
        "tracked_modules": len([f for f in tracked
                                if f.endswith(".py") and "/" not in f]),
        "tracked_tests": len([f for f in tracked if f.startswith("tests/")]),
        "tracked_docs": len([f for f in tracked if f.startswith("docs/")]),
        "remotes": remotes,
    }


def main() -> int:
    if not is_git_repository():
        print("Not a git repository — nothing to audit.")
        return 0

    summary = delivery_summary()
    print("=" * 68)
    print("  REPOSITORY AUDIT — what a clone would actually receive")
    print("=" * 68)
    print(f"  branch          {summary['branch']}")
    print(f"  commit          {summary['commit']}")
    print(f"  tracked files   {summary['tracked_files']} "
          f"({summary['tracked_modules']} modules, "
          f"{summary['tracked_tests']} tests, {summary['tracked_docs']} docs)")
    if summary["remotes"]:
        print(f"  remotes         {', '.join(summary['remotes'])}")
    else:
        print("  remotes         NONE — nothing has been pushed anywhere.")
        print("                  Whatever is here exists on this machine only.")
    print()

    findings = audit()
    if not findings:
        print("✅ No findings. The repository contains the system.")
        if not summary["remotes"]:
            print()
            print("   NOTE: with no remote configured, a clone is only")
            print("   possible from this directory. Add a remote and push")
            print("   before calling this delivered.")
            return 0
        return 0

    print(f"❌ {len(findings)} finding(s):\n")
    for finding in findings:
        print(f"  {finding}\n")
    print("Fix these before delivering. A clone is what they receive —")
    print("not this directory, and not a passing test run.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
