"""Synthetic-only tests for durable sequential Brain Lab experiments."""
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import cloud_server as server
from test_flair_protocol import REQUEST, T1_ROW, FLAIR_ROW, STUDY, CATALOG, DATE


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.store=server.Store(self.root)
        self.store.save_catalog({"schema":1,"study_id":STUDY,"catalog_id":CATALOG,
            "homogeneity":"single_study","series":[T1_ROW,FLAIR_ROW],"confirm":True})
        self.request=dict(REQUEST,batch_methods=[
            {"method":"native","retain_reconstruction":False},
            {"method":"synthsr","retain_reconstruction":True},
            {"method":"supersynth_isolated","retain_reconstruction":False}])
        self.disk=mock.patch.object(server.shutil,"disk_usage",return_value=mock.Mock(free=100*1024**3))
        self.disk.start();self.addCleanup(self.disk.stop)

    def prepare(self):
        j=self.store.create(self.request);id=j["id"]
        self.store.upload(id,1,4,io.BytesIO(b"T1!!"))
        self.store.upload(id,1,5,io.BytesIO(b"FLAIR"),role="flair")
        with mock.patch.object(self.store,"launch") as launch:
            meta=self.store.start(id)
            launch.assert_called_once()
        return meta

    def finish(self,meta,failed=False,orphan=False):
        folder=self.store.job(meta["id"])
        def command(cmd,*args,**kwargs):
            if cmd[0]=="docker":
                return mock.Mock(returncode=0,stdout="container" if orphan else "")
            if failed:return mock.Mock(returncode=1)
            server.write(folder/"report.json",{"id":meta["id"],"method":meta["method"],
                "study_id":STUDY,"exam_date":DATE,"finished_utc":server.now(),
                "status":"pacni_blocked","flair_refinement":{"status":"unverified"}})
            if meta["retain_reconstruction"]:
                (folder/"generated").mkdir()
                (folder/"generated/T1.nii.gz").write_bytes(b"synthetic fixture")
            return mock.Mock(returncode=0)
        with mock.patch.object(server.subprocess,"run",side_effect=command),\
             mock.patch.object(server,"no_active_job_container"),\
             mock.patch.object(self.store,"retain_reconstruction",return_value={"available":False}),\
             mock.patch.object(self.store,"launch") as launch:
            self.store.worker(folder,meta)
            return launch.call_args.args[1] if launch.called else None

    def test_operator_confirmed_source_binding_survives_queue_and_retention(self):
        binding="operator_confirmed_map"
        self.request.update(identity_binding=binding,retain_source=True)
        self.request["flair"]={**self.request["flair"],"identity_binding":binding}
        for invalid in ("verified",True,None):
            with self.assertRaises(ValueError):server.clean_request(dict(self.request,identity_binding=invalid))
        with self.assertRaises(ValueError):server.clean_request(dict(self.request,retain_source=False,reuse_source=True))
        parent=self.prepare()
        self.assertEqual(parent["identity_binding"],binding)
        self.assertEqual(parent["flair"]["identity_binding"],binding)
        self.assertTrue(all(j["identity_binding"]==binding and j["flair"]["identity_binding"]==binding for j in self.store.queued()))
        source=self.store.sources.summary(STUDY,CATALOG,T1_ROW["series_id"])
        self.assertEqual(source["identity_binding"],binding)
        dest=self.root/"reuse-fixture";(dest/"input").mkdir(parents=True)
        meta={k:source[k] for k in ("study_id","catalog_id","series_id","format","extension","count","bytes")}
        self.store.sources.reuse(dest,meta)
        self.assertEqual(meta["identity_binding"],binding)
        self.assertEqual((dest/"input"/("000001"+source["extension"])).read_bytes(),b"T1!!")

    def test_batch_copies_and_sequential_handoff(self):
        parent=self.prepare();id=parent["id"]
        children=self.store.queued()
        self.assertEqual([j["method"] for j in children],["synthsr","supersynth_isolated"])
        self.assertEqual([j["batch_index"] for j in children],[2,3])
        self.assertEqual(parent["batch_children"],[j["id"] for j in children])
        self.assertTrue(parent["batch_ready"])
        for j in children:
            p=self.store.job(j["id"])
            self.assertEqual((p/"input/000001.nii.gz").read_bytes(),b"T1!!")
            self.assertEqual((p/"flair/input/000001.nii.gz").read_bytes(),b"FLAIR")
            self.assertFalse(j.get("retain_source"))
        self.assertEqual(self.store.active,id)
        with self.assertRaises(ValueError):self.store.create(self.request)
        with self.assertRaises(ValueError):self.store.resume_queue(True)
        with self.assertRaises(ValueError):self.store.delete(id,"DELETE")
        next_meta=self.finish(parent)
        self.assertEqual(next_meta["id"],children[0]["id"])
        self.assertFalse((self.store.job(id)/"input").exists())
        self.assertEqual(self.store.active,next_meta["id"])
        with self.assertRaises(ValueError):self.store.delete(id,"DELETE")
        final=self.finish(next_meta)
        self.assertEqual(final["id"],children[1]["id"])
        self.assertIsNone(self.finish(final))
        self.assertIsNone(self.store.active)
        self.assertEqual(self.store.queued(),[])
        reports=self.store.list()["reports"]
        self.assertEqual(sorted(r["batch_index"] for r in reports),[1,2,3])
        self.assertTrue(all(r["batch_id"]==id for r in reports))

    def test_failed_or_orphaned_job_pauses_and_explicit_resume(self):
        parent=self.prepare()
        self.assertIsNone(self.finish(parent,failed=True))
        self.assertIsNone(self.store.active)
        self.assertEqual(len(self.store.queued()),2)
        with self.assertRaises(ValueError):self.store.create(self.request)
        with self.assertRaises(ValueError):self.store.resume_queue(False)
        with mock.patch.object(server.subprocess,"run",return_value=mock.Mock(returncode=0,stdout="running")):
            with self.assertRaises(ValueError):self.store.resume_queue(True)
        restarted=server.Store(self.root)
        self.assertIsNone(restarted.active)
        self.assertFalse(restarted.interrupted)
        with mock.patch.object(server.subprocess,"run",return_value=mock.Mock(returncode=0,stdout="")),\
             mock.patch.object(restarted,"launch") as launch:
            j=restarted.resume_queue(True);launch.assert_called_once()
        self.assertEqual(j["batch_index"],2)
        self.assertEqual(restarted.active,j["id"])

    def test_changed_queued_input_blocks_launch(self):
        parent=self.prepare()
        child=self.store.queued()[0]
        self.assertIsNone(self.finish(parent,failed=True))
        (self.store.job(child["id"])/"flair/input/000001.nii.gz").write_bytes(b"WRONG")
        with mock.patch.object(server.subprocess,"run",return_value=mock.Mock(returncode=0,stdout="")), \
             mock.patch.object(self.store,"launch") as launch:
            with self.assertRaisesRegex(ValueError,"digest mismatch"):
                self.store.resume_queue(True)
            launch.assert_not_called()
        self.assertEqual(len(self.store.queued()),2)
        self.assertIsNone(self.store.active)

    def test_incomplete_admission_cannot_run(self):
        parent=self.prepare()
        # Simulate crash before the durable admission marker.
        p=self.store.job(parent["id"])/"job.json"
        m=server.read(p);m.update(state="uploading",batch_ready=False);server.write(p,m)
        restarted=server.Store(self.root)
        self.assertIsNone(restarted.active)
        with self.assertRaises(ValueError):restarted.resume_queue(True)
        with self.assertRaises(ValueError):restarted.delete(parent["id"],"DELETE")
        for child in restarted.queued():restarted.delete(child["id"],"DELETE")
        restarted.delete(parent["id"],"DELETE")
        self.assertEqual(restarted.queued(),[])

    def test_admission_rejects_bad_method_duplicate_and_low_resolution(self):
        for bad in ([{"method":"native","retain_reconstruction":False}]*2,
                    [{"method":"native","retain_reconstruction":False},{"method":"supersynth","retain_reconstruction":True}],
                    [{"method":"synthsr","retain_reconstruction":True},{"method":"native","retain_reconstruction":False}]):
            with self.assertRaises(ValueError):self.store.create(dict(self.request,batch_methods=bad))
        inventory=self.store.catalog(STUDY)
        inventory["series"][0].update(acquisition="2D",voxel_mm=[1,1,6])
        with mock.patch.object(self.store,"catalog",return_value=inventory):
            with self.assertRaises(ValueError):self.store.create(self.request)
        self.assertIsNone(self.store.active)

    def test_flair_and_t2_batch_preserves_measured_contrast(self):
        plan=[{"method":"clinical_fs74","retain_reconstruction":True},{"method":"synthsr","retain_reconstruction":True},{"method":"supersynth_isolated","retain_reconstruction":True}]
        for contrast in ("FLAIR","T2"):
            with self.subTest(contrast=contrast):
                row=dict(FLAIR_ROW,contrast=contrast,acquisition="2D",voxel_mm=[.5,.5,6.5],thickness_mm=5)
                req=dict(REQUEST,method="clinical_fs74",contrast=contrast,series_id=row["series_id"],count=row["count"],bytes=5,retain_reconstruction=True,batch_methods=plan,flair_refine=False)
                req.pop("flair",None)
                with mock.patch.object(self.store,"catalog",return_value={"catalog_id":CATALOG,"source":"fixture","homogeneity":"single_study","series":[row]}):
                    for invalid in (dict(req,contrast="T1"),dict(req,batch_methods=[*plan[:2],{"method":"native","retain_reconstruction":False}])):
                        with self.assertRaises(ValueError):self.store.create(invalid)
                    job=self.store.create(req)
                    self.store.upload(job["id"],1,5,io.BytesIO(b"FLAIR"))
                    with mock.patch.object(self.store,"launch"):self.store.start(job["id"])
                    children=self.store.queued()
                    self.assertEqual(len(children),2)
                    self.assertTrue(all(j["contrast"]==contrast for j in children))
                    self.assertTrue(all(not j["flair_refine"] for j in children))
                    # Finish each isolated test with a fresh store, not destructive production operations.
                self.temp2=tempfile.TemporaryDirectory();self.addCleanup(self.temp2.cleanup)
                self.store=server.Store(Path(self.temp2.name))

    def test_exp4_retention_with_clinical_last(self):
        row=dict(FLAIR_ROW,acquisition="2D",voxel_mm=[.5,.5,6.5],thickness_mm=5)
        plan=[{"method":m,"retain_reconstruction":True} for m in ("supersynth_isolated","synthsr","clinical_fs74")]
        req=dict(REQUEST,method=plan[0]["method"],contrast="FLAIR",series_id=row["series_id"],bytes=5,
                 retain_reconstruction=True,batch_methods=plan,flair_refine=False,
                 retain_morphometry_stats=True,retain_clinical_work=True)
        req.pop("flair")
        with mock.patch.object(self.store,"catalog",return_value={"catalog_id":CATALOG,"source":"fixture","homogeneity":"single_study","series":[row]}):
            j=self.store.create(req)
            self.store.upload(j["id"],1,5,io.BytesIO(b"FLAIR"))
            with mock.patch.object(self.store,"launch"):parent=self.store.start(j["id"])
        self.assertTrue(parent["retain_morphometry_stats"])
        children=self.store.queued()
        self.assertEqual([x["method"] for x in children],["synthsr","clinical_fs74"])
        self.assertTrue(all(x["retain_morphometry_stats"] for x in children))
        self.assertFalse(children[0].get("retain_clinical_work"))
        self.assertTrue(children[1]["retain_clinical_work"])
        self.assertTrue(all((self.store.job(x["id"])/"input/000001.nii.gz").read_bytes()==b"FLAIR" for x in children))

    def test_staging_failure_rolls_back_all_children(self):
        j=self.store.create(self.request);id=j["id"]
        self.store.upload(id,1,4,io.BytesIO(b"T1!!"))
        self.store.upload(id,1,5,io.BytesIO(b"FLAIR"),role="flair")
        with mock.patch.object(server.shutil,"copyfile",side_effect=OSError("disk")):
            with self.assertRaises(OSError):self.store.start(id)
        self.assertEqual([p.name for p in self.store.jobs.iterdir()],[id])
        self.assertEqual(server.read(self.store.job(id)/"job.json")["state"],"uploading")
        self.assertEqual(self.store.active,id)
        self.assertEqual(self.store.queued(),[])


if __name__=="__main__":
    unittest.main()
