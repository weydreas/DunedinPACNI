"""PR-only portable checks; current target branch must be an ancestor of reviewed HEAD."""
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]

def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()

def run(*args):
    subprocess.run(args, cwd=ROOT, check=True)

def main():
    sha = os.environ.get("CI_COMMIT_SHA", "")
    pr = os.environ.get("CI_COMMIT_PULL_REQUEST", "")
    if (os.environ.get("CI_PIPELINE_EVENT") != "pull_request"
            or os.environ.get("CI_COMMIT_TARGET_BRANCH") != "master"
            or not re.fullmatch(r"[a-f0-9]{40}", sha)
            or not re.fullmatch(r"[1-9][0-9]*", pr)
            or git("rev-parse", "HEAD") != sha):
        raise SystemExit("Incorrect PR or checkout identity")
    fetch = ["fetch", "--no-tags"]
    if git("rev-parse", "--is-shallow-repository") == "true":
        fetch.append("--unshallow")
    fetch += ["origin", "refs/heads/master:refs/remotes/origin/master"]
    run("git", *fetch)
    base = git("rev-parse", "refs/remotes/origin/master")
    run("git", "merge-base", "--is-ancestor", base, sha)
    run(sys.executable, "-B", "scripts/sync_brain_help.py", "--check-pr", base, pr)
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"))
    if suite.countTestCases() == 0:
        raise SystemExit("No tests discovered")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful() or result.testsRun <= len(result.skipped):
        raise SystemExit(1)
    run("node", "--check", "web/app.js")
    # Reject a base that moved while the tests were executing.
    remote = git("ls-remote", "--exit-code", "origin", "refs/heads/master").split()
    if not remote or remote[0] != base:
        raise SystemExit("Target branch moved; repeat review and CI")

if __name__ == "__main__":
    main()
