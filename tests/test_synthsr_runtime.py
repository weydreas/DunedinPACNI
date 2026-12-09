"""Model-cache migration and offline runtime regressions; no patient data."""
import hashlib
import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "synthsr_runtime.py"
spec = importlib.util.spec_from_file_location("runtime_test", SCRIPT)
rt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rt)

IMAGE = "sha256:" + "a" * 64
WEIGHTS = b"synthetic test bytes -- not real neural weights"


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        patcher = mock.patch.object(rt, "MODEL_SHA", hashlib.sha256(WEIGHTS).hexdigest())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.path = rt.model_path(self.root)

    def store(self, data=WEIGHTS):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_bytes(data)

    def extraction(self, data=WEIGHTS, code=0):
        def fake_run(args, **kw):
            self.assertEqual(args, rt.offline(IMAGE, "cat", rt.LEGACY_MODEL))
            self.assertIn("--pull", args)
            self.assertIn("never", args)
            self.assertIn("none", args)
            kw["stdout"].write(data)
            return subprocess.CompletedProcess(args, code)
        return fake_run

    def test_existing_cache_and_image_never_build_or_download(self):
        self.store()
        with mock.patch.object(rt, "engine", return_value="RUNNING (Linux 29.7.2)"), \
             mock.patch.object(rt, "local_image", return_value=IMAGE), \
             mock.patch.object(rt, "verify_runtime") as verify, \
             mock.patch.object(rt, "adopt") as adopt, \
             mock.patch.object(rt.subprocess, "run") as run:
            image, weights = rt.prepare(self.root)
        self.assertEqual((image, weights), (IMAGE, self.path.resolve()))
        verify.assert_called_once_with(IMAGE)
        adopt.assert_not_called()
        run.assert_not_called()

    def test_adopt_legacy_image_without_build_or_network(self):
        with mock.patch.object(rt, "verify_runtime") as verify, \
             mock.patch.object(rt, "legacy_has_model", return_value=True), \
             mock.patch.object(rt.subprocess, "run", side_effect=self.extraction()) as run:
            self.assertTrue(rt.adopt(IMAGE, self.root))
        verify.assert_called_once_with(IMAGE)
        run.assert_called_once()
        self.assertEqual(self.path.read_bytes(), WEIGHTS)
        self.assertEqual(rt.cache_state(self.root), "VERIFIED")
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_prepare_adopts_currently_downloaded_legacy_weights(self):
        with mock.patch.object(rt, "engine", return_value="RUNNING (Linux 29.7.2)"), \
             mock.patch.object(rt, "local_image", return_value=IMAGE), \
             mock.patch.object(rt, "verify_runtime"), \
             mock.patch.object(rt, "legacy_has_model", return_value=True), \
             mock.patch.object(rt.subprocess, "run", side_effect=self.extraction()) as run:
            image, weights = rt.prepare(self.root)
        self.assertEqual((image, weights), (IMAGE, self.path.resolve()))
        run.assert_called_once()
        self.assertEqual(weights.read_bytes(), WEIGHTS)

    def test_corrupt_legacy_bytes_are_never_published(self):
        with mock.patch.object(rt, "verify_runtime"), \
             mock.patch.object(rt, "legacy_has_model", return_value=True), \
             mock.patch.object(rt.subprocess, "run", side_effect=self.extraction(b"bad")):
            with self.assertRaisesRegex(rt.RuntimeErrorLocal, "SHA-256"):
                rt.adopt(IMAGE, self.root)
        self.assertFalse(self.path.exists())
        self.assertEqual(list(self.path.parent.iterdir()), [])

    def test_failed_extraction_cleans_temporary_file(self):
        with mock.patch.object(rt, "verify_runtime"), \
             mock.patch.object(rt, "legacy_has_model", return_value=True), \
             mock.patch.object(rt.subprocess, "run", side_effect=self.extraction(code=1)):
            with self.assertRaises(rt.RuntimeErrorLocal):
                rt.adopt(IMAGE, self.root)
        self.assertFalse(self.path.exists())
        self.assertEqual(list(self.path.parent.iterdir()), [])

    def test_runtime_only_rebuild_reuses_verified_host_weights(self):
        self.store()
        with mock.patch.object(rt, "engine", return_value="RUNNING (Linux 29.7.2)"), \
             mock.patch.object(rt, "local_image", side_effect=[None, IMAGE]), \
             mock.patch.object(rt, "verify_runtime"), \
             mock.patch.object(rt, "adopt") as adopt, \
             mock.patch.object(rt.subprocess, "run") as run:
            self.assertEqual(rt.prepare(self.root), (IMAGE, self.path.resolve()))
        adopt.assert_not_called()
        run.assert_called_once()
        args = run.call_args.args[0]
        self.assertEqual(args[:2], ["docker", "build"])
        self.assertIn("INCLUDE_MODEL=0", args)
        self.assertEqual(self.path.read_bytes(), WEIGHTS)

    def test_new_install_builds_with_model_then_adopts(self):
        def adopt(_image, _root):
            self.store()
            return True
        with mock.patch.object(rt, "engine", return_value="RUNNING (Linux 29.7.2)"), \
             mock.patch.object(rt, "local_image", side_effect=[None, IMAGE]), \
             mock.patch.object(rt, "verify_runtime"), \
             mock.patch.object(rt, "adopt", side_effect=adopt) as migration, \
             mock.patch.object(rt.subprocess, "run") as run:
            self.assertEqual(rt.prepare(self.root), (IMAGE, self.path.resolve()))
        self.assertIn("INCLUDE_MODEL=1", run.call_args.args[0])
        migration.assert_called_once_with(IMAGE, self.root)

    def test_bad_cache_is_preserved_and_refuses_inference(self):
        self.store(b"bad")
        with mock.patch.object(rt, "engine", return_value="RUNNING (Linux 29.7.2)"), \
             mock.patch.object(rt, "local_image") as inspect, \
             mock.patch.object(rt.subprocess, "run") as run:
            with self.assertRaisesRegex(rt.RuntimeErrorLocal, "invalid"):
                rt.prepare(self.root)
        inspect.assert_not_called()
        run.assert_not_called()
        self.assertEqual(self.path.read_bytes(), b"bad")

    def test_status_with_stopped_docker_still_verifies_local_weights(self):
        self.store()
        with mock.patch.object(rt, "engine", return_value="UNREACHABLE"), \
             mock.patch.object(rt, "local_image") as inspect, \
             mock.patch.object(rt.subprocess, "run") as run:
            status = rt.readiness(self.root, adopt_local=True)
        inspect.assert_not_called()
        run.assert_not_called()
        self.assertEqual(status["Docker Linux Engine"], "UNREACHABLE")
        self.assertEqual(status["SynthSR weights (SHA-256)"], "VERIFIED")
        self.assertTrue(status["SynthSR image"].startswith("UNKNOWN"))

    def test_startup_never_builds_when_image_and_weights_absent(self):
        with mock.patch.object(rt, "engine", return_value="RUNNING (Linux 29.7.2)"), \
             mock.patch.object(rt, "local_image", return_value=None), \
             mock.patch.object(rt.subprocess, "run") as run:
            status = rt.readiness(self.root, adopt_local=True)
        self.assertEqual(status["SynthSR image"], "MISSING")
        self.assertEqual(status["SynthSR weights (SHA-256)"], "MISSING")
        run.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_startup_imports_legacy_model_without_build(self):
        with mock.patch.object(rt, "engine", return_value="RUNNING (Linux 29.7.2)"), \
             mock.patch.object(rt, "local_image", return_value=IMAGE), \
             mock.patch.object(rt, "verify_runtime"), \
             mock.patch.object(rt, "legacy_has_model", return_value=True), \
             mock.patch.object(rt.subprocess, "run", side_effect=self.extraction()) as run:
            status = rt.readiness(self.root, adopt_local=True)
        self.assertEqual(status["SynthSR weights (SHA-256)"], "VERIFIED")
        self.assertIn("adopted", status["SynthSR image"])
        run.assert_called_once()

    def test_failed_adoption_keeps_menu_status_available(self):
        with mock.patch.object(rt, "engine", return_value="RUNNING (Linux 29.7.2)"), \
             mock.patch.object(rt, "local_image", return_value=IMAGE), \
             mock.patch.object(rt, "adopt", side_effect=rt.RuntimeErrorLocal("bad image")):
            status = rt.readiness(self.root, adopt_local=True)
        self.assertIn("FAILED", status["SynthSR image"])
        self.assertIn("NOT VERIFIED", status["SynthSR weights (SHA-256)"])

    def test_missing_image_is_not_confused_with_daemon_error(self):
        with mock.patch.object(rt, "capture", return_value=subprocess.CompletedProcess(
                [], 1, stdout="", stderr="Error: No such image: test")):
            self.assertIsNone(rt.local_image("test"))
        with mock.patch.object(rt, "capture", return_value=subprocess.CompletedProcess(
                [], 1, stdout="", stderr="Cannot connect to the Docker daemon")):
            with self.assertRaises(rt.RuntimeErrorLocal):
                rt.local_image("test")

    def test_runtime_revision_mismatch_blocks_inference(self):
        self.store()
        with mock.patch.object(rt, "engine", return_value="RUNNING (Linux 29.7.2)"), \
             mock.patch.object(rt, "local_image", return_value=IMAGE), \
             mock.patch.object(rt, "capture", return_value=subprocess.CompletedProcess(
                 [], 0, stdout="wrong\n", stderr="")), \
             mock.patch.object(rt.subprocess, "run") as run:
            with self.assertRaisesRegex(rt.RuntimeErrorLocal, "revision"):
                rt.prepare(self.root)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
