"""Synthetic tests only: no vendor source, model weights, or medical data."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import clinical_fs74 as adapter
import cloud_worker as worker
import cloud_server as server
import cloud_progress


def fixture():
    text="#! /bin/tcsh -f\n"
    text += ("set atlas=/usr/local/freesurfer/dev/average/colortable_BA.txt\n"*6)
    for hemi in ("lh","rh"):
        text += ('set cmd="mris_place_surface --thickness ../surf/{0}.white '
                 '../surf/{0}.pial 20 5 ../surf/{0}.thickness --threads $THREADS"\n'
                 '$cmd |& tee -a $LogFile\n').format(hemi)*2
    text += 'set cmd="mris_place_surface --rh"\n$cmd |& tee -a $LogFile\n\n$cmd |& tee -a $LogFile\nset cmd="mri_label2label --label-cortex x"\n$cmd |& tee -a $LogFile\n'
    return text


class ClinicalEXP2Tests(unittest.TestCase):
    def test_patch_both_hemispheres_and_atlas_paths(self):
        patched=adapter.adapt_script(fixture())
        self.assertIn("set anyerror",patched)
        self.assertNotIn("/usr/local/freesurfer/dev/average/",patched)
        self.assertEqual(patched.count("$FREESURFER_HOME/average/"),6)
        for hemi in ("lh","rh"):
            self.assertEqual(patched.count("../surf/"+hemi+".thickness"),1)
        self.assertEqual(patched.count("$cmd |& tee -a $LogFile\nif ($status) exit 1"),4)
        with self.assertRaises(RuntimeError):
            adapter.adapt_script(fixture().replace("colortable_BA.txt","colortable_BA.txt",1).replace("/usr/local/freesurfer/dev/average/","/other/",1))
        with self.assertRaises(RuntimeError):
            adapter.adapt_script(fixture().replace("../surf/rh.thickness","../surf/lh.thickness"))

    def test_required_outputs_and_native_statistics(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for name in adapter.REQUIRED:
                p=root/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(b"fixture")
            adapter.require_files(root,adapter.REQUIRED)
            (root/"mri/aseg.mgz").unlink()
            with self.assertRaises(RuntimeError):
                adapter.require_files(root,adapter.REQUIRED)
        args=adapter.segstats_args(Path("/usr/local/freesurfer"),"pacni_test")
        self.assertEqual(args[:5],["mri_segstats","--seg","mri/aseg.mgz","--sum","stats/aseg.stats"])
        for flag in ("--pv","--brainmask","--etiv","--surf-wm-vol","--surf-ctx-vol","--euler","--supratent"):
            self.assertIn(flag,args)

    def test_segstats_atomic_and_no_overwrite(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for name in adapter.REQUIRED:
                p=root/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(b"fixture")
            temporary=root/"stats/aseg.pacni-tmp.stats"
            target=root/"stats/aseg.stats"
            def fail(args,**kw):
                temporary.write_bytes(b"partial")
                raise subprocess.CalledProcessError(1,args)
            with mock.patch.object(adapter.subprocess,"run",side_effect=fail):
                with self.assertRaises(subprocess.CalledProcessError):
                    adapter.complete_aseg_stats(root,root,"pacni_test")
            self.assertFalse(target.exists());self.assertFalse(temporary.exists())
            def success(args,**kw):
                self.assertEqual(args[4],"stats/aseg.pacni-tmp.stats")
                self.assertEqual(kw["cwd"],str(root))
                temporary.write_bytes(b"measured stats")
            with mock.patch.object(adapter.subprocess,"run",side_effect=success) as run:
                adapter.complete_aseg_stats(root,root,"pacni_test")
                with self.assertRaises(RuntimeError):
                    adapter.complete_aseg_stats(root,root,"pacni_test")
                run.assert_called_once()
            self.assertEqual(target.read_bytes(),b"measured stats")
            self.assertFalse(temporary.exists())

    def test_exp2_dispatch_no_fs82_and_control_unchanged(self):
        image="sha256:10b6468cbd9f"+"a"*52
        with mock.patch.object(worker.models,"runtime_id",side_effect=AssertionError("FS82 forbidden")), \
             mock.patch.object(worker.models,"probe_runtime",side_effect=AssertionError("FS82 forbidden")):
            selected,args,entry=worker.clinical_invocation("clinical_fs74",image,"/source.nii.gz","pacni_test","8")
            self.assertEqual((selected,entry),(image,"fspython"))
            self.assertEqual(args,["/pacni-clinical.py","/source.nii.gz","pacni_test","8","/subjects"])
            for bad in (None,"sha256:"+"b"*64,"sha256:10b6468cbd9f"):
                with self.assertRaises(RuntimeError):
                    worker.clinical_invocation("clinical_fs74",bad,"/source.nii.gz","pacni_test","8")
        with mock.patch.object(worker.models,"runtime_id",return_value="control"), \
             mock.patch.object(worker.models,"probe_runtime",return_value=(True,True)):
            selected,args,entry=worker.clinical_invocation("clinical",None,"/source.nii.gz","pacni_test","8")
            self.assertEqual((selected,entry),("control",None))
            self.assertEqual(args,["recon-all-clinical.sh","-i","/source.nii.gz","-subjid","pacni_test","-threads","8","-sdir","/subjects"])

    def test_export_clinical_only_final_volume(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)/"subject";mri=folder/"mri";mri.mkdir(parents=True)
            generated=Path(tmp)/"generated";generated.mkdir()
            (mri/"native.mgz").write_bytes(b"native");(mri/"synthSR.raw.mgz").write_bytes(b"raw")
            execute=mock.Mock();mount=mock.Mock(side_effect=lambda p,t,ro=True:(p,t,ro))
            with self.assertRaises(ValueError):
                worker.export_clinical_volume(folder,generated,"image",execute,mount,"license")
            execute.assert_not_called()
            final=mri/"synthSR.mgz";final.write_bytes(b"derived")
            geometry={"volumes":1,"shape":[160,160,160],"voxel_mm":[1,1,1]}
            with mock.patch.object(worker.sr,"nifti_info",return_value=geometry):
                self.assertEqual(worker.export_clinical_volume(folder,generated,"image",execute,mount,"license"),geometry)
            execute.assert_called_once_with("image",["mri_convert","/clinical.mgz","/output/T1.nii.gz"],[(final,"/clinical.mgz",True),(generated,"/output",False),"license"],"Convert-Clinical")
            with mock.patch.object(worker.sr,"nifti_info",return_value=dict(geometry,volumes=4)):
                with self.assertRaises(ValueError):
                    worker.export_clinical_volume(folder,generated,"image",execute,mount,"license")

    def test_api_and_report_type(self):
        req={"study_id":"a"*32,"exam_date":"2020-01-01","method":"clinical_fs74",
             "contrast":"T1","format":"nifti","extension":".nii.gz","count":1,"bytes":4,"confirm":True}
        self.assertEqual(server.clean_request(req)["method"],"clinical_fs74")
        self.assertEqual(server.report_type(req),"brain_age")
        self.assertEqual(cloud_progress.stages("clinical_fs74"),cloud_progress.stages("clinical"))
        self.assertTrue(server.clean_request(dict(req,retain_reconstruction=True))["retain_reconstruction"])
        self.assertTrue(server.clean_request(dict(req,retain_clinical_work=True))["retain_clinical_work"])
        with self.assertRaises(ValueError):
            server.clean_request(dict(req,method="native",retain_clinical_work=True))
        with self.assertRaises(ValueError):
            server.clean_request(dict(req,retain_clinical_work="true"))
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);cloud_progress.mark(p,"clinical_fs74","morphometry")
            self.assertEqual(cloud_progress.snapshot(p,req)["stage"],"morphometry")


if __name__=="__main__":
    unittest.main()
