"""Local SynthSR model store; adopt legacy image weights without any download.

The immutable image ID and pinned SHA256 are used for each inference.
Status checks never pull/build an image, download weights or access MRI data.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL_REF = "04ab5548f4609c2b44ca51b3f4bc319b585dafa7"
MODEL_SHA = "a472f776e7b33b5ea6e10c801f55fee488f1477a208b3e6998dc1aec1d9c5f8b"
MODEL_NAME = "synthsr_v20_230130.h5"
LEGACY_MODEL = "/opt/py_synthsr/py_synthsr/models/" + MODEL_NAME
MOUNT_MODEL = "/pacni-model.h5"
DEFAULT_IMAGE = "biodata-synthsr:04ab5548"


class RuntimeErrorLocal(RuntimeError):
    pass


def image_name():
    return os.environ.get("PACNI_SYNTHSR_IMAGE", DEFAULT_IMAGE)


def model_path(root=ROOT):
    return root / "models" / "synthsr" / MODEL_SHA / MODEL_NAME


def digest(path):
    with path.open("rb") as f:
        h = hashlib.sha256()
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def cache_state(root=ROOT):
    p = model_path(root)
    if p.is_symlink() or any(q.is_symlink() for q in (p.parent, p.parent.parent, p.parent.parent.parent)):
        return "INVALID"
    if not p.exists():
        return "MISSING"
    try:
        return "VERIFIED" if p.is_file() and digest(p) == MODEL_SHA else "INVALID"
    except OSError:
        return "UNREADABLE"


def capture(args, timeout=25):
    try:
        return subprocess.run(args, capture_output=True, text=True,
                              errors="replace", timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeErrorLocal("Docker probe unavailable: " + type(e).__name__) from None


def engine():
    if not shutil.which("docker"):
        return "CLI MISSING"
    try:
        r = capture(["docker", "info", "--format", "{{.OSType}}|{{.ServerVersion}}"])
    except RuntimeErrorLocal:
        return "UNREACHABLE"
    if r.returncode or not r.stdout.strip():
        return "UNREACHABLE"
    os_type, sep, version = r.stdout.strip().partition("|")
    if os_type == "linux" and sep and version.strip():
        return "RUNNING (Linux " + version.strip() + ")"
    return "NOT LINUX / UNKNOWN"


def local_image(tag):
    r = capture(["docker", "image", "inspect", "--format", "{{.Id}}", tag])
    if r.returncode:
        if re.search(r"no such (image|object)", r.stderr, re.IGNORECASE):
            return None
        raise RuntimeErrorLocal("Cannot inspect local SynthSR image; no build attempted")
    image_id = r.stdout.strip()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
        raise RuntimeErrorLocal("Unexpected Docker image identity")
    return image_id


def offline(image, entrypoint, *args):
    return ["docker", "run", "--rm", "--pull", "never", "--network", "none",
            "--entrypoint", entrypoint, image, *args]


def verify_runtime(image):
    r = capture(offline(image, "git", "-C", "/opt/py_synthsr", "rev-parse", "HEAD"), 60)
    if r.returncode or r.stdout.strip() != MODEL_REF:
        raise RuntimeErrorLocal("SynthSR image source revision does not match pinned revision")


def legacy_has_model(image):
    r = capture(offline(image, "test", "-f", LEGACY_MODEL), 60)
    if r.returncode not in (0, 1):
        raise RuntimeErrorLocal("Could not inspect legacy model in local image")
    return r.returncode == 0


def adopt(image, root=ROOT):
    """Extract exactly one pinned weight file, atomically, from a local image."""
    state = cache_state(root)
    if state == "VERIFIED":
        return True
    if state != "MISSING":
        raise RuntimeErrorLocal("Local model cache invalid/unreadable; preserve it for review")
    verify_runtime(image)
    if not legacy_has_model(image):
        return False
    p = model_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    # Unique temporary file in destination directory for atomic publication.
    fd, name = tempfile.mkstemp(prefix=".adopt-", suffix=".tmp", dir=p.parent)
    os.close(fd)
    tmp = Path(name)
    try:
        with tmp.open("wb") as out:
            result = subprocess.run(offline(image, "cat", LEGACY_MODEL), stdout=out,
                                    stderr=subprocess.PIPE, timeout=180, check=False)
        if result.returncode or digest(tmp) != MODEL_SHA:
            raise RuntimeErrorLocal("Legacy image weights failed SHA-256 verification; nothing imported")
        state = cache_state(root)
        if state == "MISSING":
            os.replace(tmp, p)
        elif state != "VERIFIED":
            raise RuntimeErrorLocal("Local model cache changed during adoption; preserved")
        return True
    finally:
        tmp.unlink(missing_ok=True)


def readiness(root=ROOT, adopt_local=False, tag=None):
    """Startup checks: optional one-time local migration, never network/build."""
    tag = tag or image_name()
    docker = engine()
    weights = cache_state(root)
    image_status = "UNKNOWN (engine unavailable)"
    if docker.startswith("RUNNING"):
        try:
            image = local_image(tag)
            if image is None:
                image_status = "MISSING"
            else:
                image_status = "PRESENT (runtime checked on use)"
                if adopt_local and weights == "MISSING":
                    if adopt(image, root):
                        weights = "VERIFIED"
                        image_status = "PRESENT (legacy weights adopted)"
                    else:
                        weights = "MISSING (image has no embedded weights)"
        except (RuntimeErrorLocal, OSError, subprocess.SubprocessError):
            image_status = "CHECK / ADOPTION FAILED"
            weights = cache_state(root)
            if weights == "MISSING":
                weights = "NOT VERIFIED (adoption failed)"
    return {"Docker Linux Engine": docker, "SynthSR image": image_status,
            "SynthSR weights (SHA-256)": weights}


def prepare(root=ROOT, tag=None):
    """Only explicit inference/setup may build/download; reuse local weights."""
    tag = tag or image_name()
    if not engine().startswith("RUNNING"):
        raise RuntimeErrorLocal("Docker Linux Engine unavailable; start Docker Desktop first")
    state = cache_state(root)
    if state not in ("MISSING", "VERIFIED"):
        raise RuntimeErrorLocal("Local SynthSR weights invalid/unreadable; preserve for review")
    image = local_image(tag)
    if image is not None:
        verify_runtime(image)
        if state == "MISSING" and adopt(image, root):
            state = "VERIFIED"
            print("Adopted existing SynthSR weights into local model store.", flush=True)
    if image is None or state == "MISSING":
        # A local verified cache permits rebuilding dependencies WITHOUT
        # downloading weights; an absent cache permits first-time model setup.
        print("Building SynthSR runtime" + (" using local weights." if state == "VERIFIED"
              else " and downloading pinned weights for first-time setup."), flush=True)
        subprocess.run(["docker", "build", "--build-arg",
                        "INCLUDE_MODEL=" + ("0" if state == "VERIFIED" else "1"),
                        "-t", tag, "-f", str(root / "docker" / "Dockerfile.synthsr"),
                        str(root)], check=True)
        image = local_image(tag)
        if image is None:
            raise RuntimeErrorLocal("SynthSR image not found after build")
        verify_runtime(image)
        if state == "MISSING" and not adopt(image, root):
            raise RuntimeErrorLocal("Built image has no verified SynthSR weights")
    if cache_state(root) != "VERIFIED":
        raise RuntimeErrorLocal("SynthSR weight verification failed")
    print("Using verified local SynthSR weights; inference is offline.", flush=True)
    return image, model_path(root).resolve()


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("status", "prepare"):
        print("Usage: synthsr_runtime.py status|prepare", file=sys.stderr)
        return 2
    if sys.argv[1] == "status":
        print("Local environment readiness (no downloads)")
        print("{:<28} {}".format("Component", "Status"))
        print("-" * 70)
        for key, value in readiness(adopt_local=True).items():
            print("{:<28} {}".format(key, value))
        return 0
    try:
        prepare()
        return 0
    except (RuntimeErrorLocal, OSError, subprocess.SubprocessError) as e:
        print("ERROR:", e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
