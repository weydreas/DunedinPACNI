"""Explicit local model management. No MRI access and no downloads on status."""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FS82 = "freesurfer/freesurfer@sha256:5648104ca75a24f6ee5a8786146f99b405c2bda1da12bff723a15056da8ddf6b"
WEIGHT = "SuperSynth_August_2025.pth"
URL = "https://ftp.nmr.mgh.harvard.edu/pub/dist/lcnpublic/dist/SuperSynth_Iglesias_2025/" + WEIGHT
MAX_BYTES = 2 * 1024**3
CLINICAL_WEIGHTS = ("synthseg_robust_2.0.h5", "synthseg_parc_2.0.h5",
                    "synthseg_qc_2.0.h5", "synthsr_v20_230130.h5",
                    "synthsurf_v10_230420.h5")


def sibling(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().with_name(name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sr = sibling("synthsr_runtime")


def cache_paths(root=ROOT):
    folder = root / "models" / "supersynth" / "august-2025"
    return folder / WEIGHT, folder / "download.json", folder / (WEIGHT + ".part")


def safe_path(path, root=ROOT):
    # Reject redirected model directories, including Windows junctions.
    base = root.resolve()
    if not path.resolve().is_relative_to(base):
        raise RuntimeError("Model path escapes project")
    for item in (path, *path.parents):
        if item == root:
            break
        if item.is_symlink() or getattr(item, "is_junction", lambda: False)():
            raise RuntimeError("Refusing redirected model path")
    return path


def super_state(root=ROOT):
    try:
        w, meta, part = [safe_path(p, root) for p in cache_paths(root)]
        if not w.is_file():
            return ("PARTIAL DOWNLOAD" if part.is_file() else "MISSING", None)
        data = json.loads(meta.read_text(encoding="utf-8"))
        if data.get("source") != URL or data.get("bytes") != w.stat().st_size:
            return ("UNVERIFIED", None)
        digest = sr.digest(w)
        if digest != data.get("sha256"):
            return ("INVALID", None)
        return ("DOWNLOADED (local SHA-256 recorded)", digest)
    except (OSError, ValueError, RuntimeError, TypeError):
        return ("UNVERIFIED / UNREADABLE", None)


def runtime_id():
    return sr.local_image(FS82)

# EXP1 is tied to the exact VDS candidate accepted by the operator's build log.
ISOLATED_SUPER_TAG = "dunedinpacni-supersynth:fs82-isolated-exp1"
ISOLATED_SUPER_ID = "sha256:4087c0b0ea76e61dac9326605f822a929d5d346eab5846540bd484e00ae01e3e"


def isolated_super_id():
    image = sr.local_image(ISOLATED_SUPER_TAG)
    if image is None:
        return None
    if image != ISOLATED_SUPER_ID:
        raise RuntimeError("Unexpected SuperSynth EXP1 image identity; no fallback")
    return image



def probe_runtime(image):
    if not image:
        return False, False
    script = ('set -e; test -n "$FREESURFER_HOME"; '
              'if command -v mri_super_synth >/dev/null && command -v fspython >/dev/null '
              '&& test -s "$FREESURFER_HOME/python/packages/SuperSynth/atlas/atlas.qc_seg.nii.gz"; '
              'then echo SUPER_OK; fi; '
              'if command -v recon-all-clinical.sh >/dev/null && ' +
              ' && '.join('test -s "$FREESURFER_HOME/models/' + name + '"' for name in CLINICAL_WEIGHTS) +
              '; then echo CLINICAL_OK; fi')
    result = sr.capture(["docker", "run", "--rm", "--pull", "never", "--network", "none",
                         "--entrypoint", "bash", image, "-c", script], 90)
    if result.returncode:
        raise RuntimeError("FreeSurfer 8.2 probe failed; inspect Docker installation")
    lines = result.stdout.splitlines()
    return "SUPER_OK" in lines, "CLINICAL_OK" in lines


def docker_memory_gib():
    result = sr.capture(["docker", "info", "--format", "{{.MemTotal}}"])
    if result.returncode:
        raise RuntimeError("Docker memory limit unavailable")
    value = int(result.stdout.strip())
    if value <= 0:
        raise RuntimeError("Invalid Docker memory limit")
    return value / 1024**3


def print_status(root=ROOT):
    w, _, part = cache_paths(root)
    print("Neural model center - local only")
    for key, value in sr.readiness(root, adopt_local=False).items():
        print("{:<36} {}".format(key, value))
    state, _ = super_state(root)
    print("{:<36} {}".format("SuperSynth weights", state))
    for label, file in (("SuperSynth cache", w), ("Partial download", part), ("SynthSR host cache", sr.model_path(root))):
        try:
            if safe_path(file, root).is_file():
                print("{:<36} {:.1f} MiB".format(label, file.stat().st_size / 1024**2))
        except (OSError, RuntimeError):
            print(label + ": unreadable")
    print("Project drive free: {:.1f} GiB".format(shutil.disk_usage(root).free / 1024**3))
    if not sr.engine().startswith("RUNNING"):
        print("FreeSurfer 8.2 runtime / clinical weights: UNKNOWN (Docker unavailable)")
        return
    try:
        print("Docker Linux VM total RAM: {:.1f} GiB".format(docker_memory_gib()))
        try:
            isolated = isolated_super_id()
            print("SuperSynth Standalone EXP1:", "PRESENT (exact accepted image)" if isolated else "MISSING")
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            print("SuperSynth Standalone EXP1: UNVERIFIED:", error)
        image = runtime_id()
        print("FreeSurfer 8.2 shared runtime:", "PRESENT" if image else "MISSING")
        if image:
            super_ok, clinical_ok = probe_runtime(image)
            print("SuperSynth runtime:", "FILES PRESENT" if super_ok else "INCOMPLETE")
            print("Recon-all-clinical required weights:", "PRESENT in shared image" if clinical_ok else "INCOMPLETE")
        else:
            print("Historical FS8.2 clinical weights: NOT AVAILABLE (FS7.4.1 EXP2 is separate)")
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print("Runtime inspection unavailable:", error)
    print("Presence does not certify successful inference. Docker disk may be on another drive.")


def download_super(root=ROOT):
    state, _ = super_state(root)
    if state.startswith("DOWNLOADED"):
        print("SuperSynth cached weights already match recorded SHA-256.")
        return
    if state not in ("MISSING", "PARTIAL DOWNLOAD"):
        raise RuntimeError("Existing weight file is unverified; preserve it or explicitly delete cache")
    w, meta, part = [safe_path(p, root) for p in cache_paths(root)]
    w.parent.mkdir(parents=True, exist_ok=True)
    curl = shutil.which("curl.exe" if os.name == "nt" else "curl")
    if not curl:
        raise RuntimeError("curl is required")
    if shutil.disk_usage(root).free < MAX_BYTES:
        raise RuntimeError("Less than 2 GiB free on project drive")
    print("Downloading official SuperSynth weights; partial file is retained on interruption.", flush=True)
    with sr.download_lock(w.parent / ".download.lock"):
        if super_state(root)[0].startswith("DOWNLOADED"):
            return
        if w.exists() or meta.exists():
            raise RuntimeError("Unexpected existing weight/metadata; refusing overwrite")
        subprocess.run([curl, "-q", "--fail", "--location", "--proto", "=https",
                        "--proto-redir", "=https", "--retry", "3", "--max-filesize", str(MAX_BYTES),
                        "--continue-at", "-", "--output", str(part), URL], check=True)
        if not 100*1024**2 < part.stat().st_size <= MAX_BYTES:
            raise RuntimeError("Unexpected checkpoint size; preserved partial file")
        # Validate ZIP container and CRCs without executing the PyTorch pickle.
        with zipfile.ZipFile(part) as z:
            if not any(n.endswith("/data.pkl") for n in z.namelist()) or z.testzip() is not None:
                raise RuntimeError("Invalid PyTorch checkpoint archive")
        data = {"source": URL, "bytes": part.stat().st_size, "sha256": sr.digest(part),
                "verification": "Official HTTPS source, ZIP CRC, local SHA-256; no publisher hash available"}
        # Never describe a locally recorded digest as an upstream signature.
        tmp = meta.with_suffix(".tmp")
        safe_path(tmp, root)
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(part, w)
        os.replace(tmp, meta)
        print("SuperSynth local SHA-256:", data["sha256"])


def install_runtime():
    if runtime_id():
        print("Shared FreeSurfer 8.2 image already present.")
    else:
        print("Official image: 13.31 GB compressed; unpacked storage is substantially larger.")
        print("Check Docker Desktop disk image free space before proceeding.")
        if input("Type DOWNLOAD 8.2 to pull: ").strip() != "DOWNLOAD 8.2":
            print("Cancelled.")
            return
        subprocess.run(["docker", "pull", FS82], check=True)
    image = runtime_id()
    if not image:
        raise RuntimeError("Pinned runtime unavailable after pull")
    print("Runtime probe (SuperSynth, Recon-all-clinical):", probe_runtime(image))


def require_idle():
    result = sr.capture(["docker", "ps", "-q"])
    if result.returncode or result.stdout.strip():
        raise RuntimeError("Stop active containers before deleting model files; no files removed")


def remove_cache(kind, root=ROOT):
    if kind == "synthsr":
        paths = [sr.model_path(root)]
    elif kind == "supersynth":
        paths = list(cache_paths(root))
    else:
        raise ValueError("Unknown cache")
    paths = [safe_path(p, root) for p in paths]
    existing = [p for p in paths if p.exists()]
    if any(not p.is_file() for p in existing):
        raise RuntimeError("Unexpected directory in cache; nothing removed")
    print("Remove only the following model files (not MRI or results):")
    for p in existing:
        print(" ", p, p.stat().st_size, "bytes")
    if not existing or input("Type DELETE " + kind + " to confirm: ").strip() != "DELETE " + kind:
        print("Cancelled or nothing to remove.")
        return
    # Use the same lock as the downloader; do not delete an in-progress
    # partial download or weights being published by another launcher.
    lock = safe_path(paths[0].parent / ".download.lock", root)
    with sr.download_lock(lock):
        require_idle()
        for p in existing:
            safe_path(p, root).unlink(missing_ok=True)
    print("Cache removed. Existing inference outputs and calculations are unchanged.")
    if kind == "synthsr":
        print("Legacy SynthSR image can still contain the same weights. Explicitly preparing it can restore them.")


def remove_synthsr_image():
    image = sr.local_image(sr.DEFAULT_IMAGE)
    if not image:
        print("Dedicated default SynthSR image not present.")
        return
    sr.verify_runtime(image)
    print("Remove only dedicated image tag:", sr.DEFAULT_IMAGE)
    if input("Type DELETE IMAGE to confirm: ").strip() != "DELETE IMAGE":
        return
    require_idle()
    subprocess.run(["docker", "image", "rm", sr.DEFAULT_IMAGE], check=True)
    print("Image tag removed; shared layers may remain. No prune was performed.")



def inspect_image(ref):
    result = sr.capture(["docker", "image", "inspect", ref])
    if result.returncode:
        raise RuntimeError("Cannot inspect image: " + ref)
    rows = json.loads(result.stdout)
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise RuntimeError("Unexpected image metadata")
    return rows[0]


def check_offline(image, entrypoint, *args):
    result = sr.capture(sr.offline(image, entrypoint, *args), 120)
    if result.returncode:
        raise RuntimeError("Replacement smoke test failed: " + entrypoint)


def remove_fs82_image(root=ROOT):
    """Retire only the pinned full FS8.2 image; never remove containers, data or caches."""
    import mri_pipeline as pipeline
    security = sr.capture(["docker", "info", "--format", "{{json .SecurityOptions}}"])
    if security.returncode or "name=rootless" not in security.stdout:
        raise RuntimeError("FS8.2 removal requires the isolated rootless Docker engine")
    require_idle()
    old = runtime_id()
    fs7 = sr.local_image(pipeline.FS_IMAGE)
    standalone = isolated_super_id()
    r_image = sr.local_image(pipeline.R_IMAGE)
    if not fs7 or not fs7.startswith("sha256:10b6468cbd9f") or not standalone or not r_image:
        raise RuntimeError("Accepted FS7.4.1, standalone SuperSynth and R images are required")
    if len({fs7, standalone, r_image}) != 3 or old in {fs7, standalone, r_image}:
        raise RuntimeError("Replacement image identity conflict")
    if not super_state(root)[1]:
        raise RuntimeError("Verified local SuperSynth weights required")
    synthsr = sr.local_image(sr.image_name())
    if synthsr:
        if synthsr == old:
            raise RuntimeError("SynthSR image unexpectedly aliases FS8.2")
        sr.verify_runtime(synthsr)
    else:
        print("SynthSR runtime absent; prepare after disk release.")
    def smoke():
        check_offline(fs7, "bash", "-c", "set -e; command -v recon-all; command -v recon-all-clinical.sh; command -v mri_segstats; command -v mri_convert")
        exp1 = sibling("experiment_fs82_isolation")
        check_offline(standalone, exp1.PYTHON, "-c", "import torch, numpy, scipy, nibabel")
        check_offline(standalone, exp1.PYTHON, exp1.SCRIPT, "--help")
        check_offline(r_image, "Rscript", "--version")
        if synthsr:
            sr.verify_runtime(synthsr)
    smoke()
    if not old:
        print("Pinned FS8.2 absent; replacement smoke tests passed. No deletion.")
        return
    info = inspect_image(old)
    if info.get("Id") != old:
        raise RuntimeError("FS8.2 image identity mismatch")
    old_layers = set(info["RootFS"]["Layers"])
    new_layers = set(inspect_image(standalone)["RootFS"]["Layers"])
    if not old_layers or not new_layers or old_layers & new_layers:
        raise RuntimeError("Standalone layer independence not established")
    tags = info.get("RepoTags") or []
    digests = info.get("RepoDigests") or []
    if set(tags)-{"freesurfer/freesurfer:8.2.0"} or set(digests)-{FS82} or FS82 not in digests:
        raise RuntimeError("Unexpected FS8.2 aliases; review manually, no deletion")
    containers = sr.capture(["docker", "ps", "-aq", "--filter", "ancestor="+old])
    if containers.returncode or containers.stdout.strip():
        raise RuntimeError("FS8.2 has container references; no deletion")
    if input("Type DELETE FS82 to remove only this pinned image: ").strip() != "DELETE FS82":
        print("Cancelled.")
        return
    docker_root = sr.capture(["docker", "info", "--format", "{{.DockerRootDir}}"])
    if docker_root.returncode or not Path(docker_root.stdout.strip()).is_absolute():
        raise RuntimeError("Cannot identify Docker disk")
    disk = Path(docker_root.stdout.strip())
    before = shutil.disk_usage(disk).free
    print("Recovery: docker pull "+FS82, "image ID:", old, "tags:", tags, flush=True)
    print("Before: Docker free bytes:", before, flush=True)
    require_idle()
    if runtime_id() != old or any(sr.local_image(t) != old for t in tags) or inspect_image(old)!=info:
        raise RuntimeError("FS8.2 reference changed; no deletion")
    # Explicit approved aliases only, no force and no global prune.
    # A tag removal can also remove its digest; recheck before each call.
    for ref in [*tags, FS82]:
        if sr.local_image(ref) == old:
            subprocess.run(["docker", "image", "rm", "--no-prune", ref], check=True)
    if sr.local_image(old) is not None:
        raise RuntimeError("FS8.2 image still exists; inspect references, do not force removal")
    if sr.local_image(pipeline.FS_IMAGE)!=fs7 or isolated_super_id()!=standalone or sr.local_image(pipeline.R_IMAGE)!=r_image or (synthsr and sr.local_image(sr.image_name())!=synthsr):
        raise RuntimeError("Replacement image identity changed")
    smoke()
    after = shutil.disk_usage(disk).free
    print("After: Docker free bytes:", after, "reclaimed bytes:", after-before)
    print("FS82_REMOVED; replacement smoke passed. Reports, MRI and caches untouched.")


def cloud_snapshot(root=ROOT):
    """Read-only inventory; Docker logical image sizes and actual host file bytes."""
    engine = sr.engine()
    rows = {}
    def image_row(key, ref, expected=None):
        rows[key] = {"state":"unknown","bytes":None}
        if not engine.startswith("RUNNING"):
            return
        try:
            image = sr.local_image(ref)
            if not image:
                rows[key]["state"] = "missing"
                return
            info = inspect_image(image)
            size = info.get("Size")
            rows[key] = {"state":"present" if expected is None or expected==image else "unverified",
                         "bytes":size if type(size) is int and size>0 else None}
        except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):
            pass
    def weight_row(key, path, status, partial=None):
        try:
            p = safe_path(path, root)
            size = p.stat().st_size if p.is_file() else None
            if partial is not None:
                part = safe_path(partial, root)
                if part.is_file():
                    size = (size or 0)+part.stat().st_size
                    if status=="missing": status="partial"
            rows[key] = {"state":status,"bytes":size}
        except (OSError,ValueError,RuntimeError):
            rows[key] = {"state":"unknown","bytes":None}
    image_row("super_image", ISOLATED_SUPER_TAG, ISOLATED_SUPER_ID)
    image_row("fs82_image", FS82)
    image_row("fs74_image", os.environ.get("PACNI_FS_IMAGE","freesurfer/freesurfer:7.4.1"))
    image_row("synth_image", sr.image_name())
    image_row("r_image", os.environ.get("PACNI_R_IMAGE","dunedinpacni-r:local"))
    w, _, part = cache_paths(root)
    super_status, digest = super_state(root)
    weight_row("super_weights", w, "present" if digest else "missing" if super_status=="MISSING" else "partial" if super_status=="PARTIAL DOWNLOAD" else "unverified", part)
    p = sr.model_path(root)
    ss = sr.cache_state(root)
    weight_row("synth_weights", p, "present" if ss=="VERIFIED" else "missing" if ss=="MISSING" else "unverified", p.parent/"models.zip.part")
    return {"version":1,"engine":engine,"free_bytes":shutil.disk_usage(root).free,
            "rows":rows,"synth_default":sr.image_name()==sr.DEFAULT_IMAGE}


def print_cloud_snapshot():
    print("MODEL_INVENTORY "+json.dumps(cloud_snapshot(),ensure_ascii=False),flush=True)


def restore_fs82_image():
    """Restore only the historical image; does not enable retired calculation methods."""
    if not runtime_id():
        result = sr.capture(["docker","info","--format","{{.DockerRootDir}}"])
        path = Path(result.stdout.strip())
        if result.returncode or not path.is_absolute() or shutil.disk_usage(path).free < 50*1024**3:
            raise RuntimeError("Need at least 50 GiB free on Docker storage to restore FS8.2")
    install_runtime()


def menu():
    while True:
        print_status()
        print("\n1. Refresh\n2. Download/prepare SynthSR v2\n3. Download SuperSynth weights")
        print("4. Install shared FreeSurfer 8.2 runtime (also Recon-all-clinical)")
        print("5. Delete SynthSR host weights\n6. Delete SuperSynth host weights")
        print("7. Remove dedicated SynthSR Docker image\n0. Back to patients")
        pick = input("Choose model action: ").strip()
        if pick == "0":
            return
        try:
            if pick == "2":
                sr.prepare()
            elif pick == "3":
                if input("Type DOWNLOAD to fetch official SuperSynth checkpoint: ").strip() == "DOWNLOAD":
                    download_super()
            elif pick == "4":
                install_runtime()
            elif pick == "5":
                remove_cache("synthsr")
            elif pick == "6":
                remove_cache("supersynth")
            elif pick == "7":
                remove_synthsr_image()
            elif pick == "1":
                continue
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
            print("ERROR:", error)
        input("Press Enter to continue: ")


if __name__ == "__main__":
    menu()
