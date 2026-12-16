"""Synthetic-only tests of the mandatory paired FLAIR scoring gate."""
import io
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack, nullcontext
from pathlib import Path
from unittest import mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import cloud_server as server
import cloud_worker as worker

STUDY="a"*32
CATALOG="b"*32
PRIMARY="c"*32
FLAIR="d"*32
DATE="2020-01-01"
T1_ROW={"series_id":PRIMARY,"format":"nifti","count":1,"exam_date":DATE,
        "contrast":"T1","agent":"unknown","acquisition":"3D","shape":[160,160,160],
        "voxel_mm":[1,1,1],"thickness_mm":1,"quality":"native_candidate",
        "recommendation":"native","reason":"high_resolution","selectable":True,"size_bytes":4}
FLAIR_ROW=dict(T1_ROW,series_id=FLAIR,contrast="FLAIR",voxel_mm=[1,1,1.2],
               thickness_mm=1.2,quality="restoration_candidate",recommendation="supersynth",
               reason="resolution_or_contrast",size_bytes=5)
REQUEST={"study_id":STUDY,"catalog_id":CATALOG,"series_id":PRIMARY,"exam_date":DATE,
         "method":"native","contrast":"T1","format":"nifti","extension":".nii.gz",
         "count":1,"bytes":4,"confirm":True,"flair_refine":True,
         "flair":{"series_id":FLAIR,"format":"nifti","extension":".nii.gz",
                  "count":1,"bytes":5,"reuse_source":False}}


class FlairProtocolTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.store=server.Store(self.root)
        self.store.save_catalog({"schema":1,"study_id":STUDY,"catalog_id":CATALOG,
            "homogeneity":"single_study","series":[T1_ROW,FLAIR_ROW],"confirm":True})

    def create(self,request=REQUEST):
        with mock.patch.object(server.shutil,"disk_usage",return_value=mock.Mock(free=100*1024**3)):
            return self.store.create(request)

    def test_explicit_gate_and_catalog_identity(self):
        no_flair=dict(REQUEST);no_flair.pop("flair");no_flair.pop("flair_refine")
        self.assertIs(server.clean_request(no_flair)["flair_refine"],False)
        self.assertNotIn("retain_morphometry_stats",server.clean_request(no_flair))
        self.assertIs(server.clean_request(dict(no_flair,retain_morphometry_stats=True))["retain_morphometry_stats"],True)
        for invalid in ("true",1,None):
            with self.assertRaises(ValueError):server.clean_request(dict(no_flair,retain_morphometry_stats=invalid))
        with self.assertRaises(ValueError):server.clean_request(dict(REQUEST,retain_morphometry_stats=True))
        for changes in ({"flair_refine":False},{"flair_refine":"true"},{"method":"clinical"},
                        {"method":"clinical_fs74"},{"method":"supersynth","contrast":"FLAIR"},
                        {"flair":dict(REQUEST["flair"],series_id=PRIMARY)},
                        {"flair":dict(REQUEST["flair"],bytes=server.MAX_UPLOAD)},
                        {"flair":dict(REQUEST["flair"],count=server.MAX_FILES)}):
            with self.assertRaises(ValueError):
                server.clean_request(dict(REQUEST,**changes))
        for changes in ({"acquisition":"2D"},{"contrast":"T2"},{"synthetic":True},
                        {"exam_date":"2020-01-02"},{"voxel_mm":[1,1,5]},
                        {"selectable":False},{"size_bytes":6}):
            inventory=self.store.catalog(STUDY)
            inventory["series"][1].update(changes)
            with mock.patch.object(self.store,"catalog",return_value=inventory):
                with self.assertRaises(ValueError):self.create()
            self.assertIsNone(self.store.active)
        with self.assertRaises(ValueError):self.create(dict(REQUEST,series_id="e"*32))

    def test_independent_uploads_and_cleanup(self):
        j=self.create();id=j["id"];folder=self.store.job(id)
        self.store.upload(id,1,4,io.BytesIO(b"T1!!"))
        with self.assertRaises(ValueError):self.store.start(id)
        with self.assertRaises(ValueError):self.store.upload(id,2,5,io.BytesIO(b"FLAIR"),role="flair")
        with self.assertRaises(ValueError):self.store.upload(id,1,4,io.BytesIO(b"bad"),role="flair")
        self.store.upload(id,1,5,io.BytesIO(b"FLAIR"),role="flair")
        self.assertEqual((folder/"input/000001.nii.gz").read_bytes(),b"T1!!")
        self.assertEqual((folder/"flair/input/000001.nii.gz").read_bytes(),b"FLAIR")
        with self.assertRaises(ValueError):self.store.upload(id,1,5,io.BytesIO(b"FLAIR"),role="flair")
        with mock.patch.object(self.store,"launch"): meta=self.store.start(id)
        def complete(*args,**kwargs):
            server.write(folder/"report.json",{"id":id,"status":"pacni_blocked","method":"native",
                "study_id":STUDY,"exam_date":DATE,"finished_utc":server.now(),
                "score_protocol":"morphometry_only","flair_refinement":{"status":"unverified"}})
            return mock.Mock(returncode=0)
        with mock.patch.object(server.subprocess,"run",side_effect=complete),mock.patch.object(server,"no_active_job_container"):
            self.store.worker(folder,meta)
        self.assertFalse((folder/"flair").exists())
        self.assertFalse((folder/"input").exists())
        summary=self.store.list()["reports"][0]
        self.assertEqual(summary["score_protocol"],"morphometry_only")
        self.assertEqual(summary["flair_status"],"unverified")

    def test_reuse_verified_secondary_source(self):
        staging=self.root/"fixture";(staging/"input").mkdir(parents=True)
        (staging/"input/000001.nii.gz").write_bytes(b"FLAIR")
        part=server.clean_request(REQUEST)["flair"]
        self.store.sources.retain(staging,part)
        req=dict(REQUEST,flair=dict(REQUEST["flair"],reuse_source=True))
        j=self.create(req);id=j["id"]
        self.assertEqual(j["flair"]["received"],5)
        self.assertEqual(j["flair"]["files"],1)
        self.assertEqual((self.store.job(id)/"flair/input/000001.nii.gz").read_bytes(),b"FLAIR")
        self.store.delete(id,"DELETE")
        (self.store.sources.path(STUDY,CATALOG,FLAIR)/"000001.nii.gz").write_bytes(b"WRONG")
        with self.assertRaises(ValueError):self.create(req)
        self.assertIsNone(self.store.active)

    def test_saved_low_resolution_synthetic_admission_and_stats_only_score(self):
        import gzip
        inventory=self.store.catalog(STUDY)
        origin=inventory["series"][0]
        origin.update(acquisition="2D",voxel_mm=[.5,.5,6.5],thickness_mm=6.5,quality="restoration_candidate",recommendation="supersynth",reason="resolution_or_contrast")
        server.write(self.store.catalogs/(STUDY+".json"),inventory)
        pid="e"*32;folder=self.store.jobs/pid;folder.mkdir()
        data=gzip.compress(b"synthetic fixture")
        path=folder/"reconstruction.nii.gz";path.write_bytes(data)
        parent={"id":pid,"method":"clinical_fs74","study_id":STUDY,"exam_date":DATE,"status":"pacni_blocked",
                "source_inventory":{"catalog_id":CATALOG,"series":origin,"source":inventory["source"]},
                "reconstruction":{"available":True,"bytes":len(data),"sha256":server.digest(path)}}
        server.write(folder/"job.json",{"id":pid,"state":"pacni_blocked"})
        server.write(self.store.reports/(pid+".json"),parent)
        req=dict(REQUEST["flair"],confirm=True)
        with mock.patch.object(server.shutil,"disk_usage",return_value=mock.Mock(free=100*1024**3)):
            j=self.store.create_saved_refinement(pid,req)
        self.assertEqual(j["method"],"clinical_fs74")
        self.assertEqual(j["operation"],"flair_refine")
        self.assertTrue(j["defer_score"])
        self.assertEqual((self.store.job(j["id"])/"input/000001.nii.gz").read_bytes(),data)
        self.store.upload(j["id"],1,5,io.BytesIO(b"FLAIR"),role="flair")
        with mock.patch.object(self.store,"launch"):self.store.start(j["id"])
        self.store.active=None
        fid=j["id"];ff=self.store.job(fid);stats=ff/"fixture-stats";stats.mkdir()
        for name in server.followup.STATS:(stats/name).write_bytes(name.encode())
        manifest=server.followup.save_stats(stats,ff/"score-stats")
        report={"id":fid,"method":"clinical_fs74","study_id":STUDY,"exam_date":DATE,"operation":"flair_refine","structural_qc":"pass",
                "flair_refinement":{"status":"applied"},"score_stats":manifest,"status":"pacni_blocked","reconstruction_parent_id":pid}
        server.write(self.store.reports/(fid+".json"),report)
        meta=server.read(ff/"job.json");meta["state"]="pacni_blocked";server.write(ff/"job.json",meta)
        with mock.patch.object(self.store,"launch"):score=self.store.create_saved_score(fid,True)
        self.assertEqual(score["operation"],"pacni_score")
        self.assertFalse((self.store.job(score["id"])/"input").exists())
        self.assertEqual(path.read_bytes(),data)
        self.store.active=None
        (ff/"score-stats"/"aseg.stats").write_bytes(b"tampered")
        with self.assertRaises(ValueError):self.store.create_saved_score(fid,True)

    def test_staged_worker_runs_no_synthesis_and_score_runs_only_r(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);job=root/"refine";job.mkdir();shared=root/"shared";shared.mkdir()
            (shared/"license.txt").write_text("fixture")
            primary=job/"source.nii.gz";primary.write_bytes(b"synthetic T1")
            secondary=job/"flair.nii.gz";secondary.write_bytes(b"measured FLAIR")
            pid="f"*32;rid="e"*32
            parent={"id":pid,"method":"clinical_fs74","source_sha256":"a"*64,"weight_sha256":"b"*64,
                    "reconstruction":{"sha256":worker.sha(primary)},"source_geometry":{"voxel_mm":[.5,.5,6.5]}}
            server.write(job/"parent-report.json",parent)
            meta=dict(REQUEST,id=rid,method="clinical_fs74",started_utc=server.now(),operation="flair_refine",defer_score=True,
                      reconstruction_parent_id=pid,reconstruction_sha256=worker.sha(primary),flair=server.clean_request(REQUEST)["flair"])
            geom={"shape":[160,160,160],"voxel_mm":[1,1,1],"volumes":1}
            subject=job/"subjects"/("pacni_"+rid);calls=[];original_read=Path.read_text
            def read(p,*a,**kw):
                if str(p).replace("\\","/")=="/proc/meminfo":return "MemAvailable: 33554432 kB\n"
                return original_read(p,*a,**kw)
            def command(cmd,logs,label):
                calls.append((label,cmd))
                if label=="FreeSurfer":
                    self.output_fixture(subject,True)
                    (subject/"stats/aseg.stats").write_bytes(b"aseg")
                elif label=="DunedinPACNI":
                    out=logs.parent/"scoring"
                    (out/"result_df_pacni.csv").write_text("fixture")
                    (out/"features.csv").write_text("feature,group,unit,native,weight\nx,g,mm,2,1\n")
            with ExitStack() as stack:
                for obj,name,kwargs in [
                    (Path,"read_text",{"autospec":True,"side_effect":read}),
                    (worker.models.sr,"engine",{"return_value":"RUNNING"}),
                    (worker.models.sr,"capture",{"return_value":mock.Mock(returncode=0,stdout="name=rootless")}),
                    (worker.models.sr,"local_image",{"return_value":"image"}),
                    (worker.models,"docker_memory_gib",{"return_value":32}),
                    (worker.shutil,"disk_usage",{"return_value":mock.Mock(free=100*1024**3)}),
                    (worker,"input_image",{"side_effect":lambda p,*a:(secondary if p.name=="flair" else primary,geom)}),
                    (worker.sr,"nifti_info",{"return_value":geom}),
                    (worker.progress,"track",{"return_value":nullcontext()}),
                    (worker.console,"run_logged",{"side_effect":command}),
                    (worker,"metrics",{"return_value":{"stats_rows":{"aseg":40,"lh":34,"rh":34}}}),
                    (worker.pipeline,"read_score",{"return_value":1.05}),
                    (worker,"clinical_invocation",{"side_effect":AssertionError("Clinical synthesis must not run again")})]:
                    stack.enter_context(mock.patch.object(obj,name,**kwargs))
                report=worker.run(job,meta,shared)
                self.assertEqual([x[0] for x in calls],["FreeSurfer"])
                self.assertIn("-FLAIRpial",calls[0][1])
                self.assertEqual(report["reconstruction_parent_id"],pid)
                self.assertEqual(report["source_sha256"],"a"*64)
                self.assertEqual(report["morphometry_input_sha256"],worker.sha(primary))
                self.assertEqual(report["flair_refinement"]["status"],"applied")
                self.assertIsNone(report["pacni"])
                worker.followup.verify_stats(job/"score-stats",report["score_stats"])
                score_job=root/"score";score_job.mkdir()
                worker.followup.copy_stats(job/"score-stats",score_job/"score-input",report["score_stats"])
                server.write(score_job/"parent-report.json",report)
                calls.clear()
                (shared/"license.txt").unlink()
                result=worker.run(score_job,{"id":"d"*32,"method":"clinical_fs74","operation":"pacni_score","refinement_parent_id":rid,"started_utc":server.now()},shared)
                self.assertEqual([x[0] for x in calls],["DunedinPACNI"])
                self.assertEqual(result["pacni"],1.05)
                self.assertEqual(result["refinement_parent_id"],rid)
                self.assertEqual(result["reconstruction_parent_id"],pid)
                self.assertFalse((score_job/"input").exists())

    def test_clinical_in_reconstruction_batch_but_not_combined_flair(self):
        req=dict(REQUEST,method="synthsr",retain_reconstruction=True,batch_methods=[
            {"method":"synthsr","retain_reconstruction":True},{"method":"clinical_fs74","retain_reconstruction":True}])
        with self.assertRaisesRegex(ValueError,"separate FLAIR"):server.clean_request(req)
        req.pop("flair");req["flair_refine"]=False
        self.assertEqual(server.clean_request(req)["batch_methods"][1]["method"],"clinical_fs74")

    @staticmethod
    def output_fixture(folder,verified):
        files=["scripts/recon-all.done"]
        if verified:
            files.extend(["mri/orig/FLAIRraw.mgz","mri/FLAIR.mgz","mri/transforms/FLAIRraw.lta"])
            for h in ("lh","rh"):
                files.extend([f"surf/{h}.pial.T1",f"surf/{h}.pial.FLAIR",f"surf/{h}.thickness",f"stats/{h}.aparc.stats"])
        for name in files:
            p=folder/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(b"fixture")
        if verified:
            for h in ("lh","rh"):
                # Portable same-file fixture, equivalent to vendor's relative link.
                os.link(folder/"surf"/f"{h}.pial.FLAIR",folder/"surf"/f"{h}.pial")

    def test_actual_worker_refuses_scoring_without_confirmed_refinement(self):
        for refine,verified,retain_stats,stats_available in ((False,False,False,False),(False,False,True,True),(False,False,True,False),(True,False,False,False),(True,True,False,False)):
            with self.subTest(refine=refine,verified=verified,retain_stats=retain_stats,stats_available=stats_available),tempfile.TemporaryDirectory() as tmp:
                job=Path(tmp)/"job";job.mkdir()
                shared=Path(tmp)/"shared";shared.mkdir();(shared/"license.txt").write_text("fixture")
                primary=job/"source.nii.gz";primary.write_bytes(b"primary")
                secondary=job/"flair.nii.gz";secondary.write_bytes(b"secondary")
                meta=dict(REQUEST,id="e"*32,started_utc=server.now(),flair_refine=refine,retain_morphometry_stats=retain_stats)
                if refine:meta["flair"]=server.clean_request(REQUEST)["flair"]
                else:meta.pop("flair",None)
                geom={"shape":[160,160,160],"voxel_mm":[1,1,1],"volumes":1}
                folder=job/"subjects"/("pacni_"+meta["id"]);calls=[]
                original_read=Path.read_text
                def read(p,*a,**kw):
                    if str(p).replace("\\","/")=="/proc/meminfo":return "MemAvailable: 33554432 kB\n"
                    return original_read(p,*a,**kw)
                def command(cmd,logs,label):
                    calls.append((label,cmd))
                    if label=="FreeSurfer":
                        self.output_fixture(folder,verified)
                        if stats_available:
                            (folder/"stats").mkdir(exist_ok=True)
                            for name in worker.followup.STATS:(folder/"stats"/name).write_bytes(name.encode())
                    elif label=="DunedinPACNI":
                        (job/"scoring/result_df_pacni.csv").write_text("fixture")
                        (job/"scoring/features.csv").write_text("feature,group,unit,native,weight\nx,g,mm,2,1\n")
                with ExitStack() as stack:
                    for obj,name,kwargs in [
                        (Path,"read_text",{"autospec":True,"side_effect":read}),
                        (worker.models.sr,"engine",{"return_value":"RUNNING"}),
                        (worker.models.sr,"capture",{"return_value":mock.Mock(returncode=0,stdout="name=rootless")}),
                        (worker.models.sr,"local_image",{"return_value":"image"}),
                        (worker.models,"docker_memory_gib",{"return_value":32}),
                        (worker.shutil,"disk_usage",{"return_value":mock.Mock(free=100*1024**3)}),
                        (worker,"input_image",{"side_effect":lambda p,*a: (secondary if p.name=="flair" else primary,geom)}),
                        (worker.progress,"track",{"return_value":nullcontext()}),
                        (worker.cloud_progress,"mark",{}),
                        (worker.console,"run_logged",{"side_effect":command}),
                        (worker,"metrics",{"return_value":{"stats_rows":{"aseg":40,"lh":34,"rh":34}}}),
                        (worker.pipeline,"read_score",{"return_value":1.05})]:
                        stack.enter_context(mock.patch.object(obj,name,**kwargs))
                    report=worker.run(job,meta,shared)
                fs=calls[0][1]
                self.assertEqual("-FLAIRpial" in fs,refine)
                if refine:
                    self.assertEqual(fs[fs.index("-FLAIR"):fs.index("-FLAIR")+3],["-FLAIR","/flair.nii.gz","-FLAIRpial"])
                    self.assertTrue(any("target=/flair.nii.gz,readonly" in x for x in fs))
                self.assertEqual(any(label=="DunedinPACNI" for label,_ in calls),verified)
                self.assertEqual(report["structural_qc"],"pass")
                self.assertEqual(report["pacni"],1.05 if verified else None)
                self.assertEqual(report["flair_refinement"]["status"],"applied" if verified else "unverified" if refine else "not_requested")
                if verified:
                    self.assertEqual(report["score_protocol"],"flair_refined_measured_t1")
                    self.assertTrue(worker.flair_evidence(folder))
                    (folder/"surf/lh.pial").unlink()
                    (folder/"surf/lh.pial").write_bytes(b"unrefined")
                    self.assertFalse(worker.flair_evidence(folder))
                else:
                    self.assertEqual(report["score_protocol"],"morphometry_only")
                    if retain_stats and stats_available:
                        self.assertEqual(report["morphometry_stats_status"],"retained")
                        worker.followup.verify_stats(job/"morphometry-stats",report["morphometry_stats"])
                    elif retain_stats:
                        self.assertEqual(report["morphometry_stats_status"],"retention_failed")
                        self.assertFalse((job/"morphometry-stats").exists())
                    else:self.assertNotIn("morphometry_stats_status",report)
                    self.assertNotIn("score_stats",report)


if __name__=="__main__":
    unittest.main()
