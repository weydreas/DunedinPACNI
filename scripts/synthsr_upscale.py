"""Explicit, local SynthSR upscaling of ONE source series per existing MRI study.

The synthetic T1 is a derivative, NOT a second acquisition. The Docker image
is an independent CPU SynthSR environment. No MRI content is sent to a server.
"""
from __future__ import annotations

import gzip
import hashlib
import importlib.util
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path


def safe_print(*parts, **options):
    """Display paths safely even in Windows sessions with legacy code pages."""
    try:
        print(*parts, **options)
    except UnicodeEncodeError:
        enc = sys.stdout.encoding or "ascii"
        text = " ".join(str(part) for part in parts)
        fallback = text.encode(enc, errors="backslashreplace").decode(enc)
        print(fallback, **options)

ROOT = Path(__file__).resolve().parents[1]
MRI = Path(os.environ.get("PACNI_MRI_ROOT", str(ROOT / "MRI"))).resolve()
IMPORTS = ROOT / "work" / "imports"
UPSCALED = ROOT / "work" / "upscaled"
# Load alongside this script even when imported dynamically by the pipeline.
_runtime_spec = importlib.util.spec_from_file_location(
    "synthsr_runtime", Path(__file__).resolve().with_name("synthsr_runtime.py"))
runtime = importlib.util.module_from_spec(_runtime_spec)
_runtime_spec.loader.exec_module(runtime)
SYNTHSR_REF = runtime.MODEL_REF
SYNTHSR_MODEL_SHA256 = runtime.MODEL_SHA
SYNTHSR_IMAGE = runtime.image_name()
WARNING = (
    "WARNING: SYNTHETIC RESEARCH IMAGE. SynthSR predicts missing anatomy "
    "using a learned brain model; this is NOT a measured or diagnostically "
    "reliable MRI. Lesions can be inpainted as healthy tissue. "
    "NEVER use the synthetic image to exclude pathology or replace a "
    "radiologist's reading of the ORIGINAL images."
)
UNSUITABLE = re.compile(
    r"(?i)(tof|angio|mra|dwi|adc|diffusion|locali[sz]er|scout|survey|"
    r"perfusion|b0|fieldmap|mip)"
)


class UpscaleError(RuntimeError):
    pass


def study_id(study):
    slug = re.sub(r"[^A-Za-z0-9_]", "_", study.name)[:30] or "scan"
    namespace = os.environ.get("PACNI_PATIENT_ID", "")
    if namespace and not re.fullmatch(r"p_[0-9a-f]{32}", namespace):
        raise ValueError("Invalid PACNI_PATIENT_ID")
    identity = (namespace + ":" if namespace else "") + study.name
    return "pacni_" + slug + "_" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:10]


def storage(study):
    return UPSCALED / study_id(study)


def nifti_info(path):
    opener = gzip.open if path.name.lower().endswith(".gz") else open
    try:
        with opener(path, "rb") as f:
            header = f.read(352)
        if len(header) < 348:
            return None
        endian = "<" if struct.unpack("<I", header[:4])[0] == 348 else ">"
        if struct.unpack(endian + "I", header[:4])[0] != 348:
            return None
        dims = struct.unpack(endian + "8h", header[40:56])
        pix = struct.unpack(endian + "8f", header[76:108])
        if dims[0] < 3 or any(d < 1 for d in dims[1:4]):
            return None
        return {"shape": list(dims[1:4]), "volumes": dims[4] if dims[0] >= 4 else 1,
                "voxel_mm": [round(abs(v), 3) for v in pix[1:4]]}
    except (OSError, EOFError, struct.error, ValueError):
        return None


def file_hash(path):
    checksum = hashlib.sha256()
    with path.open("rb") as inp:
        for block in iter(lambda: inp.read(1024 * 1024), b""):
            checksum.update(block)
    return checksum.hexdigest()


def converted_dir(study):
    return IMPORTS / study_id(study) / "converted"


def candidates(study):
    """Only local image files physically under this study or its DICOM conversion."""
    sources = []
    for p in sorted(study.iterdir()):
        if p.is_file() and not p.is_symlink() and p.name.lower().endswith((".nii", ".nii.gz")):
            sources.append((p, "Original study NIfTI", None))
    manifest_path = converted_dir(study).parent / "series-manifest.json"
    if manifest_path.is_file() and not manifest_path.is_symlink():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("study") != study.name or not isinstance(manifest.get("series"), list):
            raise UpscaleError("DICOM conversion manifest does not match this study")
        for item in manifest["series"]:
            filename = item.get("file")
            if not isinstance(filename, str) or Path(filename).name != filename:
                raise UpscaleError("Invalid converted image filename in manifest")
            p = converted_dir(study) / filename
            if p.is_file() and not p.is_symlink() and p.name.lower().endswith((".nii", ".nii.gz")):
                sources.append((p, str(item.get("description") or filename), item.get("status")))
    good = []
    for p, label, kind in sources:
        info = nifti_info(p)
        if not info or info["volumes"] != 1 or min(info["shape"]) < 8:
            continue
        extent = [a * b for a, b in zip(info["shape"], info["voxel_mm"])]
        if min(extent) < 90:
            # A tiny pituitary-focused or localizer volume does not establish
            # a whole-brain scan; this is a *screening* rule, not proof of coverage.
            continue
        if UNSUITABLE.search(label) or kind == "NOT_T1" and UNSUITABLE.search(p.name):
            continue
        good.append({"path": p, "label": label, "kind": kind,
                     "nifti": info, "extent_mm": extent})
    return good


def read_index(study, verify_source=True, path=None):
    path = path if path is not None else storage(study) / "index.json"
    if not path.is_file() or path.is_symlink():
        return None
    try:
        index = json.loads(path.read_text(encoding="utf-8"))
        if (index.get("study") != study.name
                or index.get("model_ref") != SYNTHSR_REF
                or index.get("model_sha256") != SYNTHSR_MODEL_SHA256):
            return None
        if not re.fullmatch(r"[0-9a-f]{64}", index.get("source_sha256", "")):
            return None
        source = (ROOT / index["source_relative"]).resolve()
        dest = (ROOT / index["output_relative"]).resolve()
        valid_roots = [study.resolve(), converted_dir(study).resolve()]
        if not any(source.is_relative_to(base) for base in valid_roots):
            return None
        if dest != (storage(study) / index["source_sha256"][:16] / "T1_synthsr.nii.gz").resolve():
            return None
        if source.is_symlink() or dest.is_symlink() or not source.is_file() or not dest.is_file():
            return None
        if verify_source and file_hash(source) != index["source_sha256"]:
            return None
        if not dest.stat().st_size or file_hash(dest) != index["output_sha256"]:
            return None
        info = nifti_info(dest)
        if not info or info["volumes"] != 1 or not all(.9 <= v <= 1.1 for v in info["voxel_mm"]):
            return None
        return dict(index, source_path=source, output_path=dest)
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None


def write_record(path, record):
    """Atomic pointer replacement; do not remove or rewrite any image."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".index-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(record, file, ensure_ascii=False, indent=2)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def plain_record(index):
    return {k: v for k, v in index.items() if k not in ("source_path", "output_path")}


def archive_index(study, index):
    """Persist full verified derivative metadata before switching active pointer."""
    if index is None:
        return
    path = storage(study) / index["source_sha256"][:16] / "derivative.json"
    if path.exists():
        saved = read_index(study, path=path)
        if not saved or any(saved.get(k) != index.get(k) for k in
                           ("source_sha256", "output_sha256", "model_ref", "model_sha256")):
            raise UpscaleError("Existing derivative manifest conflicts; refusing to overwrite")
        return
    write_record(path, plain_record(index))


def verified_variants(study):
    """Read historical manifests, including the active pre-upgrade index."""
    records = {}
    active = read_index(study)
    if active:
        records[active["source_sha256"]] = active
    store = storage(study)
    if store.is_dir() and not store.is_symlink():
        for path in sorted(store.glob("*/derivative.json")):
            if path.parent.is_symlink() or not re.fullmatch(r"[0-9a-f]{16}", path.parent.name):
                continue
            item = read_index(study, path=path)
            if item and item["source_sha256"][:16] == path.parent.name:
                records.setdefault(item["source_sha256"], item)
    return list(records.values())


def activate_variant(study, index):
    # Revalidate from disk, never trust arbitrary caller paths.
    for saved in verified_variants(study):
        if saved["source_sha256"] == index["source_sha256"]:
            active = read_index(study)
            if active is None and (storage(study) / "index.json").exists():
                raise UpscaleError("Active manifest is invalid; refusing to replace it")
            archive_index(study, active)
            archive_index(study, saved)
            write_record(storage(study) / "index.json", plain_record(saved))
            return saved["output_path"]
    raise UpscaleError("Derivative not verified; no selection changed")


def choose_variant(study, input_fn=input):
    options = verified_variants(study)
    if not options:
        raise UpscaleError("No verified synthetic variant. Generate one using option 11.")
    safe_print("Verified existing SynthSR variants (no computation):")
    for i, item in enumerate(options, 1):
        safe_print(f'{i}. {item.get("source_description", "unknown series")} '
                   f'{item.get("source_geometry", {}).get("voxel_mm", "?")} mm '
                   f'[{item["source_sha256"][:16]}]')
    raw = input_fn("Select variant number (Enter cancels): ").strip()
    if not raw:
        return
    if not raw.isdecimal() or not 1 <= int(raw) <= len(options):
        raise UpscaleError("Invalid variant; selection unchanged")
    safe_print("Selected existing derivative:", activate_variant(study, options[int(raw)-1]))


def eligible_study(study):
    if not study.is_dir() or study.is_symlink() or study.parent.resolve() != MRI.resolve():
        raise UpscaleError("Only immediate original MRI/<study> folders are supported")


def upscale(study, input_fn=input, run_fn=None):
    eligible_study(study)
    safe_print("\n" + WARNING + "\n", flush=True)
    options = candidates(study)
    if not options:
        raise UpscaleError(
            "No plausible whole-brain NIfTI series found. Run Stage 0 to convert "
            "the original DICOM folders (conversion may report no suitable native 3D T1). "
            "Do not try to synthesize a missing field of view."
        )
    safe_print("Source series for this SAME MRI study:")
    for i, item in enumerate(options, 1):
        safe_print(f'{i}. {item["label"]} [{item["kind"] or "NIfTI"}] '
              f'{item["nifti"]["shape"]} voxels '
              f'{item["nifti"]["voxel_mm"]} mm')
    raw = input_fn("Select a series number (Enter cancels): ").strip()
    if not raw.isdecimal() or not (1 <= int(raw) <= len(options)):
        raise UpscaleError("Upscaling cancelled; no images changed")
    source = options[int(raw) - 1]
    safe_print("Selected:", source["label"])
    safe_print("Check whole-brain coverage visually, if possible.")
    if input_fn("Type UPSCALE to generate synthetic anatomy: ").strip() != "UPSCALE":
        raise UpscaleError("No operator confirmation; nothing generated")
    p = source["path"]
    source_sha = file_hash(p)
    previous = read_index(study)
    if previous is None and (storage(study) / "index.json").exists():
        raise UpscaleError("Active derivative manifest is invalid; refusing to replace it")
    archive_index(study, previous)
    for existing in verified_variants(study):
        if existing["source_sha256"] == source_sha:
            result = activate_variant(study, existing)
            safe_print("Already upscaled; reusing:", result)
            return result
    # FreeSurfer's legacy subject ID uses eight hash characters. Fail closed
    # on a prefix collision rather than accidentally reusing another subject.
    if any(item["source_sha256"][:8] == source_sha[:8]
           for item in verified_variants(study)):
        raise UpscaleError("Source ID prefix collision; refusing to overwrite reconstruction")

    target_dir = storage(study) / source_sha[:16]
    output = target_dir / "T1_synthsr.nii.gz"
    # Do not destroy existing derived output. The operator must inspect it.
    if output.exists():
        raise UpscaleError(
            "An older derivative already exists for this source: " + str(output) +
            ". Refusing to overwrite it; inspect index.json."
        )
    if shutil.which("docker") is None and run_fn is None:
        raise UpscaleError("Docker Desktop/CLI is required for SynthSR")
    if run_fn is None:
        spec = importlib.util.spec_from_file_location(
            "console_output", Path(__file__).resolve().with_name("console_output.py"))
        console = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(console)
        runner = lambda args: console.run_logged(args, ROOT / "work" / "command-logs", "SynthSR")
    else:
        runner = run_fn
    image_id, weights = runtime.prepare(ROOT, SYNTHSR_IMAGE)
    target_dir.mkdir(parents=True, exist_ok=True)
    # Do not copy the original source. Bind-mount it read-only instead.
    input_name = "/source.nii.gz" if p.name.lower().endswith(".nii.gz") else "/source.nii"
    runner([
        "docker", "run", "--rm", "--pull", "never", "--network", "none",
        "--mount", "type=bind,source=" + str(p.resolve()) + ",target=" + input_name + ",readonly",
        "--mount", "type=bind,source=" + str(target_dir.resolve()) + ",target=/output",
        "--mount", "type=bind,source=" + str(weights) + ",target=" + runtime.MOUNT_MODEL + ",readonly",
        image_id, "--model", runtime.MOUNT_MODEL,
        "--i", input_name, "--o", "/output/T1_synthsr.nii.gz",
        "--cpu", "--threads", str(min(os.cpu_count() or 2, 8))
    ])
    info = nifti_info(output) if output.is_file() else None
    if not info or info["volumes"] != 1 or not all(.9 <= v <= 1.1 for v in info["voxel_mm"]):
        raise UpscaleError(
            "SynthSR did not create a valid 1mm isotropic NIfTI; "
            "no upscaled marker was recorded. Check Docker logs."
        )
    history = []
    if previous:
        history = previous.get("history", [])
        history.append({"source_relative": previous["source_relative"],
                        "output_relative": previous["output_relative"],
                        "source_sha256": previous["source_sha256"]})
    record = {
        "schema_version": 1, "study": study.name, "method": "SynthSR",
        "model_ref": SYNTHSR_REF, "model_family": "SynthSR v2 January 2023",
        "model_sha256": SYNTHSR_MODEL_SHA256,
        "docker_image": SYNTHSR_IMAGE, "docker_image_id": image_id, "synthetic": True,
        "source_relative": p.relative_to(ROOT).as_posix(),
        "source_sha256": source_sha,
        "source_description": source["label"],
        "source_geometry": source["nifti"],
        "output_relative": output.relative_to(ROOT).as_posix(),
        "output_sha256": file_hash(output), "output_geometry": info,
        "history": history,
        "warning": WARNING,
    }
    store = storage(study)
    store.mkdir(parents=True, exist_ok=True)
    write_record(target_dir / "derivative.json", record)
    write_record(store / "index.json", record)
    safe_print("[UPSCALED] (derived; not a new MRI acquisition):", output)
    safe_print("Original remains untouched:", p)
    safe_print(WARNING)
    return output
