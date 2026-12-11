"""Synthetic command contract tests: no model, Docker or patient data."""
import csv
import importlib.util
import json
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

path = Path(__file__).resolve().parents[1] / "scripts" / "alternative_reconstruction.py"
spec = importlib.util.spec_from_file_location("alternative_reconstruction", path)
alt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(alt)


class AlternativeContract(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.study = self.root / "MRI" / "test"
        self.study.mkdir(parents=True)
        self.source = self.study / "original.nii.gz"
        self.source.write_bytes(b"original")
        self.license = self.root / "license.txt"
        self.license.write_text("test")
        self.geom = {"volumes": 1, "shape": [192,192,192], "voxel_mm": [1,1,1]}
        self.native = "pacni_test_1234567890"
        self.sr = SimpleNamespace(candidates=lambda study: [
            {"path": self.source, "label": "test scan", "nifti": self.geom}],
            file_hash=lambda path: "a"*64, nifti_info=lambda path: self.geom)
        self.pipeline = SimpleNamespace(ROOT=self.root, RESULTS=self.root / "results",
            FS_IMAGE="fs7", R_IMAGE="r-local", LICENSE=self.license,
            STATS=("aseg.stats","lh.aparc.stats","rh.aparc.stats"),
            PipelineError=RuntimeError, upscaler=lambda: self.sr,
            check_license=lambda: None, check_docker=lambda: None,
            subject_id=lambda study: self.native,
            write_json=lambda p, v: p.write_text(json.dumps(v),encoding="utf-8"),
            atomic_bytes=lambda p, v: p.write_bytes(v),
            read_score=lambda p, sid: float(next(csv.DictReader(p.open()))["pacni"]),
            reconstruction_progress=lambda folder: nullcontext())
        self.weights = self.root / "weights.pth"
        self.weights.write_bytes(b"fake")
        self.mc = SimpleNamespace(runtime_id=lambda: "fs82-id",
            probe_runtime=lambda image: (True,True), super_state=lambda root: ("downloaded","b"*64),
            cache_paths=lambda root: (self.weights,), FS82="pinned-fs82",
            docker_memory_gib=lambda: 32, sr=SimpleNamespace(local_image=lambda name: name+"-id"))
        self.commands = []

    def fake_run(self,args,log_dir,label):
        self.commands.append((label,args))
        mounts = {}
        for arg in args:
            if arg.startswith("type=bind,source="):
                src, dst = arg[len("type=bind,source="):].split(",target=",1)
                mounts[dst.split(",")[0]] = Path(src)
        if label == "SuperSynth":
            (mounts["/output"] / "SynthT1.mgz").write_bytes(b"x"*2048)
        elif label == "Convert-SuperSynth":
            (mounts["/generated"] / "T1.nii.gz").write_bytes(b"generated")
        elif label in ("FreeSurfer","Recon-all-clinical"):
            sid = args[args.index("-s" if label=="FreeSurfer" else "-subjid")+1]
            folder = mounts["/subjects"] / sid
            (folder/"scripts").mkdir(parents=True)
            (folder/"stats").mkdir()
            if label == "FreeSurfer":
                (folder/"scripts"/"recon-all.done").touch()
                names = self.pipeline.STATS
            else:
                (folder/"scripts"/"recon-all-clinical.log").write_text("All done!")
                names = self.pipeline.STATS[1:]  # upstream may omit aseg.stats
            for name in names:
                (folder/"stats"/name).write_text("# ColHeaders TEST\n"+"1\n"*40)
        elif label == "DunedinPACNI":
            sid = (mounts["/results"]/"sublist.csv").read_text().splitlines()[1]
            (mounts["/results"]/"one_df_pacni.csv").write_text("ID,pacni\n"+sid+",0.5\n")

    def exercise(self,method):
        console = SimpleNamespace(run_logged=self.fake_run,LoggedCommandError=RuntimeError)
        with mock.patch.object(alt,"module",side_effect=lambda n: {"model_center":self.mc,"console_output":console}[n]), \
             mock.patch("builtins.input",side_effect=["1","RUN"]):
            alt.run(self.study,method,self.pipeline)
        root = self.pipeline.RESULTS/self.native/"alternatives"/method
        run = next(root.glob("run-*"))
        return json.loads((run/"run.json").read_text())

    def test_super_synth_is_offline_and_keeps_source(self):
        meta = self.exercise("supersynth")
        self.assertEqual(meta["status"],"complete")
        self.assertEqual(meta["pacni"],0.5)
        self.assertEqual(self.source.read_bytes(),b"original")
        self.assertEqual([x[0] for x in self.commands],
                         ["SuperSynth","Convert-SuperSynth","FreeSurfer","DunedinPACNI"])
        for _,cmd in self.commands:
            self.assertIn("none",cmd)
            self.assertIn("never",cmd)
        self.assertTrue(any("target=/source.nii.gz,readonly" in x for x in self.commands[0][1]))

    def test_clinical_missing_stats_blocks_scoring_but_retains_reconstruction(self):
        meta = self.exercise("clinical")
        self.assertEqual(meta["status"],"pacni_blocked")
        self.assertEqual(meta["reason"],"Missing aseg.stats")
        self.assertTrue(meta["reconstruction_complete"])
        self.assertEqual([x[0] for x in self.commands],["Recon-all-clinical"])


if __name__ == "__main__":
    unittest.main()
