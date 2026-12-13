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
import zipfile
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL_REF = "04ab5548f4609c2b44ca51b3f4bc319b585dafa7"
MODEL_SHA = "a472f776e7b33b5ea6e10c801f55fee488f1477a208b3e6998dc1aec1d9c5f8b"
MODEL_NAME = "synthsr_v20_230130.h5"
LEGACY_MODEL = "/opt/py_synthsr/py_synthsr/models/" + MODEL_NAME
MOUNT_MODEL = "/pacni-model.h5"
DEFAULT_IMAGE = "biodata-synthsr:04ab5548"
MODEL_URL = "https://osf.io/download/jqdcm/"
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
MAX_MODEL_BYTES = 256 * 1024 * 1024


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


@contextmanager
def download_lock(path):
    """Cross-process lock; the OS releases it even after an interrupted process."""
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise RuntimeErrorLocal("Invalid SynthSR download lock path")
    with path.open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as e:
                raise RuntimeErrorLocal("Another SynthSR download is running") from e
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as e:
                raise RuntimeErrorLocal("Another SynthSR download is running") from e
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def fetch_archive(part):
    """Persist partial bytes across retries and application restarts."""
    if part.is_symlink() or (part.exists() and not part.is_file()):
        raise RuntimeErrorLocal("Invalid SynthSR partial archive path")
    if part.exists() and part.stat().st_size > MAX_ARCHIVE_BYTES:
        raise RuntimeErrorLocal("SynthSR partial archive exceeds size limit; review it")
    if zipfile.is_zipfile(part):
        return
    curl = shutil.which("curl.exe" if os.name == "nt" else "curl")
    if not curl:
        raise RuntimeErrorLocal("curl is required for first-time SynthSR model download")
    reset = False
    for attempt in range(3):
        offset = part.stat().st_size if part.exists() else 0
        print("Downloading SynthSR archive (attempt {}/3, retained {} bytes)"
              .format(attempt + 1, offset), flush=True)
        args = [curl, "-q", "--fail", "--location", "--proto", "=https",
                "--proto-redir", "=https", "--connect-timeout", "20",
                "--speed-limit", "1024", "--speed-time", "60",
                "--max-filesize", str(MAX_ARCHIVE_BYTES),
                "--output", str(part), "--write-out", "%{http_code}"]
        if offset:
            args += ["--continue-at", "-"]
        result = subprocess.run(args + [MODEL_URL], stdout=subprocess.PIPE,
                                text=True, errors="replace", check=False)
        if part.exists() and part.stat().st_size > MAX_ARCHIVE_BYTES:
            raise RuntimeErrorLocal("SynthSR download exceeds size limit; review partial archive")
        if result.returncode == 0:
            if zipfile.is_zipfile(part):
                return
            part.unlink(missing_ok=True)
            raise RuntimeErrorLocal("Downloaded SynthSR archive is not a ZIP; retry setup")
        if offset and not reset and (result.returncode in (33, 36)
                                     or result.stdout.strip() == "416"):
            # A server may refuse ranges. Restart once, never append a full
            # response to an existing partial archive.
            print("Server refused resume; restarting archive once.", flush=True)
            part.unlink(missing_ok=True)
            reset = True
    raise RuntimeErrorLocal("SynthSR download interrupted; partial archive retained. Repeat option 11 to resume.")


def download_model(root=ROOT):
    """Fetch outside Docker, extract one pinned member, publish only verified bytes."""
    state = cache_state(root)
    if state == "VERIFIED":
        return
    if state != "MISSING":
        raise RuntimeErrorLocal("Local SynthSR weights invalid/unreadable; preserve for review")
    p = model_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    part = p.parent / "models.zip.part"
    with download_lock(p.parent / ".download.lock"):
        state = cache_state(root)
        if state == "VERIFIED":
            return
        if state != "MISSING":
            raise RuntimeErrorLocal("Local SynthSR weights changed; preserve for review")
        print("MODEL_STAGE download", flush=True)
        fetch_archive(part)
        print("MODEL_STAGE weights-verify", flush=True)
        fd, name = tempfile.mkstemp(prefix=".download-", suffix=".tmp", dir=p.parent)
        os.close(fd)
        tmp = Path(name)
        try:
            try:
                with zipfile.ZipFile(part) as archive:
                    members = [m for m in archive.infolist()
                               if not m.is_dir() and m.filename.rsplit("/", 1)[-1] == MODEL_NAME]
                    if len(members) != 1 or not 0 < members[0].file_size <= MAX_MODEL_BYTES:
                        raise RuntimeErrorLocal("Unexpected SynthSR model archive contents")
                    with archive.open(members[0]) as source, tmp.open("wb") as target:
                        shutil.copyfileobj(source, target, 1024 * 1024)
                if digest(tmp) != MODEL_SHA:
                    raise RuntimeErrorLocal("Downloaded SynthSR weights failed SHA-256 verification")
            except (zipfile.BadZipFile, RuntimeErrorLocal, RuntimeError, NotImplementedError) as e:
                # A completed but invalid archive cannot be resumed safely.
                part.unlink(missing_ok=True)
                raise RuntimeErrorLocal("Rejected SynthSR archive: " + str(e)) from e
            state = cache_state(root)
            if state == "MISSING":
                os.replace(tmp, p)
            elif state != "VERIFIED":
                raise RuntimeErrorLocal("Local model cache changed during download; preserved")
            part.unlink(missing_ok=True)
        finally:
            tmp.unlink(missing_ok=True)
    print("Downloaded SynthSR weights verified (SHA-256).", flush=True)


def prepare_image(root=ROOT, tag=None):
    """Explicit image-only setup; never download, adopt or modify model weights."""
    tag = tag or image_name()
    if not engine().startswith("RUNNING"):
        raise RuntimeErrorLocal("Docker Linux Engine unavailable")
    image = local_image(tag)
    if image is None:
        print("MODEL_STAGE build", flush=True)
        subprocess.run(["docker", "build", "--build-arg", "INCLUDE_MODEL=0",
                        "-t", tag, "-f", str(root / "docker" / "Dockerfile.synthsr"),
                        str(root)], check=True)
        image = local_image(tag)
        if image is None:
            raise RuntimeErrorLocal("SynthSR image not found after build")
    print("MODEL_STAGE runtime-verify", flush=True)
    verify_runtime(image)
    return image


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
    if state == "MISSING":
        download_model(root)
    if cache_state(root) != "VERIFIED":
        raise RuntimeErrorLocal("SynthSR weight verification failed before runtime setup")
    if image is None:
        print("Building SynthSR runtime using verified local weights.", flush=True)
        print("MODEL_STAGE build", flush=True)
        subprocess.run(["docker", "build", "--build-arg", "INCLUDE_MODEL=0",
                        "-t", tag, "-f", str(root / "docker" / "Dockerfile.synthsr"),
                        str(root)], check=True)
        image = local_image(tag)
        if image is None:
            raise RuntimeErrorLocal("SynthSR image not found after build")
        verify_runtime(image)
    if cache_state(root) != "VERIFIED":
        raise RuntimeErrorLocal("SynthSR weight verification failed")
    print("MODEL_STAGE runtime-verify", flush=True)
    print("Using verified local SynthSR weights; inference is offline.", flush=True)
    return image, model_path(root).resolve()


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("status", "status-readonly", "prepare"):
        print("Usage: synthsr_runtime.py status|status-readonly|prepare", file=sys.stderr)
        return 2
    if sys.argv[1] in ("status", "status-readonly"):
        print("Local environment readiness (no downloads)")
        print("{:<28} {}".format("Component", "Status"))
        print("-" * 70)
        for key, value in readiness(adopt_local=sys.argv[1] == "status").items():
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
