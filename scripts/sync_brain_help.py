"""Generate static in-app help from the canonical repository documentation."""
import argparse
from html import escape
from pathlib import Path
import re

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

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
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
