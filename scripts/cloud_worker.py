"""Offline, single-job MRI computation. Data paths are external to Git."""
import csv
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path
from datetime import datetime, timezone

import model_center as models
import synthsr_upscale as sr
import freesurfer_progress as progress
import mri_pipeline as pipeline
import console_output as console
import cloud_progress
import cloud_followup as followup

CODE = Path(__file__).resolve().parents[1]
SUPER_METHODS = ("supersynth", "supersynth_isolated")
SYNTHETIC_METHODS = (*SUPER_METHODS, "synthsr")
CLINICAL_METHODS = ("clinical", "clinical_fs74")
METHODS = ("native", *SYNTHETIC_METHODS, *CLINICAL_METHODS)
STATS = ("aseg.stats", "lh.aparc.stats", "rh.aparc.stats")


def now():
    return datetime.now(timezone.utc).isoformat()


def sha(path):
    return sr.file_hash(path)


def read_stats(path):
    measures, rows, columns = {}, [], None
    if not path.is_file():
        return measures, rows
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("# Measure "):
            parts = [x.strip() for x in line[10:].split(",")]
            if len(parts) == 5:
                try:
                    v = float(parts[3])
                    if math.isfinite(v):
                        measures[parts[1]] = v
                except ValueError:
                    pass
        elif line.startswith("# ColHeaders"):
            columns = line.split()[2:]
        elif line.strip() and not line.startswith("#") and columns:
            cells = line.split()
            if len(cells) == len(columns):
                rows.append(dict(zip(columns, cells)))
    return measures, rows


def metrics(folder):
    """Absolute regional features plus global measures; missing stays null."""
    aseg, rows = read_stats(folder / "aseg.stats")
    left, lh = read_stats(folder / "lh.aparc.stats")
    right, rh = read_stats(folder / "rh.aparc.stats")
    def finite(x):
        try:
            v = float(x)
            return v if math.isfinite(v) else None
        except (ValueError, TypeError):
            return None
    def add(*values):
        return sum(values) if all(v is not None for v in values) else None
    vol = {r["StructName"]: finite(r.get("Volume_mm3")) for r in rows if "StructName" in r}
    cortex = []
    for side, data in (("left", lh), ("right", rh)):
        for row in data:
            cortex.append({"region": row["StructName"], "hemisphere": side,
                           "thickness_mm": finite(row.get("ThickAvg")),
                           "area_mm2": finite(row.get("SurfArea")),
                           "gray_mm3": finite(row.get("GrayVol"))})
    a, b = left.get("MeanThickness"), right.get("MeanThickness")
    global_values = {
        "mean_cortical_thickness_mm": (a+b)/2 if a is not None and b is not None else None,
        "cortical_area_mm2": add(left.get("WhiteSurfArea"), right.get("WhiteSurfArea")),
        "cortical_gray_mm3": aseg.get("CortexVol"),
        "cerebral_white_mm3": aseg.get("CerebralWhiteMatterVol"),
        "subcortical_gray_mm3": aseg.get("SubCortGrayVol"),
        "total_gray_mm3": aseg.get("TotalGrayVol"),
        "etiv_mm3": aseg.get("eTIV"),
        "surface_holes": aseg.get("SurfaceHoles"),
        "mask_mm3": aseg.get("MaskVol"),
        "hippocampi_mm3": add(vol.get("Left-Hippocampus"),vol.get("Right-Hippocampus")),
        "lateral_ventricles_mm3": add(vol.get("Left-Lateral-Ventricle"),vol.get("Right-Lateral-Ventricle")),
        "caudate_mm3": add(vol.get("Left-Caudate"),vol.get("Right-Caudate")),
        "putamen_mm3": add(vol.get("Left-Putamen"),vol.get("Right-Putamen")),
    }
    if global_values["mask_mm3"] is not None and global_values["etiv_mm3"]:
        global_values["mask_to_etiv"] = global_values["mask_mm3"]/global_values["etiv_mm3"]
    return {"global":global_values,"cortex":cortex,"aseg_mm3":vol,
            "stats_rows":{"aseg":len(rows),"lh":len(lh),"rh":len(rh)},
            "thickness_definition":"Arithmetic mean of the two hemisphere MeanThickness values"}


def compare(reference, variant):
    """Only matched study/date and identical no-GWR model coefficients."""
    if (reference["method"] != "native" or
        reference["study_id"] != variant["study_id"] or
        reference["exam_date"] != variant["exam_date"]):
        raise ValueError("Reference must be native, same study and exam date")
    out = {"reference_id":reference["id"], "global_deltas":{}, "contributions":None,
           "note":"Technical comparison, not clinical validation; source contrast, acquisition and reconstruction versions may differ.",
           "same_freesurfer_image":reference.get("freesurfer_image_id")==variant.get("freesurfer_image_id")}
    for key, v in variant["morphometry"]["global"].items():
        a = reference["morphometry"]["global"].get(key)
        if a is not None and v is not None:
            out["global_deltas"][key] = {"delta":v-a, "pct":100*(v-a)/abs(a) if a else None}
    ra, rb = reference.get("features"), variant.get("features")
    if not ra or not rb or reference.get("r_image_id") != variant.get("r_image_id"):
        return out
    aa, bb = {x["feature"]:x for x in ra}, {x["feature"]:x for x in rb}
    if set(aa)!=set(bb) or any(aa[k]["weight"]!=bb[k]["weight"] for k in aa):
        return out
    contributions = []
    for k in aa:
        a,b = aa[k],bb[k]
        if a["value"] is None or b["value"] is None:
            if a["weight"]: return out
            continue
        d=b["value"]-a["value"]
        contributions.append({"feature":k,"group":a["group"],"unit":a["unit"],
                              "native":a["value"],"variant":b["value"],"delta":d,
                              "pct_delta":100*d/abs(a["value"]) if a["value"] else None,
                              "pacni_delta":d*a["weight"]})
    delta=variant.get("pacni")
    ref_score=reference.get("pacni")
    if delta is None or ref_score is None:
        return out
    expected=delta-ref_score
    actual=math.fsum(x["pacni_delta"] for x in contributions)
    if not math.isclose(actual,expected,rel_tol=1e-8,abs_tol=1e-8):
        out["attribution_error"]="Contribution sum does not reproduce score delta"
        return out
    groups={}
    for x in contributions:
        group=groups.setdefault(x["group"],{"signed":0.0,"absolute":0.0,"percent":[],"regions":0})
        group["signed"]+=x["pacni_delta"];group["absolute"]+=abs(x["pacni_delta"]);group["regions"]+=1
        if x["pct_delta"] is not None: group["percent"].append(abs(x["pct_delta"]))
    import statistics
    for group in groups.values():
        values=group.pop("percent")
        group["median_absolute_pct"]=statistics.median(values) if values else None
    out.update(contributions=sorted(contributions,key=lambda x:abs(x["pacni_delta"]),reverse=True),
               groups=groups,delta_pacni=expected,closure_error=actual-expected)
    return out


def input_image(job, meta, convert):
    if meta["format"] == "nifti":
        path=job/"input"/("000001"+meta["extension"])
    else:
        converted=job/"converted";converted.mkdir()
        # Dedicated offline rootless container; no DICOM parser on the host.
        convert(converted)
        items=list(converted.glob("*.nii.gz"))+list(converted.glob("*.nii"))
        if len(items)!=1:
            raise RuntimeError("Select exactly one DICOM series folder; conversion produced "+str(len(items))+" volumes")
        path=items[0]
    geometry=sr.nifti_info(path)
    if not geometry or geometry["volumes"]!=1 or min(geometry["shape"])<8 or \
       any(not math.isfinite(v) or v<=0 for v in geometry["voxel_mm"]):
        raise RuntimeError("Expected one valid three-dimensional NIfTI")
    if math.prod(geometry["shape"])>512**3 or min(a*b for a,b in zip(geometry["shape"],geometry["voxel_mm"]))<90:
        raise RuntimeError("Input dimensions/coverage outside research pilot limits")
    if meta["method"]=="native" and (meta["contrast"]!="T1" or max(geometry["voxel_mm"])>1.5):
        raise RuntimeError("Native method requires operator-confirmed high-resolution anatomical T1")
    return path,geometry


def super_invocation(method,src,threads):
    common=["--i",src,"--o","/output","--mode","invivo","--threads",threads,"--device","cpu"]
    if method=="supersynth_isolated":
        image=models.isolated_super_id()
        if not image: raise RuntimeError("Prepare the exact SuperSynth Standalone EXP1 image first")
        # Use the verified immutable image ID and its tested Python entrypoint.
        return image,common+["--model_file","/pacni-model.pth","--test_time_flipping"],None
    if method!="supersynth": raise ValueError("Not a SuperSynth method")
    image=models.runtime_id()
    if not image or not models.probe_runtime(image)[0]:
        raise RuntimeError("Prepare shared FreeSurfer 8.2 runtime first")
    script='exec fspython "$FREESURFER_HOME/python/packages/SuperSynth/scripts/inference.py" "$@" --model_file /pacni-model.pth --test_time_flipping'
    return image,["-c",script,"supersynth",*common],"bash"


def clinical_invocation(method,fs7,src,sid,threads):
    if method=="clinical_fs74":
        if not fs7 or not fs7.startswith("sha256:10b6468cbd9f") or len(fs7)!=71:
            raise RuntimeError("EXP2 requires the inspected local FS7.4.1 image; no fallback")
        return fs7,["/pacni-clinical.py",src,sid,threads,"/subjects"],"fspython"
    if method!="clinical": raise ValueError("Unknown clinical method")
    image=models.runtime_id();_,clinical_ok=models.probe_runtime(image)
    if not image or not clinical_ok: raise RuntimeError("Prepare shared FreeSurfer 8.2 runtime first")
    return image,["recon-all-clinical.sh","-i",src,"-subjid",sid,"-threads",threads,"-sdir","/subjects"],None


def export_clinical_volume(folder,generated,image,execute,mount,license_mount):
    """Export the final surface-refined SynthSR image, never native/labels/norm."""
    source=folder/"mri"/"synthSR.mgz"
    if source.is_symlink() or not source.is_file() or source.stat().st_size==0:
        raise ValueError("Final clinical synthSR.mgz not present")
    execute(image,["mri_convert","/clinical.mgz","/output/T1.nii.gz"],
            [mount(source,"/clinical.mgz"),mount(generated,"/output",False),license_mount],"Convert-Clinical")
    t1=generated/"T1.nii.gz"
    g=sr.nifti_info(t1)
    if not g or g["volumes"]!=1 or len(g["shape"])!=3 or any(not math.isfinite(v) or v<=0 for v in g["voxel_mm"]):
        raise ValueError("Invalid clinical synthetic geometry")
    return g


def flair_evidence(folder):
    """FS 7.4.1's actual multimodal outputs, not just presence of a CLI flag."""
    files=["mri/orig/FLAIRraw.mgz","mri/FLAIR.mgz","mri/transforms/FLAIRraw.lta"]
    for hemi in ("lh","rh"):
        files.extend((f"surf/{hemi}.pial.T1",f"surf/{hemi}.pial.FLAIR",
                      f"surf/{hemi}.thickness",f"stats/{hemi}.aparc.stats"))
    if any(not (folder/name).is_file() or (folder/name).stat().st_size==0 for name in files):
        return False
    if not (folder/"scripts/recon-all.done").is_file() or any((folder/"scripts").glob("IsRunning*")):
        return False
    for hemi in ("lh","rh"):
        # In this version final pial is a symlink to the multimodal surface.
        pial=folder/"surf"/f"{hemi}.pial"
        if not pial.is_file() or not pial.samefile(folder/"surf"/f"{hemi}.pial.FLAIR"):
            return False
    return True


def flair_args(path):
    if path is None: return []
    return ["-FLAIR","/flair"+(".nii.gz" if path.name.endswith(".nii.gz") else ".nii"),"-FLAIRpial"]


def convert_super_extras(generated,fs7,execute,mount,license_mount):
    """Only allowlisted outputs; never rename T1 or an input to FLAIR."""
    statuses={}
    for contrast,names in (("T2",("SynthT2.mgz",)),("FLAIR",("SynthFLAIR.mgz","SynthFlair.mgz"))):
        output=generated/(contrast+".nii.gz")
        # Enumerate physical entries: Windows resolves differently cased aliases to one file.
        candidates=[p.name for p in generated.iterdir() if p.name in names and p.is_file() and not p.is_symlink()]
        if len(candidates)!=1:
            statuses[contrast]={"status":"missing_or_ambiguous"}
            continue
        if output.exists() or output.is_symlink():
            statuses[contrast]={"status":"unexpected_output"}
            continue
        try:
            execute(fs7,["mri_convert","/output/"+candidates[0],"/output/"+output.name],
                    [mount(generated,"/output",False),license_mount],"Convert-SuperSynth-"+contrast)
            g=sr.nifti_info(output)
            if output.is_symlink() or not g or g["volumes"]!=1 or len(g["voxel_mm"])!=3 or any(not math.isfinite(v) or not .9<=v<=1.1 for v in g["voxel_mm"]):
                raise ValueError("Invalid synthetic 1 mm image")
            statuses[contrast]={"status":"validated","geometry":g}
        except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as e:
            statuses[contrast]={"status":"conversion_failed","error":type(e).__name__}
            output.unlink(missing_ok=True)
    return statuses

def run(job, meta, shared):
    method=meta["method"]
    if method not in METHODS: raise ValueError("Unknown method")
    operation=meta.get("operation")
    reused=operation=="flair_refine" and bool(meta.get("reconstruction_parent_id"))
    score_only=operation=="pacni_score"
    refine=meta.get("flair_refine") is True
    if refine and ((method in CLINICAL_METHODS and not reused) or meta["contrast"]!="T1" or not meta.get("flair")):
        raise ValueError("FLAIR refinement requires paired T1 and standard recon-all")
    def stage(name): cloud_progress.mark(job,method,name,operation)
    stage("prepare")
    license_file=shared/"license.txt"
    if not score_only and not license_file.is_file(): raise RuntimeError("Server FreeSurfer license missing")
    if not models.sr.engine().startswith("RUNNING"): raise RuntimeError("Docker Linux engine unavailable")
    security=models.sr.capture(["docker","info","--format","{{json .SecurityOptions}}"])
    if security.returncode or "name=rootless" not in security.stdout:
        raise RuntimeError("Cloud pilot requires isolated rootless Docker")
    fs7=None if score_only else models.sr.local_image(pipeline.FS_IMAGE)
    r_image=models.sr.local_image(pipeline.R_IMAGE) if score_only or not meta.get("defer_score") else None
    if ((score_only or (refine and not meta.get("defer_score"))) and not r_image) or (not score_only and (method!="clinical" or reused) and not fs7):
        raise RuntimeError("Prepare local FreeSurfer 7.4.1 and PACNI R images first")
    available=int(next(line.split()[1] for line in Path("/proc/meminfo").read_text().splitlines() if line.startswith("MemAvailable:")))*1024
    budget=min(int(available/1024**3)-4,int(models.docker_memory_gib())-2)
    if budget < (24 if method in SUPER_METHODS and not reused and not score_only else 4 if score_only else 8):
        raise RuntimeError("Insufficient currently available RAM with server reserve")
    if not score_only and shutil.disk_usage(job).free < 15*1024**3: raise RuntimeError("Need at least 15 GiB free scratch space")
    sid="pacni_"+meta["id"]
    subjects=job/"subjects";subjects.mkdir()
    folder=subjects/sid
    generated=job/"generated";generated.mkdir()
    output=job/"scoring";output.mkdir()
    threads=str(min(os.cpu_count() or 2,8))
    def mount(p,t,ro=True):
        return ["--mount","type=bind,source="+str(p.resolve())+",target="+t+(",readonly" if ro else "")]
    def execute(image,args,mounts,label,entry=None):
        cmd=["docker","run","--rm","--pull","never","--network","none","--label","pacni.cloud.job="+meta["id"],
             "--memory",str(budget)+"g","--cpus",threads,"-e","CUDA_VISIBLE_DEVICES=",
             "-e","SUBJECTS_DIR=/subjects","-e","FS_LICENSE=/pacni-license.txt"]
        for m in mounts: cmd.extend(m)
        if entry: cmd.extend(["--entrypoint",entry])
        console.run_logged(cmd+[image,*args],job/"logs",label)
    if score_only:
        parent=json.loads((job/"parent-report.json").read_text(encoding="utf-8"))
        if parent.get("id")!=meta["refinement_parent_id"] or parent.get("operation")!="flair_refine" or parent.get("method")!=method or parent.get("structural_qc")!="pass" or parent.get("flair_refinement",{}).get("status")!="applied":
            raise ValueError("Invalid PACNI refinement provenance")
        folder.mkdir()
        followup.copy_stats(job/"score-input",folder/"stats",parent.get("score_stats"))
        report=dict(parent)
        for key in ("score_stats","reason","reconstruction","additional_reconstructions","additional_output_status","batch_id","batch_index","batch_total"):
            report.pop(key,None)
        report.update(id=meta["id"],operation="pacni_score",refinement_parent_id=parent["id"],
                      started_utc=meta["started_utc"],finished_utc=now(),r_image_id=r_image,status="pacni_blocked",pacni=None,features=None)
        stage("score")
        return score_report(report,execute,mount,r_image,subjects,output,sid)
    def convert(output_dir,input_dir=None):
        image=models.sr.local_image("dunedinpacni-dicom:local")
        if not image: raise RuntimeError("Prepare local DICOM converter image first (see deployment guide)")
        execute(image,["-z","y","-b","n","-ba","y","-f","series_%s","-o","/converted","/dicom"],
                [mount(input_dir or job/"input","/dicom"),mount(output_dir,"/converted",False)],"DICOM-conversion")
    stage("input")
    path,geom=input_image(job,meta,convert)
    parent=None
    if reused:
        parent=json.loads((job/"parent-report.json").read_text(encoding="utf-8"))
        if parent.get("id")!=meta["reconstruction_parent_id"] or parent.get("reconstruction",{}).get("sha256")!=meta["reconstruction_sha256"] or sha(path)!=meta["reconstruction_sha256"]:
            raise ValueError("Saved synthetic T1 provenance mismatch")
        if any(not .9<=v<=1.1 for v in geom["voxel_mm"]):
            raise ValueError("Saved synthetic T1 must have 1 mm geometry")
    flair_path=None;flair_info={"status":"not_requested"}
    if refine:
        part=meta["flair"]
        flair_path,fg=input_image(job/"flair",dict(part,method="flair",contrast="FLAIR"),
                                   lambda out:convert(out,job/"flair"/"input"))
        if max(fg["voxel_mm"])>1.5 or sha(flair_path)==sha(path):
            raise RuntimeError("Distinct high-resolution 3D FLAIR required")
        flair_info={"status":"requested","series_id":part["series_id"],"catalog_id":part["catalog_id"],
                    "source_sha256":sha(flair_path),"source_geometry":fg,"paired_by":"registered_catalog_and_operator_confirmation"}
        if part.get("identity_binding")=="operator_confirmed_map":flair_info["identity_binding"]=part["identity_binding"]
    if meta.get("retain_source") or meta.get("reuse_source"):
        # A format-only preview of the measured input, never a synthetic T1.
        import gzip
        view=job/"source-view.nii.gz"
        part=job/"source-view.part"
        try:
            if path.name.endswith(".nii.gz"):
                if path.stat().st_size>256*1024**2: raise ValueError("View too large")
                shutil.copyfile(path,part)
            else:
                if path.stat().st_size>128*1024**2: raise ValueError("View too large")
                with path.open("rb") as src,gzip.open(part,"wb") as dst:
                    shutil.copyfileobj(src,dst,1024**2)
            if part.stat().st_size>256*1024**2: raise ValueError("View too large")
            part.chmod(0o600);part.replace(view)
        except (OSError,ValueError) as e:
            print("Original preview unavailable: "+type(e).__name__)
        finally: part.unlink(missing_ok=True)
    ext=".nii.gz" if path.name.endswith(".nii.gz") else ".nii"
    src="/source"+ext
    license_mount=mount(license_file,"/pacni-license.txt")
    common=[mount(subjects,"/subjects",False),license_mount]
    used_image=fs7; model_hash=None; runtime_image=None
    clinical_export=None;clinical_stats=None;clinical_export_error=None;additional_outputs={}
    if not reused and method in SYNTHETIC_METHODS: stage("synthesis")
    elif not reused and method in CLINICAL_METHODS: stage("morphometry")
    if reused:
        runtime_image=parent.get("runtime_image_id");model_hash=parent.get("weight_sha256")
    elif method=="synthsr":
        image=models.sr.local_image(models.sr.image_name())
        if not image or models.sr.cache_state(CODE)!="VERIFIED": raise RuntimeError("Prepare SynthSR in Model Center first")
        models.sr.verify_runtime(image);model_hash=models.sr.MODEL_SHA;runtime_image=image
        execute(image,["--model","/pacni-model.h5","--i",src,"--o","/output/T1.nii.gz","--cpu","--threads",threads],
                [mount(path,src),mount(models.sr.model_path(CODE),"/pacni-model.h5"),mount(generated,"/output",False)],"SynthSR")
    elif method in SUPER_METHODS:
        image,args,entry=super_invocation(method,src,threads)
        runtime_image=image
        state,model_hash=models.super_state(CODE)
        if not model_hash: raise RuntimeError("SuperSynth weights not verified locally: "+state)
        execute(image,args,[mount(path,src),mount(models.cache_paths(CODE)[0],"/pacni-model.pth"),
                mount(generated,"/output",False),license_mount],"SuperSynth",entry)
        execute(fs7,["mri_convert","/output/SynthT1.mgz","/output/T1.nii.gz"],
                [mount(generated,"/output",False),license_mount],"Convert-SuperSynth")
        if meta.get("retain_reconstruction"):
            additional_outputs=convert_super_extras(generated,fs7,execute,mount,license_mount)
    elif method in CLINICAL_METHODS:
        image,args,entry=clinical_invocation(method,fs7,src,sid,threads)
        runtime_image=used_image=image
        mounts=[mount(path,src),*common]
        if method=="clinical_fs74": mounts.append(mount(CODE/"scripts"/"clinical_fs74.py","/pacni-clinical.py"))
        execute(image,args,mounts,"Recon-all-clinical",entry)
        log=folder/"scripts"/"recon-all-clinical.log"
        if not log.is_file() or "All done!" not in log.read_text(errors="replace") or (folder/"scripts"/"IsRunning.lh+rh").exists():
            raise RuntimeError("Clinical reconstruction completion not confirmed")
        if meta.get("retain_reconstruction"):
            try:
                clinical_export=export_clinical_volume(folder,generated,image,execute,mount,license_mount)
            except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
                clinical_export_error=type(error).__name__
                # Never publish a partial conversion.
                (generated/"T1.nii.gz").unlink(missing_ok=True)
        aseg=folder/"stats"/"aseg.stats"
        clinical_stats={"status":"vendor"}
        if not aseg.is_file():
            clinical_stats={"status":"blocked"}
            try:
                execute(image,["/pacni-clinical.py","--stats",sid],
                        [*common,mount(CODE/"scripts"/"clinical_fs74.py","/pacni-clinical.py")],"Clinical-ASeg-Stats","fspython")
                clinical_stats={"status":"generated","tool":"mri_segstats"}
            except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
                clinical_stats["error"]=type(error).__name__
    if reused or method not in CLINICAL_METHODS:
        t1=path if reused or method=="native" else generated/"T1.nii.gz"
        if method!="native":
            g=sr.nifti_info(t1)
            if not g or g["volumes"]!=1 or any(not .9<=v<=1.1 for v in g["voxel_mm"]): raise RuntimeError("Invalid synthetic 1 mm image")
        ext=".nii.gz" if t1.name.endswith(".nii.gz") else ".nii"
        stage("morphometry")
        extra=flair_args(flair_path)
        mounts=[mount(t1,"/t1"+ext),*common]
        if extra: mounts.append(mount(flair_path,extra[1]))
        with progress.track(folder,subjects,history=shared/"progress-history"):
            execute(fs7,["recon-all","-sd","/subjects","-s",sid,"-i","/t1"+ext,*extra,"-all","-parallel","-openmp",threads],
                    mounts,"FreeSurfer")
        if not (folder/"scripts"/"recon-all.done").is_file(): raise RuntimeError("Missing FreeSurfer completion marker")
        if refine:
            flair_info["status"]="applied" if flair_evidence(folder) else "unverified"
    stage("qc")
    morphology=metrics(folder/"stats")
    report={"schema":1,"report_type":"brain_age","id":meta["id"],"study_id":meta["study_id"],"exam_date":meta["exam_date"],
            "started_utc":meta["started_utc"],"finished_utc":now(),"method":method,
            "contrast":meta["contrast"],"source_format":meta["format"],"source_geometry":geom,
            "source_sha256":sha(path),"freesurfer_image_id":used_image,"runtime_image_id":runtime_image,
            "weight_sha256":model_hash,"r_image_id":r_image,"gwr_used":False,"visual_qc":"not_performed",
            "morphometry":morphology,"pacni":None,"features":None,
            "flair_refinement":flair_info,"score_protocol":"flair_refined_"+("measured_t1" if method=="native" else "synthetic_t1_experimental") if flair_info["status"]=="applied" else "morphometry_only",
            "status":"pacni_blocked","structural_qc":"fail",
            "note":"Research only. PACNI is a pace score, not age in years. Synthetic/clinical inputs are not validated for longitudinal clinical use."}
    if method in CLINICAL_METHODS and not reused:
        report["clinical_aseg_stats"]=clinical_stats
        if clinical_export is not None:
            report["reconstruction_geometry"]=clinical_export
            report["reconstruction_kind"]="clinical_surface_refined_synthsr"
        if clinical_export_error:
            report["reconstruction_error"]=clinical_export_error
    if method=="clinical_fs74" and not reused:
        report["clinical_parameters"]=json.loads((folder/"scripts"/"pacni-clinical-exp2.json").read_text(encoding="utf-8"))
    if reused or method in SYNTHETIC_METHODS:
        report["reconstruction_geometry"]=g
    if method in SUPER_METHODS and not reused:
        report["super_parameters"]={"mode":"invivo","device":"cpu","threads":int(threads),"test_time_flipping":True,"sharpen":False}
        if meta.get("retain_reconstruction"):report["additional_output_status"]=additional_outputs
    if meta.get("source_inventory") is not None:
        report["source_inventory"]=meta["source_inventory"]
    if meta.get("identity_binding")=="operator_confirmed_map":report["identity_binding"]=meta["identity_binding"]
    if operation: report["operation"]=operation
    if reused:
        report.update(reconstruction_parent_id=parent["id"],morphometry_input_sha256=sha(path))
        for key in ("source_sha256","source_geometry","source_format","contrast","clinical_parameters","super_parameters","reconstruction_kind"):
            if key in parent:report[key]=parent[key]
    counts=morphology["stats_rows"]
    if counts["aseg"]<35 or counts["lh"]<30 or counts["rh"]<30:
        report["reason"]="Missing/incomplete standard FreeSurfer statistics"
        return report
    report["structural_qc"]="pass"
    if flair_info["status"]!="applied":
        report["reason"]="PACNI requires verified 3D FLAIR pial refinement under Brain Cloud policy"
        # Separate, explicitly requested statistics archive: NOT an admission
        # token for PACNI. Retain no raw scans, surfaces or working directories.
        if flair_info["status"]=="not_requested" and meta.get("retain_morphometry_stats") is True:
            try:
                report["morphometry_stats"]=followup.save_stats(folder/"stats",job/"morphometry-stats")
                report["morphometry_stats_status"]="retained"
            except (OSError,ValueError) as error:
                report["morphometry_stats_status"]="retention_failed"
                report["morphometry_stats_error"]=type(error).__name__
        return report
    if meta.get("defer_score"):
        report["score_stats"]=followup.save_stats(folder/"stats",job/"score-stats")
        report["reason"]="FLAIR refinement verified; PACNI not requested"
        return report
    stage("score")
    return score_report(report,execute,mount,r_image,subjects,output,sid)


def score_report(report,execute,mount,r_image,subjects,output,sid):
    (output/"sublist.csv").write_text("ID\n"+sid+"\n",encoding="ascii")
    try:
        execute(r_image,["Rscript","/audit.R","/subjects","/results"],
                [mount(subjects,"/subjects"),mount(output,"/results",False),
                 mount(CODE/"scripts"/"cloud_score.R","/audit.R"),
                 mount(CODE/"scripts"/"compare_morphometry.R","/compare.R")],"DunedinPACNI")
        csvs=list(output.glob("*_df_pacni.csv"))
        if len(csvs)!=1: raise RuntimeError("Expected one score CSV")
        value=pipeline.read_score(csvs[0],sid)
        with (output/"features.csv").open(newline="",encoding="utf-8") as f:
            features=[{"feature":x["feature"],"group":x["group"],"unit":x["unit"],
                       "value":None if x["native"]=="NA" else float(x["native"]),
                       "weight":float(x["weight"])} for x in csv.DictReader(f)]
        if not features or len({x["feature"] for x in features})!=len(features): raise RuntimeError("Invalid feature export")
        report.update(status="complete",pacni=value,features=features)
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError,pipeline.PipelineError) as error:
        report["reason"]="Score/feature validation failed: "+type(error).__name__
    report["finished_utc"]=now()
    return report
