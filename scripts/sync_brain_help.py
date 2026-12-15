"""Generate static in-app help from the canonical repository documentation."""
import argparse
from html import escape
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
START = '<div id="helpContent">'
END = '</div>'

def render():
    help_text = (ROOT / "docs/BRAIN_LAB_HELP.md").read_text(encoding="utf-8")
    history = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    blocks = []
    for line in (help_text.strip() + "\n\n" + history.strip()).splitlines():
        if not line.strip():
            continue
        if line.startswith("# "):
            if line == "# История обновлений":
                blocks.append("<h3>История обновлений</h3>")
            continue
        if line.startswith("## "):
            heading = escape(line[3:], quote=False)
            blocks.append(("<h4>" + heading + "</h4>") if heading.startswith("Версия ") else ("<h3>" + heading + "</h3>"))
        else:
            blocks.append("<p>" + escape(line, quote=False) + "</p>")
    return START + "\n" + "\n".join(blocks) + "\n" + END

def entries(history):
    rows = re.findall(r"^## Версия (1(?:\.\d+)?) — PR №(\d+)(?:\s|$)", history, re.M)
    expected = ["1"] + ["1." + str(i) for i in range(1, len(rows))]
    if not rows or [v for v, _ in rows] != expected or len({n for _, n in rows}) != len(rows):
        raise ValueError("Invalid release sequence or duplicate PR")
    return rows

def check_pr_history(current, previous, pr):
    rows = entries(current)
    if rows[-1][1] != str(pr):
        raise ValueError("Latest release entry must name the current PR")
    if previous is not None:
        old = entries(previous)
        if len(rows) != len(old) + 1 or not current.startswith(previous.rstrip() + "\n\n"):
            raise ValueError("Append exactly one release; previous history is immutable")
    # The migration PR introduces the entire reconstructed history; subsequent
    # PRs must append exactly one. Do not equate PR numbers with merge order.

def base_history(base):
    if not re.fullmatch(r"[a-f0-9]{40}", base):
        raise ValueError("Expected exact base SHA")
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT).decode("utf-8").replace("\r\n", "\n")
    git("cat-file", "-e", base + "^{commit}")
    if not git("ls-tree", base, "--", "CHANGELOG.md").strip():
        return None
    return git("show", base + ":CHANGELOG.md")

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--check-pr", nargs=2, metavar=("BASE_SHA","PR_NUMBER"))
    args = parser.parse_args()
    if args.check_pr:
        base, pr = args.check_pr
        if not re.fullmatch(r"[1-9][0-9]*", pr):raise SystemExit("Invalid PR number")
        check_pr_history((ROOT/"CHANGELOG.md").read_text(encoding="utf-8"),base_history(base),pr)
        args.check = True
    path = ROOT / "web/index.html"
    text = path.read_text(encoding="utf-8")
    start = text.index(START)
    end = text.index(END, start) + len(END)
    updated = text[:start] + render() + text[end:]
    if args.check:
        if updated != text:
            raise SystemExit("Brain Lab help out of sync; run python scripts/sync_brain_help.py")
    elif updated != text:
        path.write_text(updated, encoding="utf-8", newline="\n")

if __name__ == "__main__":
    main()
