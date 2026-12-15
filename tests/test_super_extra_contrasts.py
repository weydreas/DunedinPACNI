"""Synthetic fixtures only: additional SuperSynth outputs never become measured FLAIR."""
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import cloud_worker as worker
import cloud_server as server

class SuperExtraContrasts(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.geometry={"shape":[160,160,160],"voxel_mm":[1,1,1],"volumes":1}

    def test_only_real_allowlisted_outputs(self):
        (self.root/"SynthT2.mgz").write_bytes(b"fixture T2")
        (self.root/"SynthFLAIR.mgz").write_bytes(b"fixture FLAIR")
        calls=[]
        def execute(image,args,mounts,label):
            calls.append(args)
            (self.root/Path(args[-1]).name).write_bytes(b"fixture nifti")
        with mock.patch.object(worker.sr,"nifti_info",return_value=self.geometry):
            result=worker.convert_super_extras(self.root,"fs",execute,lambda *a:[],[])
        self.assertEqual([x[-1] for x in calls],["/output/T2.nii.gz","/output/FLAIR.nii.gz"])
        self.assertTrue(all(x["status"]=="validated" for x in result.values()))
        (self.root/"SynthFlair.mgz").write_bytes(b"ambiguous")
        calls.clear()
        result=worker.convert_super_extras(self.root,"fs",execute,lambda *a:[],[])
        self.assertEqual(result["T2"]["status"],"unexpected_output")
        distinct=sum(p.name in {"SynthFLAIR.mgz","SynthFlair.mgz"} for p in self.root.iterdir())
        self.assertEqual(result["FLAIR"]["status"],"missing_or_ambiguous" if distinct==2 else "unexpected_output")
        self.assertEqual(calls,[])

    def test_absence_and_failed_geometry_not_published(self):
        (self.root/"SynthT2.mgz").write_bytes(b"fixture T2")
        def execute(image,args,mounts,label):
            (self.root/Path(args[-1]).name).write_bytes(b"fixture nifti")
        with mock.patch.object(worker.sr,"nifti_info",return_value={**self.geometry,"voxel_mm":[1,1,5]}):
            result=worker.convert_super_extras(self.root,"fs",execute,lambda *a:[],[])
        self.assertEqual(result["T2"]["status"],"conversion_failed")
        self.assertEqual(result["FLAIR"]["status"],"missing_or_ambiguous")
        self.assertFalse((self.root/"T2.nii.gz").exists())

    def test_retention_and_deletion_are_independent(self):
        store=server.Store(self.root)
        job_id="a"*32
        folder=store.jobs/job_id
        folder.mkdir()
        (folder/"generated").mkdir()
        meta={"id":job_id,"method":"supersynth_isolated","state":"pacni_blocked"}
        server.write(folder/"job.json",meta)
        for contrast in ("T1","T2","FLAIR"):
            (folder/"generated"/(contrast+".nii.gz")).write_bytes(b"\x1f\x8b"+contrast.encode())
        with mock.patch.object(server,"no_active_job_container"):
            t1=store.retain_reconstruction(folder,meta)
            t2=store.retain_reconstruction(folder,meta,"T2")
            flair=store.retain_reconstruction(folder,meta,"FLAIR")
            with self.assertRaises(ValueError):store.retain_reconstruction(folder,meta,"../T1")
        report={"id":job_id,"study_id":"b"*32,"method":meta["method"],"status":"pacni_blocked","reconstruction":t1,
                "additional_reconstructions":{"T2":{**t2,"geometry":self.geometry},"FLAIR":{**flair,"geometry":self.geometry}}}
        server.write(store.reports/(job_id+".json"),report)
        for contrast,info in (("T1",t1),("T2",t2),("FLAIR",flair)):
            handle,descriptor=store.open_reconstruction(job_id,contrast)
            with handle:self.assertEqual(hashlib.sha256(handle.read()).hexdigest(),info["sha256"])
            self.assertEqual(descriptor["filename"],info["filename"])
        store.delete_reconstruction(job_id,"DELETE","T2")
        with self.assertRaises(ValueError):store.open_reconstruction(job_id,"T2")
        handle,_=store.open_reconstruction(job_id,"FLAIR");handle.close()
        handle,_=store.open_reconstruction(job_id);handle.close()
        store.delete_reconstruction(job_id,"DELETE")
        summary=store.list()["reports"][0]
        self.assertNotIn("reconstruction",summary)
        self.assertIn("FLAIR",summary["additional_reconstructions"])
        self.assertEqual(store.report(job_id)["additional_reconstructions"]["T2"]["sha256"],t2["sha256"])
