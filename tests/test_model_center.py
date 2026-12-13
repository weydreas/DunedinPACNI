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

    def test_snapshot_is_read_only_and_sizes_are_measured(self):
        w,meta,_=mc.cache_paths(self.root)
        w.parent.mkdir(parents=True)
        w.write_bytes(b"test")
        meta.write_text(mc.json.dumps({"source":mc.URL,"bytes":4,"sha256":mc.sr.digest(w)}))
        with mock.patch.object(mc.sr,"engine",return_value="RUNNING"), mock.patch.object(mc.sr,"local_image",side_effect=lambda ref: mc.ISOLATED_SUPER_ID if ref==mc.ISOLATED_SUPER_TAG else None), mock.patch.object(mc,"inspect_image",return_value={"Size":5788000000}), mock.patch.object(mc.subprocess,"run") as run:
            data=mc.cloud_snapshot(self.root)
        self.assertEqual(data["rows"]["super_image"],{"state":"present","bytes":5788000000})
        self.assertEqual(data["rows"]["super_weights"],{"state":"present","bytes":4})
        self.assertEqual(data["rows"]["fs82_image"]["state"],"missing")
        self.assertEqual(data["rows"]["synth_weights"]["state"],"missing")
        run.assert_not_called()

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


    def test_remove_fs82_refuses_nonrootless(self):
        with mock.patch.object(mc.sr,"capture",return_value=mock.Mock(returncode=0,stdout="[]")), mock.patch.object(mc.subprocess,"run") as run:
            with self.assertRaisesRegex(RuntimeError,"rootless"):
                mc.remove_fs82_image(self.root)
            run.assert_not_called()

    def test_remove_fs82_checks_replacements_and_removes_only_pinned_ref(self):
        import sys
        from types import SimpleNamespace
        old="sha256:"+"a"*64
        fs7="sha256:10b6468cbd9f"+"b"*52
        r="sha256:"+"c"*64
        mapping={"fs7":fs7,"r":r,mc.FS82:old,old:old}
        def remove(command,**kwargs):
            self.assertEqual(command,["docker","image","rm","--no-prune",mc.FS82])
            mapping.pop(mc.FS82);mapping.pop(old)
        def capture(command,*args):
            if command[:3]==["docker","info","--format"]:
                return mock.Mock(returncode=0,stdout=str(self.root) if "DockerRootDir" in command[-1] else "name=rootless")
            if command[:3]==["docker","ps","-aq"]:
                return mock.Mock(returncode=0,stdout="")
            raise AssertionError(command)
        info={old:{"Id":old,"RepoTags":[],"RepoDigests":[mc.FS82],"RootFS":{"Layers":["old"]}},
              mc.ISOLATED_SUPER_ID:{"RootFS":{"Layers":["new"]}}}
        keep=self.root/"report.json";keep.write_text("unchanged")
        with mock.patch.dict(sys.modules,{"mri_pipeline":SimpleNamespace(FS_IMAGE="fs7",R_IMAGE="r")}), \
             mock.patch.object(mc.sr,"capture",side_effect=capture), \
             mock.patch.object(mc.sr,"local_image",side_effect=mapping.get), \
             mock.patch.object(mc,"isolated_super_id",return_value=mc.ISOLATED_SUPER_ID), \
             mock.patch.object(mc,"super_state",return_value=("DOWNLOADED","hash")), \
             mock.patch.object(mc,"inspect_image",side_effect=info.get), \
             mock.patch.object(mc,"require_idle"), mock.patch.object(mc,"check_offline") as smoke, \
             mock.patch.object(mc.subprocess,"run",side_effect=remove) as run, mock.patch("builtins.input",return_value="DELETE FS82"):
            mc.remove_fs82_image(self.root)
            self.assertEqual(smoke.call_count,8)
            run.assert_called_once()
            self.assertEqual(keep.read_text(),"unchanged")


if __name__ == "__main__":
    unittest.main()
