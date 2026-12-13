"""EXP2 adapter, executed only inside the existing FreeSurfer 7.4.1 container."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_SHA = "09b2cbaf14e8f7bbbbdfffb5eefd815f0f32aba06abafd6184ec02b70ae5a057"
WEIGHTS = ("synthseg_robust_2.0.h5", "synthseg_parc_2.0.h5", "synthseg_qc_2.0.h5",
           "synthsr_v20_230130.h5", "synthsurf_v10_230420.h5")
REQUIRED = ("mri/aseg.mgz", "mri/norm.mgz", "mri/brainmask.mgz", "mri/ribbon.mgz",
            "mri/transforms/talairach.xfm", "surf/lh.white", "surf/rh.white",
            "surf/lh.pial", "surf/rh.pial", "surf/lh.orig.nofix", "surf/rh.orig.nofix",
            "surf/lh.thickness", "surf/rh.thickness", "stats/lh.aparc.stats", "stats/rh.aparc.stats")


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def adapt_script(text):
    """Minimal corrections to the exact inspected vendor script; no model changes."""
    old = "/usr/local/freesurfer/dev/average/"
    if text.count(old) != 6:
        raise RuntimeError("Unexpected atlas paths in EXP2 script")
    text = text.replace(old, "$FREESURFER_HOME/average/")
    if not text.startswith("#! /bin/tcsh -f\n"):
        raise RuntimeError("Unexpected clinical shell")
    text = text.replace("#! /bin/tcsh -f\n", "#! /bin/tcsh -f\nset anyerror\n", 1)
    # The original contains two identical adjacent thickness calls per hemisphere.
    for hemi in ("lh", "rh"):
        line = ('set cmd="mris_place_surface --thickness ../surf/{0}.white '
                '../surf/{0}.pial 20 5 ../surf/{0}.thickness --threads $THREADS"\n'
                '$cmd |& tee -a $LogFile\n').format(hemi)
        if text.count(line + line) != 1:
            raise RuntimeError("Unexpected thickness command layout")
        text = text.replace(line + line, line, 1)
    # A standalone repeated right white-preaparc command is also redundant.
    old = '$cmd |& tee -a $LogFile\n\n$cmd |& tee -a $LogFile\nset cmd="mri_label2label --label-cortex'
    new = '$cmd |& tee -a $LogFile\n\nset cmd="mri_label2label --label-cortex'
    if text.count(old) != 1:
        raise RuntimeError("Unexpected surface command layout")
    text = text.replace(old, new, 1)
    # Do not let a failed vendor pipeline be hidden by tee or All done.
    text = re.sub(r"(?m)^\$cmd \|& tee -a \$LogFile\n(?!if \(\$status\))",
                  "$cmd |& tee -a $LogFile\nif ($status) exit 1\n", text)
    return text


def require_files(folder, paths):
    for name in paths:
        p = folder / name
        if not p.is_file() or p.stat().st_size == 0:
            raise RuntimeError("EXP2 missing required output: " + name)


def segstats_args(home, sid):
    # Standard recon-all -segstats measurements, on the clinical aseg and surfaces.
    return ["mri_segstats", "--seg", "mri/aseg.mgz", "--sum", "stats/aseg.stats",
            "--pv", "mri/norm.mgz", "--empty", "--brainmask", "mri/brainmask.mgz",
            "--brain-vol-from-seg", "--excludeid", "0", "--excl-ctxgmwm",
            "--supratent", "--subcortgray", "--totalgray", "--in", "mri/norm.mgz",
            "--in-intensity-name", "norm", "--in-intensity-units", "MR",
            "--etiv", "--surf-wm-vol", "--surf-ctx-vol", "--euler",
            "--ctab", str(home / "ASegStatsLUT.txt"), "--subject", sid]


def preflight(home):
    script = home / "bin/recon-all-clinical.sh"
    if digest(script) != SCRIPT_SHA:
        raise RuntimeError("Unreviewed FS7.4.1 clinical script; no fallback")
    require_files(home, ["ASegStatsLUT.txt", "average/colortable_BA.txt",
                         "average/colortable_vpnl.txt", "python/scripts/mri_synth_surf.py",
                         "python/scripts/norm_synthSR.py", "python/scripts/refine_synthSR.py"] + ["models/" + n for n in WEIGHTS])
    patched = adapt_script(script.read_text(encoding="utf-8"))
    commands = set(re.findall(r'(?m)^set cmd="([a-zA-Z0-9_]+) ', patched))
    commands.update(("tcsh", "mri_segstats", "mri_convert", "getfullpath"))
    missing = sorted(n for n in commands if shutil.which(n) is None)
    if missing:
        raise RuntimeError("EXP2 missing executables: " + ", ".join(missing))
    return patched


def complete_aseg_stats(home,folder,sid):
    required=tuple(p for p in REQUIRED if not p.endswith(".orig.nofix"))
    require_files(folder,required)
    args=segstats_args(home,sid)
    if not all((folder/p).is_file() for p in ("surf/lh.orig.nofix","surf/rh.orig.nofix")):
        args.remove("--euler")
    target=folder/"stats/aseg.stats"
    temporary=folder/"stats/aseg.pacni-tmp.stats"
    args[4]="stats/aseg.pacni-tmp.stats"
    if target.exists() or temporary.exists() or temporary.is_symlink(): raise RuntimeError("Refusing to overwrite existing stats")
    try:
        subprocess.run(args,cwd=str(folder),check=True)
        require_files(folder,("stats/aseg.pacni-tmp.stats",))
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def main():
    home = Path(os.environ["FREESURFER_HOME"])
    if sys.argv[1:] == ["--probe"]:
        preflight(home)
        print("EXP2_PREFLIGHT_OK (no inference)")
        return
    if len(sys.argv)==3 and sys.argv[1]=="--stats":
        sid=sys.argv[2]
        if not re.fullmatch(r"pacni_[a-f0-9]{32}",sid): raise RuntimeError("Unexpected subject")
        folder=Path("/subjects")/sid
        complete_aseg_stats(home,folder,sid)
        print("CLINICAL_SEGSTATS_OK")
        return
    src, sid, threads, subjects = sys.argv[1:]
    if src not in ("/source.nii", "/source.nii.gz") or not re.fullmatch(r"pacni_[a-f0-9]{32}", sid):
        raise RuntimeError("Unexpected EXP2 input")
    if subjects != "/subjects" or not threads.isdigit() or not 1 <= int(threads) <= 8:
        raise RuntimeError("Unexpected EXP2 parameters")
    patched = preflight(home)
    weight_hashes = {n: digest(home / "models" / n) for n in WEIGHTS}
    folder = Path(subjects) / sid
    if folder.exists():
        raise RuntimeError("EXP2 requires a fresh subject")
    with tempfile.TemporaryDirectory(prefix="pacni-clinical-") as tmp:
        target = Path(tmp) / "recon-all-clinical.sh"
        target.write_text(patched, encoding="utf-8")
        subprocess.run(["tcsh", "-f", str(target), src, sid, threads, subjects], check=True)
    log = folder / "scripts/recon-all-clinical.log"
    if not log.is_file() or "All done!" not in log.read_text(errors="replace") or (folder / "scripts/IsRunning.lh+rh").exists():
        raise RuntimeError("EXP2 vendor reconstruction completion not confirmed")
    provenance = {"adapter": "clinical-fs74-exp2-v1", "vendor_script_sha256": SCRIPT_SHA,
                  "patched_script_sha256": hashlib.sha256(patched.encode("utf-8")).hexdigest(),
                  "weights_sha256": weight_hashes, "threads": int(threads)}
    (folder / "scripts/pacni-clinical-exp2.json").write_text(json.dumps(provenance), encoding="utf-8")
    print("EXP2_RECON_OK; statistics verified separately")


if __name__ == "__main__":
    main()
