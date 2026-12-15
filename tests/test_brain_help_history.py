"""Check canonical help and continuous, unique release history."""
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

class BrainHelpHistory(unittest.TestCase):
    def test_help_sync_and_release_sequence(self):
        subprocess.run([sys.executable,str(ROOT/"scripts/sync_brain_help.py"),"--check"],check=True)
        history=(ROOT/"CHANGELOG.md").read_text(encoding="utf-8")
        rows=re.findall(r"^## Версия (1(?:\.\d+)?) — PR №(\d+)",history,re.M)
        self.assertTrue(rows)
        self.assertEqual([v for v,_ in rows],["1"]+["1."+str(i) for i in range(1,len(rows))])
        self.assertEqual(len({n for _,n in rows}),len(rows))
        html=(ROOT/"web/index.html").read_text(encoding="utf-8")
        self.assertIn("<h3>История обновлений</h3>",html)
        self.assertIn("Найти исходные файлы",html)
        self.assertIn("Синтетический FLAIR 1 мм остаётся синтетическим",html)
