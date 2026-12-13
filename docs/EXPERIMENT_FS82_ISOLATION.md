# FS8.2 isolation experiment (EXP1)

Goal: remove the full 41.21 GB FS8.2 image from the steady-state VDS only after both SuperSynth and Recon-all-clinical have accepted replacement runtimes. Native recon-all already uses FS7.4.1. No medical files in GitHub or CI.

## Phase 1: candidate
- [x] VDS observations: SuperSynth package 2 MiB; Python 3.8.13, Torch 2.1.2+cpu, NumPy 1.24.3, SciPy 1.10.1, NiBabel 5.2.1; package references FreeSurferColorLUT.txt and atlas.
- [x] FS7.4.1 contains recon-all-clinical.sh and all five checked model files; mri_synthsurf not on PATH. The clinical script takes positional INPUT_SCAN SUBJECT_ID THREADS [SUBJECT_DIR] rather than the current FS8.2 options.
- [x] Add an experimental builder; exact source image, retain Python tree, LUT and OS rootfs, exclude all other FS files. No downloads, no patient input, no automatic pruning. This is a private FS-derived compatibility runtime, not a clean-room reimplementation or a minimal dependency closure.
- [x] Synthetic archive tests, Linux and Windows, initial PR head a706bc5 (CI #166). Integration changes require a fresh CI.
- [x] VDS build and offline import/CLI smoke; independent image layers. Operator log: IMPORTS_OK, BUILD_OK, VERIFY_OK; image ID sha256:4087c0b0ea76e61dac9326605f822a929d5d346eab5846540bd484e00ae01e3e; one new layer, 5.788 GB unique in Docker system df, 23.67 GiB free after build. Full FS8.2 retained.
- [x] Add explicit experimental backend to Brain Cloud, provenance in report and no silent fallback to FS8.2.
- [ ] Successful integration CI before merge, merged-commit readback before deployment.

## Phase 2: SuperSynth A/B
- [ ] Record original source identity, converted input hash, weight hash, threads, flipping and control image ID. Use same inputs and settings.
- [ ] Run isolated image offline, retain generated volume. Compare affine, shape and voxel intensities (decoded, not only gzip bytes), report exact equality or quantify differences. If nonidentical, test repeatability before attributing differences to runtime.
- [ ] Same FS7.4.1 morphometry and R image; compare QC, all regional features, PACNI and timings. No arbitrary clinical equivalence threshold: report deviations, decide acceptance explicitly.

## Phase 3: clinical
- [x] Inspect calls to Python/surface scripts in FS7.4.1; verify required assets and positional CLI. VDS DIAGNOSTICS_OK, DIAGNOSTICS_2_OK and DIAGNOSTICS_3_OK: script SHA-256 `09b2cbaf14e8f7bbbbdfffb5eefd815f0f32aba06abafd6184ec02b70ae5a057`, image ID prefix `10b6468cbd9f`, atlas tables exist under `average/`, all five model files present, `mri_segstats` installed. Both hemispheres' thickness commands are duplicated, not absent. Vendor produces final aseg.mgz but does not invoke mri_segstats.
- [x] Integrate explicit `clinical_fs74` EXP2 candidate with a private runtime-only adapter; no new image or downloads. Preflight checks exact script, executable paths and assets. Correct six atlas paths, remove redundant commands, check shell failures; require outputs before computing standard aseg.stats with native mri_segstats. No fabricated inputs or statistics; fail closed if incompatible.
- [ ] Successful pre-merge CI, merged-commit readback, deployment after active control has completed; run VDS preflight before EXP2.
- [ ] Run control FS8.2 clinical and FS7.4.1 clinical with same input, settings and independent output directories; verify standard stats/markers. If PACNI incompatible, report blocked rather than invent scores.
- [ ] Review differences and choose accepted backend. Native recon-all unaffected.

## Phase 4: decommission
- [ ] Prove all accepted backend jobs use no FS8.2 image/layers; test installation/restart and verify the installed commit against the accepted integration.
- [ ] Preserve pinned recovery digest and confirm explicit removal of only old image, never prune other workloads or data. Measure actual disk reclaimed.
- [ ] Smoke test after removal. Keep local patient files and all reports intact.

The builder is deliberately separate from production UI. Run the default plan or explicit --build under the isolated pacni-cloud user when no jobs are active. It retains the full existing Python environment initially to minimize numerical differences; Python 3.8 is EOL and this private network-disabled experiment is not a general production security certification. Upstream license terms apply; do not redistribute the derived image.

## EXP1 invocation

Choose the same registered source series as the previous SuperSynth control, choose **SuperSynth Standalone · EXP1** manually after selecting the series, confirm the same contrast/date, and enable synthetic retention. Existing SuperSynth remains the default recommended method and FS8.2 control. Standalone pins the exact accepted VDS image ID, not merely its tag; a rebuild that changes identity requires a reviewed update. Both variants use the same verified checkpoint, invivo mode, CPU threads, test-time flipping, no sharpening, FS7.4.1 conversion/morphometry, and R scoring. Reports record the separate method, runtime ID and SuperSynth parameters. Existing native-reference comparison is unchanged; A/B comparison of two synthetic runs must use the private retained volumes and reports separately. If historical control settings are missing, do not claim matched settings; repeat control if required. No deletion until clinical acceptance as well.

## EXP2 invocation and limitations

Keep the FS8.2 clinical control and its reports. Select the same registered source and contrast/date and **Recon-all-clinical · FS 7.4.1 · EXP2**. The worker resolves the existing FS7.4.1 tag to its immutable image ID, checks the observed ID prefix and verifies the exact vendor script SHA in-container. Only the private job directory is writable by the adapter. Model hashes, script hashes, runtime IDs and thread count are recorded. The adapter runs native `mri_segstats` on actual clinical segmentation, ribbon, surfaces and normalization output; see the FreeSurfer ReconAllDevTable for the standard flags. This is a separate experimental method, not proven equivalent to FS8.2. The exact input requirements of mri_segstats and R have not yet been validated end-to-end on real clinical output. A nonzero exit, missing outputs or incompatible statistics must block scoring rather than silently fall back. The normal structural QC and R feature validation remain in force. No deletion until matched A/B acceptance and dependency audit.

## Clinical retention follow-up

Initial FS8.2 control on VDS completed with cortical rows 34/34, aseg rows 0, PACNI blocked; scratch_removed=true and no MRI files left. Repeat control after deploying retention. Both clinical methods can now request final `mri/synthSR.mgz` export (format-only conversion, no substitute with native/segmentation/norm or raw SynthSR), labelled synthetic and linked to its source series. FreeSurfer clinical output semantics: https://surfer.nmr.mgh.harvard.edu/fswiki/recon-all-clinical . If requested, retain working subjects/statistics/logs when PACNI is blocked; this requires separate explicit consent because the subject can contain a copy of the input. Raw uploaded and converted input directories are cleaned on normal publication. Export failure keeps scratch under the existing retention failure policy. Missing aseg.stats is attempted separately with native mri_segstats, preserving vendor output if present; failures remain blocked, not fabricated. Standard flags reference: https://surfer.nmr.mgh.harvard.edu/fswiki/ReconAllDevTable . This does not establish real numerical equivalence or provide automatic retry of scoring. Repeat FS8.2 and then FS7.4.1 on the same saved source, with both retention options. No image removal before acceptance.

## Cloud retirement controls

After explicit operator acceptance of both historical comparisons, deploy the reviewed release only while idle. Cloud defaults to disabling new FS8.2 control jobs and installation; existing reports retain their original method IDs. Local desktop controls remain unchanged. The administrator can explicitly restore the pinned control image using the recorded digest and start the cloud service with `PACNI_ENABLE_FS82_CONTROL=1` for a separate historical experiment. Do not enable that setting in normal operation.

In the cloud Model Center, choose **Удалить только FreeSurfer 8.2** and enter DELETE FS82. This uses the isolated rootless Docker engine, checks for active/stopped referencing containers, exact accepted replacement image IDs, locally verified SuperSynth weights, layer independence and offline smoke tests before removal. If SynthSR is not installed yet, prepare it after reclaiming disk; the R and FS7.4.1 images must already be present. Only the pinned digest and matching official 8.2.0 tag can be removed, without force or global prune. The model task console records the recovery digest, image ID, free space and post-removal smoke result. Verify the actual report and free disk before EXP3; a passed smoke is not a real MRI inference or scientific equivalence test.
