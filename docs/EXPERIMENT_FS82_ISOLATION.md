# FS8.2 isolation experiment (EXP1)

Goal: remove the full 41.21 GB FS8.2 image from the steady-state VDS only after both SuperSynth and Recon-all-clinical have accepted replacement runtimes. Native recon-all already uses FS7.4.1. No medical files in GitHub or CI.

## Phase 1: candidate
- [x] VDS observations: SuperSynth package 2 MiB; Python 3.8.13, Torch 2.1.2+cpu, NumPy 1.24.3, SciPy 1.10.1, NiBabel 5.2.1; package references FreeSurferColorLUT.txt and atlas.
- [x] FS7.4.1 contains recon-all-clinical.sh and all five checked model files; mri_synthsurf not on PATH. The clinical script takes positional INPUT_SCAN SUBJECT_ID THREADS [SUBJECT_DIR] rather than the current FS8.2 options.
- [x] Add an experimental builder; exact source image, retain Python tree, LUT and OS rootfs, exclude all other FS files. No downloads, no patient input, no automatic pruning. This is a private FS-derived compatibility runtime, not a clean-room reimplementation or a minimal dependency closure.
- [ ] Synthetic archive tests, Linux and Windows.
- [ ] VDS build and offline import/CLI smoke; independent image layers; measure actual allocated disk. Keep source image unchanged. If payload exceeds disk safety limit, refine Python dependencies rather than relaxing reserve.
- [ ] Add explicit experimental backend to Brain Cloud, provenance in report and no silent fallback to FS8.2. CI and merge/post-merge CI required before production deployment.

## Phase 2: SuperSynth A/B
- [ ] Record original source identity, converted input hash, weight hash, threads, flipping and control image ID. Use same inputs and settings.
- [ ] Run isolated image offline, retain generated volume. Compare affine, shape and voxel intensities (decoded, not only gzip bytes), report exact equality or quantify differences. If nonidentical, test repeatability before attributing differences to runtime.
- [ ] Same FS7.4.1 morphometry and R image; compare QC, all regional features, PACNI and timings. No arbitrary clinical equivalence threshold: report deviations, decide acceptance explicitly.

## Phase 3: clinical
- [ ] Inspect calls to Python/surface scripts in FS7.4.1; verify required assets and positional CLI.
- [ ] Run control FS8.2 clinical and FS7.4.1 clinical with same input, settings and independent output directories; verify standard stats/markers. If PACNI incompatible, report blocked rather than invent scores.
- [ ] Review differences and choose accepted backend. Native recon-all unaffected.

## Phase 4: decommission
- [ ] Prove all accepted backend jobs use no FS8.2 image/layers; test installation/restart and exact merge commit CI.
- [ ] Preserve pinned recovery digest and confirm explicit removal of only old image, never prune other workloads or data. Measure actual disk reclaimed.
- [ ] Smoke test after removal. Keep local patient files and all reports intact.

The builder is deliberately separate from production UI. Run the default plan or explicit --build under the isolated pacni-cloud user when no jobs are active. It retains the full existing Python environment initially to minimize numerical differences; Python 3.8 is EOL and this private network-disabled experiment is not a general production security certification. Upstream license terms apply; do not redistribute the derived image.
