"""Isolated experimental pipelines. All MRI inputs are mounted read-only."""
import importlib.util
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path


def module(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run(study, method, pipeline):
    if method not in ("supersynth", "clinical"):
        raise ValueError("Unknown reconstruction method")
    mc = module("model_center")
    console = module("console_output")
    sr = pipeline.upscaler()
    pipeline.check_license()
    pipeline.check_docker()
    image = mc.runtime_id()
    super_ok, clinical_ok = mc.probe_runtime(image)
    if not image or (method == "supersynth" and not super_ok) or (method == "clinical" and not clinical_ok):
        raise pipeline.PipelineError("Required runtime/model files absent; use M (Neural model center)")
    model_digest = None
    if method == "supersynth":
        state, model_digest = mc.super_state(pipeline.ROOT)
        if not model_digest:
            raise pipeline.PipelineError("SuperSynth weights unavailable: " + state)
    fs7 = mc.sr.local_image(pipeline.FS_IMAGE) if method == "supersynth" else None
    if method == "supersynth" and not fs7:
        raise pipeline.PipelineError("Existing FreeSurfer 7.4.1 image required for controlled comparison")
    r_image = mc.sr.local_image(pipeline.R_IMAGE)
    if not r_image:
        raise pipeline.PipelineError("Local PACNI R image missing; run existing model setup first")
    choices = sr.candidates(study)
    for i, item in enumerate(choices, 1):
        print(i, item["label"], item["nifti"]["shape"], item["nifti"]["voxel_mm"])
    if not choices:
        raise pipeline.PipelineError("No suitable local MRI candidate")
    pick = input("Choose source series (Enter cancels): ").strip()
    if not pick:
        return
    if not pick.isdigit() or not 1 <= int(pick) <= len(choices):
        raise pipeline.PipelineError("Invalid series selection")
    item = choices[int(pick)-1]
    source = item["path"]
    source_hash = sr.file_hash(source)
    print("Research only: predicted anatomy; no diagnostic use; visual QC not performed.")
    if method == "supersynth":
        print("SuperSynth on CPU, then standard FreeSurfer 7.4.1 and PACNI without GWR.")
        print("SuperSynth volume CSV in 8.2.0 omits label 24; do not use it as ICV.")
        memory = mc.docker_memory_gib()
        print("Docker Linux VM total RAM: {:.1f} GiB; 24-32 GiB recommended.".format(memory))
        if memory < 24 and input("Memory may be insufficient. Type LOW RAM to proceed: ").strip() != "LOW RAM":
            print("Cancelled before inference.")
            return
    else:
        print("Direct clinical reconstruction; PACNI only if all required stats are present.")
    if input("Type RUN to confirm: ").strip() != "RUN":
        return
    native = pipeline.subject_id(study)
    result_root = pipeline.RESULTS / native / "alternatives" / method
    result_root.mkdir(parents=True, exist_ok=True)
    result = Path(tempfile.mkdtemp(prefix="run-", dir=result_root))
    work = pipeline.ROOT / "work" / "alternatives" / native / method / result.name
    work.mkdir(parents=True, exist_ok=False)
    subjects = work / "subjects"
    subjects.mkdir()
    sid = native + "_" + method + "_" + source_hash[:8]
    folder = subjects / sid
    meta = {"method": method, "study": study.name, "native_id": native, "subject_id": sid,
            "source_description": item["label"], "source_geometry": item["nifti"],
            "source_sha256": source_hash, "source_path": str(source),
            "runtime_image": mc.FS82, "runtime_image_id": image, "weight_sha256": model_digest,
            "freesurfer_image_id": fs7 or image, "r_image_id": r_image, "gwr_used": False,
            "work": str(work), "status": "started", "visual_qc": "not_performed",
            "started_utc": datetime.now(timezone.utc).isoformat()}
    def save():
        pipeline.write_json(result / "run.json", meta)
    save()
    threads = str(min(os.cpu_count() or 2, 8))
    def bind(path, target, readonly=False):
        return ["--mount", "type=bind,source=" + str(path.resolve()) + ",target=" + target +
                (",readonly" if readonly else "")]
    def execute(args, label):
        try:
            console.run_logged(args, result / "logs", label)
        except console.LoggedCommandError as error:
            raise pipeline.PipelineError(str(error)) from error
    def docker(img, *args, mounts=(), entrypoint=None):
        cmd = ["docker", "run", "--rm", "--pull", "never", "--network", "none"]
        for mount in mounts:
            cmd.extend(mount)
        cmd += ["-e", "FS_LICENSE=/pacni-license.txt", "-e", "SUBJECTS_DIR=/subjects",
                "-e", "CUDA_VISIBLE_DEVICES="]
        if entrypoint:
            cmd.extend(["--entrypoint", entrypoint])
        return cmd + [img, *args]
    license_mount = bind(pipeline.LICENSE, "/pacni-license.txt", True)
    source_name = "/source.nii.gz" if source.name.lower().endswith(".gz") else "/source.nii"
    try:
        if method == "supersynth":
            weights = mc.cache_paths(pipeline.ROOT)[0]
            generated = work / "generated"
            generated.mkdir()
            # Release v8.2.0 wrapper calls this exact script with these flags.
            # Bind checkpoint at an independent path, so no change to container layers.
            script = 'exec fspython "$FREESURFER_HOME/python/packages/SuperSynth/scripts/inference.py" "$@" --model_file /pacni-model.pth --test_time_flipping'
            execute(docker(image, "-c", script, "supersynth", "--i", source_name,
                           "--o", "/output", "--mode", "invivo", "--threads", threads,
                           "--device", "cpu", entrypoint="bash",
                           mounts=[bind(source, source_name, True), bind(weights, "/pacni-model.pth", True),
                                   bind(generated, "/output"), license_mount]), "SuperSynth")
            mgz = generated / "SynthT1.mgz"
            if not mgz.is_file() or mgz.stat().st_size < 1024:
                raise pipeline.PipelineError("SuperSynth produced no T1; inspect logs")
            execute(docker(fs7, "mri_convert", "/generated/SynthT1.mgz", "/generated/T1.nii.gz",
                           mounts=[bind(generated, "/generated"), license_mount]), "Convert-SuperSynth")
            t1 = generated / "T1.nii.gz"
            geometry = sr.nifti_info(t1)
            if not geometry or geometry["volumes"] != 1 or not all(.9 <= v <= 1.1 for v in geometry["voxel_mm"]):
                raise pipeline.PipelineError("SuperSynth T1 is not valid 1mm NIfTI")
            meta.update(status="generated", output_sha256=sr.file_hash(t1), output_geometry=geometry)
            save()
            with pipeline.reconstruction_progress(folder):
                execute(docker(fs7, "recon-all", "-sd", "/subjects", "-s", sid, "-i", "/input.nii.gz",
                               "-all", "-parallel", "-openmp", threads,
                               mounts=[bind(t1, "/input.nii.gz", True), bind(subjects, "/subjects"),
                                       license_mount]), "FreeSurfer")
            if not (folder / "scripts" / "recon-all.done").is_file():
                raise pipeline.PipelineError("FreeSurfer completion marker absent")
        else:
            execute(docker(image, "recon-all-clinical.sh", "-i", source_name, "-subjid", sid,
                           "-threads", threads, "-sdir", "/subjects",
                           mounts=[bind(source, source_name, True), bind(subjects, "/subjects"),
                                   license_mount]), "Recon-all-clinical")
            log = folder / "scripts" / "recon-all-clinical.log"
            if not log.is_file() or "All done!" not in log.read_text(encoding="utf-8", errors="replace"):
                raise pipeline.PipelineError("Clinical completion not confirmed")
            if (folder / "scripts" / "IsRunning.lh+rh").exists():
                raise pipeline.PipelineError("Clinical reconstruction still has running marker")
        meta["status"] = "reconstructed"
        meta["reconstruction_complete"] = True
        save()
        for name in pipeline.STATS:
            path = folder / "stats" / name
            minimum = 30 if "aparc" in name else 35
            if not path.is_file():
                meta["status"] = "pacni_blocked"
                meta["reason"] = "Missing " + name
                print("PACNI blocked:", meta["reason"], "(no values imputed)")
                return
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            if sum(bool(x.strip()) and not x.lstrip().startswith("#") for x in lines) < minimum or not any("# ColHeaders" in x for x in lines):
                meta["status"] = "pacni_blocked"
                meta["reason"] = "Incomplete " + name
                print("PACNI blocked:", meta["reason"])
                return
        meta["structural_qc"] = "pass"
        save()
        print("Structural file QC: PASS. DunedinPACNI (no GWR) running.")
        (result / "sublist.csv").write_text("ID\n" + sid + "\n", encoding="ascii")
        execute(docker(r_image, "Rscript", "/opt/pacni/run_pacni.R", "/subjects", "/results", "TRUE",
                       mounts=[bind(subjects, "/subjects", True), bind(result, "/results")]), "DunedinPACNI")
        csvs = list(result.glob("*_df_pacni.csv"))
        if len(csvs) != 1:
            raise pipeline.PipelineError("Expected exactly one score file")
        meta["pacni"] = pipeline.read_score(csvs[0], sid)
        pipeline.atomic_bytes(result / "pacni.csv", csvs[0].read_bytes())
        meta["status"] = "complete"
        print("DunedinPACNI (no GWR; experimental):", format(meta["pacni"], ".7f"))
    except BaseException as error:
        meta["failed_at_stage"] = meta["status"]
        meta["status"] = "failed"
        meta["reason"] = type(error).__name__
        raise
    finally:
        meta["finished_utc"] = datetime.now(timezone.utc).isoformat()
        save()
        print("Experiment saved:", result)
        print("Reconstruction files:", work)
        print("Research only. Visual segmentation QC not performed.")
