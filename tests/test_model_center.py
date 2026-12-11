import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest import mock

path = Path(__file__).resolve().parents[1] / "scripts" / "model_center.py"
spec = importlib.util.spec_from_file_location("model_center", path)
mc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mc)


class ModelCenterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_missing_and_partial_are_not_ready(self):
        self.assertEqual(mc.super_state(self.root)[0], "MISSING")
        w, meta, part = mc.cache_paths(self.root)
        w.parent.mkdir(parents=True)
        part.write_bytes(b"partial")
        self.assertEqual(mc.super_state(self.root)[0], "PARTIAL DOWNLOAD")
        w.write_bytes(b"test")
        self.assertIsNone(mc.super_state(self.root)[1])

    def test_status_uses_local_hash_and_detects_tampering(self):
        w, meta, _ = mc.cache_paths(self.root)
        w.parent.mkdir(parents=True)
        w.write_bytes(b"test")
        meta.write_text(mc.json.dumps({"source":mc.URL,"bytes":4,"sha256":mc.sr.digest(w)}))
        self.assertEqual(mc.super_state(self.root)[1], mc.sr.digest(w))
        w.write_bytes(b"fake")
        self.assertEqual(mc.super_state(self.root)[0],"INVALID")

    def test_remove_cancel_does_not_change_results_or_cache(self):
        w, meta, part = mc.cache_paths(self.root)
        w.parent.mkdir(parents=True)
        w.write_bytes(b"test")
        with mock.patch("builtins.input", return_value="no"), mock.patch.object(mc,"require_idle") as idle:
            mc.remove_cache("supersynth", self.root)
        idle.assert_not_called()
        self.assertTrue(w.is_file())

    def test_remove_only_explicit_cache(self):
        w, meta, part = mc.cache_paths(self.root)
        w.parent.mkdir(parents=True)
        w.write_bytes(b"test")
        keep = self.root / "results.csv"
        keep.write_text("unchanged")
        with mock.patch("builtins.input", return_value="DELETE supersynth"), mock.patch.object(mc,"require_idle"):
            mc.remove_cache("supersynth", self.root)
        self.assertFalse(w.exists())
        self.assertEqual(keep.read_text(),"unchanged")

    def test_locked_cache_refuses_deletion(self):
        w, _, _ = mc.cache_paths(self.root)
        w.parent.mkdir(parents=True)
        w.write_bytes(b"test")
        with mock.patch("builtins.input", return_value="DELETE supersynth"), \
             mock.patch.object(mc.sr, "download_lock", side_effect=RuntimeError("busy")):
            with self.assertRaisesRegex(RuntimeError, "busy"):
                mc.remove_cache("supersynth", self.root)
        self.assertTrue(w.is_file())

    def test_probe_is_offline_and_reports_models_independently(self):
        with mock.patch.object(mc.sr,"capture",return_value=mock.Mock(returncode=0,stdout="SUPER_OK\n")) as capture:
            self.assertEqual(mc.probe_runtime("sha256:fake"),(True,False))
        command = capture.call_args.args[0]
        self.assertIn("none",command)
        self.assertIn("never",command)
        for weight in mc.CLINICAL_WEIGHTS:
            self.assertIn(weight,command[-1])


if __name__ == "__main__":
    unittest.main()
