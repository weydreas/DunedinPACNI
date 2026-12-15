"""Check canonical help and continuous, unique release history."""
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from sync_brain_help import check_pr_history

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

    def test_append_only_per_pr(self):
        previous="# История обновлений\n\n## Версия 1 — PR №4\n\nOriginal\n"
        current=previous.rstrip()+"\n\n## Версия 1.1 — PR №9\n\nNew\n"
        check_pr_history(current,previous,9)
        check_pr_history(current,None,9)
        for bad in (previous,current.replace("Original","Edited"),current.replace("1.1","1.2"),
                    current+"\n## Версия 1.2 — PR №10\n\nExtra\n"):
            with self.assertRaises(ValueError):check_pr_history(bad,previous,9)
        with self.assertRaises(ValueError):check_pr_history(current,previous,10)
