#!/usr/bin/env bash
# Full regression migrated from MRI launcher regression. Never invoke against production Docker.
set -Eeuo pipefail
cd "$(dirname "$0")/.."
if [[ "${BRAIN_CI_ISOLATED_DOCKER:-}" != 1 || -z "${DOCKER_HOST:-}" ]]; then
  echo "BLOCKED: independently approved isolated Docker executor required" >&2
  exit 1
fi
command -v docker >/dev/null
test "$(docker info --format '{{.OSType}}')" = linux
[[ "${CI_REPO_ID:-}" =~ ^[0-9]+$ && "${CI_PIPELINE_NUMBER:-}" =~ ^[0-9]+$ ]]
tag="ci-${CI_REPO_ID}-${CI_PIPELINE_NUMBER}"
r_image="dunedinpacni-r:$tag"
export PACNI_SYNTHSR_IMAGE="biodata-synthsr:$tag"
runtime_image="biodata-synthsr:$tag-runtime"
RUNNER_TEMP="$(mktemp -d "$PWD/.ci-smoke.XXXXXXXX")"
trap 'rm -rf -- "$RUNNER_TEMP"; docker image rm "$r_image" "$PACNI_SYNTHSR_IMAGE" "$runtime_image" >/dev/null 2>&1 || true' EXIT
# A fresh checkout is required to exercise adoption, not reuse somebody's cache.
python3 -c "import sys; sys.path.insert(0,'scripts'); import synthsr_runtime as r; assert r.cache_state() == 'MISSING'"
docker build --progress plain -f docker/Dockerfile.pacni -t "$r_image" .
docker run --rm --network none \
  --mount "type=bind,source=$PWD,target=/code,readonly" \
  --workdir /code --entrypoint Rscript \
  "$r_image" tests/test_export_r.R

python3 -c "import sys, tempfile; from pathlib import Path; sys.path.insert(0, 'scripts'); import synthsr_runtime as r; d=tempfile.TemporaryDirectory(); root=Path(d.name); r.download_model(root); assert r.cache_state(root)=='VERIFIED'; d.cleanup()"

docker build --progress plain --build-arg INCLUDE_MODEL=1 -f docker/Dockerfile.synthsr -t "$PACNI_SYNTHSR_IMAGE" .
before=$(docker image inspect --format '{{.Id}}' "$PACNI_SYNTHSR_IMAGE")
python3 scripts/synthsr_runtime.py status
python3 -c "import sys; sys.path.insert(0, 'scripts'); import synthsr_runtime as r; assert r.cache_state() == 'VERIFIED'; print('Adopted SHA-256:', r.digest(r.model_path()))"
python3 scripts/synthsr_runtime.py prepare
test "$before" = "$(docker image inspect --format '{{.Id}}' "$PACNI_SYNTHSR_IMAGE")"

PACNI_SYNTHSR_IMAGE="$runtime_image" python3 scripts/synthsr_runtime.py prepare
docker run --rm --pull never --network none --entrypoint sh "$runtime_image" -c 'test ! -e /opt/py_synthsr/py_synthsr/models/synthsr_v20_230130.h5'
docker run --rm --pull never --network none "$runtime_image" --help

mkdir -p "$RUNNER_TEMP/synthsr-smoke"
weights=$(python3 -c "import sys; sys.path.insert(0, 'scripts'); import synthsr_runtime as r; print(r.model_path())")
docker run --rm --pull never --network none --mount "type=bind,source=$RUNNER_TEMP/synthsr-smoke,target=/data" --entrypoint python "$runtime_image" -c "import nibabel as nib, numpy as np; x,y,z=np.ogrid[:192,:192,:192]; r=((x-96)**2+(y-96)**2+(z-96)**2)**0.5; a=np.where(r<75, 150-r, 0).astype('float32'); nib.save(nib.Nifti1Image(a,np.eye(4)), '/data/input.nii.gz')"
docker run --rm --pull never --network none --mount "type=bind,source=$RUNNER_TEMP/synthsr-smoke,target=/data" --mount "type=bind,source=$weights,target=/pacni-model.h5,readonly" "$runtime_image" --model /pacni-model.h5 --i /data/input.nii.gz --o /data/output.nii.gz --disable_flipping --cpu --threads 2
docker run --rm --pull never --network none --mount "type=bind,source=$RUNNER_TEMP/synthsr-smoke,target=/data,readonly" --entrypoint python "$runtime_image" -c "import nibabel as nib, numpy as np; img=nib.load('/data/output.nii.gz'); assert img.ndim == 3; assert all(.9 < p < 1.1 for p in img.header.get_zooms()[:3]); assert np.isfinite(img.dataobj).all(); print('Offline SynthSR inference with verified cached weights:', img.shape)"

