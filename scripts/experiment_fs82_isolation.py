"""Private VDS experiment: flatten a reduced, exact FS8.2-derived Python runtime.

No patient files, host mounts, downloads, image pruning or production changes.
The source is required only during construction. This is not a distributable
image: upstream license terms and Python 3.8 EOL still apply.
"""
import argparse
import json
import os
import posixpath
import shutil
import subprocess
import tarfile
import uuid
from pathlib import Path

SOURCE = "sha256:5648104ca75a24f6ee5a8786146f99b405c2bda1da12bff723a15056da8ddf6b"
TAG = "dunedinpacni-supersynth:fs82-isolated-exp1"
FS = "usr/local/freesurfer"
HOME = FS + "/8.2.0-1"
PYTHON = "/" + HOME + "/python/bin/python3"
SCRIPT = "/" + HOME + "/python/packages/SuperSynth/scripts/inference.py"
GIB = 1024**3
RESERVE = 15 * GIB
MAX_PAYLOAD = 8 * GIB
DISCARD = ("root", "home", "var/cache", "var/log", "tmp", "run", "dev", "proc", "sys")


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def keep(name):
    name = posixpath.normpath(name.removeprefix("./"))
    if name.startswith("/") or name == ".." or name.startswith("../"):
        raise ValueError("Unexpected archive path")
    if any(name.startswith(p + "/") for p in DISCARD):
        return False
    if name == FS or name == HOME:
        return True
    if name.startswith(FS + "/"):
        return (name == HOME + "/python" or
                name.startswith(HOME + "/python/") or
                name == HOME + "/FreeSurferColorLUT.txt")
    return True


def filter_archive(source, target, limit, check_space=lambda: None):
    total = 0
    with tarfile.open(fileobj=source, mode="r|*") as src:
        with tarfile.open(fileobj=target, mode="w|", format=tarfile.PAX_FORMAT) as dst:
            for member in src:
                if not keep(member.name):
                    continue
                if member.islnk() and not keep(member.linkname):
                    raise ValueError("Hard link crosses excluded tree: " + member.name)
                if member.isfile():
                    total += member.size
                    if total > limit:
                        raise ValueError("Selected runtime exceeds safe payload limit")
                    check_space()
                    dst.addfile(member, src.extractfile(member))
                else:
                    dst.addfile(member)
    return total


def require_idle():
    if "name=rootless" not in docker("info", "--format", "{{json .SecurityOptions}}"):
        raise RuntimeError("Run as the isolated rootless pacni-cloud user")
    if docker("ps", "-q"):
        raise RuntimeError("Active containers; experiment refused")
    data = Path.home() / "pacni-data/jobs"
    if not data.is_dir():
        raise RuntimeError("Expected private Brain Cloud jobs directory not found")
    for p in data.glob("*/job.json"):
        if json.loads(p.read_text(encoding="utf-8")).get("state") in {
            "uploading", "running", "queued", "interrupted"
        }:
            raise RuntimeError("Active/interrupted Brain Cloud job; experiment refused")


def offline(image, entry, *args):
    return ["docker", "run", "--rm", "--pull", "never", "--network", "none",
            "--memory", "3g", "--cpus", "2", "--entrypoint", entry, image, *args]


def smoke(image):
    check = ("import sys,os,torch,numpy,nibabel,scipy; "
             "from SuperSynth.utils import MRIread,MRIwrite; "
             "from SuperSynth.frugal_models import frugal_models; "
             "assert sys.version_info[:3]==(3,8,13); "
             "assert torch.__version__=='2.1.2+cpu'; "
             "assert numpy.__version__=='1.24.3'; "
             "assert scipy.__version__=='1.10.1'; "
             "assert nibabel.__version__=='5.2.1'; "
             "assert os.path.isfile(os.environ['FREESURFER_HOME']+'/FreeSurferColorLUT.txt'); "
             "assert os.path.isfile(os.environ['FREESURFER_HOME']+'/python/packages/SuperSynth/atlas/atlas.qc_seg.nii.gz'); "
             "print('IMPORTS_OK',sys.version,torch.__version__)")
    # inference.py prepends the package root before importing SuperSynth.
    subprocess.run(offline(image, PYTHON, "-c",
        "import sys; sys.path.insert(0,'/" + HOME + "/python/packages/SuperSynth'); " + check),
        check=True, timeout=180)
    subprocess.run(offline(image, PYTHON, SCRIPT, "--help"), check=True, timeout=180)
    subprocess.run(offline(image, "/bin/bash", "-c",
        'test ! -e "$FREESURFER_HOME/bin/recon-all" && test ! -d "$FREESURFER_HOME/subjects"'),
        check=True, timeout=30)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", action="store_true", help="explicitly construct candidate")
    args = parser.parse_args()
    require_idle()
    if docker("image", "inspect", "--format", "{{.Id}}", SOURCE) != SOURCE:
        raise RuntimeError("Unexpected source image")
    root = Path(docker("info", "--format", "{{.DockerRootDir}}"))
    if not root.is_dir():
        raise RuntimeError("Docker storage is not locally inspectable")
    free = shutil.disk_usage(root).free
    limit = min(MAX_PAYLOAD, (free - RESERVE) // 2)
    if limit <= 0:
        raise RuntimeError("Insufficient Docker disk space")
    print("DOCKER_FREE_GiB=%.2f PAYLOAD_LIMIT_GiB=%.2f" % (free/GIB, limit/GIB), flush=True)
    env_cmd = ("import json,os; print(json.dumps({k:os.environ.get(k,'') "
               "for k in ('LD_LIBRARY_PATH','PYTHONPATH')}))")
    raw = subprocess.check_output(offline(SOURCE, "/" + HOME + "/bin/fspython",
                                         "-c", env_cmd), text=True, timeout=120)
    env = json.loads(raw.splitlines()[-1])
    env["FREESURFER_HOME"] = "/" + HOME
    env["PYTHONPATH"] = "/" + HOME + "/python/packages"
    env["PATH"] = "/" + HOME + "/python/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    for k,v in env.items():
        if not isinstance(v,str) or any(ord(c) in (0,10,13) for c in v):
            raise ValueError("Unsafe image environment")
    subprocess.run(offline(SOURCE, "/bin/bash", "-c",
        'echo PYTHON_KiB; du -sk "$FREESURFER_HOME/python"; '
        'echo SUPERSYNTH_KiB; du -sk "$FREESURFER_HOME/python/packages/SuperSynth"; '
        'echo NON_FREESURFER_ROOT_KiB; du -skx --exclude=/usr/local/freesurfer /'),
        check=True, timeout=900)
    if not args.build:
        print("PLAN_OK; no image created")
        return
    if TAG in docker("image", "ls", "--format", "{{.Repository}}:{{.Tag}}").splitlines():
        raise RuntimeError("Candidate tag already exists; no overwrite")
    require_idle()
    stage = "dunedinpacni-supersynth:stage-" + uuid.uuid4().hex
    cid = docker("create", "--entrypoint", "/bin/true", SOURCE)
    exporter = importer = None
    try:
        changes = []
        for k,v in env.items():
            changes += ["--change", "ENV " + k + "=" + json.dumps(v)]
        changes += ["--change", "LABEL pacni.experiment=fs82-isolation-v1",
                    "--change", "LABEL pacni.source=" + SOURCE,
                    "--change", "ENTRYPOINT " + json.dumps([PYTHON, SCRIPT])]
        exporter = subprocess.Popen(["docker","export",cid], stdout=subprocess.PIPE)
        importer = subprocess.Popen(["docker","import",*changes,"-",stage], stdin=subprocess.PIPE)
        def check_space():
            if shutil.disk_usage(root).free < RESERVE:
                raise RuntimeError("Scratch reserve reached; build aborted")
        payload = filter_archive(exporter.stdout, importer.stdin, limit, check_space)
        exporter.stdout.close()
        importer.stdin.close()
        if exporter.wait() or importer.wait():
            raise RuntimeError("Export/import failed")
        image = docker("image","inspect","--format","{{.Id}}",stage)
        layers = json.loads(docker("image","inspect","--format","{{json .RootFS.Layers}}",image))
        old_layers = json.loads(docker("image","inspect","--format","{{json .RootFS.Layers}}",SOURCE))
        if len(layers) != 1 or set(layers) & set(old_layers):
            raise RuntimeError("Candidate is not independent of source layers")
        smoke(image)
        require_idle()
        docker("tag",image,TAG)
        print("CANDIDATE_ID="+image)
        print("PAYLOAD_BYTES="+str(payload))
        print("IMAGE_BYTES="+docker("image","inspect","--format","{{.Size}}",image))
        print("BUILD_OK; inference and equivalence NOT yet established")
    finally:
        for proc in (exporter, importer):
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        subprocess.run(["docker","rm",cid],check=False)
        subprocess.run(["docker","image","rm",stage],check=False)


if __name__ == "__main__":
    main()
