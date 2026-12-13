# Paired measured 3D FLAIR and DunedinPACNI

## Rationale and product policy
The Dunedin training cohort used high-resolution measured T1 and 3D FLAIR refinement in FreeSurfer 6.0: Whitman et al., Nature Aging (2025), MRI methods, https://doi.org/10.1038/s43587-025-00897-z . FLAIR is not a mathematical requirement of the published scoring function or a guarantee of valid individual estimates. Brain Cloud imposes a stricter local policy: new PACNI calculations require explicit paired 3D FLAIR refinement and actual completed multimodal surface evidence. Old reports remain immutable and are identified as historical, with FLAIR status not recorded. No research bypass is introduced in this change. Morphometry, reconstruction, retention and review remain available without PACNI.

## Inputs and privacy
- Select measured T1 and a distinct measured 3D FLAIR from the same registered catalog and examination date. Operator explicitly confirms same person and examination; catalog/header metadata is client-reported and does not prove identity or sequence semantics independently.
- FLAIR geometry: selectable 3D series, voxel dimensions and reported slice thickness <=1.5 mm, full-volume coverage under existing pilot checks. This is a conservative engineering threshold, not an author-validated cut-off. The paper's FLAIR resolution was 0.9 x 0.9 x 1.2 mm. No synthetic FLAIR and no fake 3D upsampling.
- One job holds separately bounded primary and FLAIR inputs. Combined 2 GiB / 3000 file limits; explicit transfer consent; existing retained inputs are copied and hash-checked. New FLAIR is temporary, not separately retained; normal cleanup removes both raw inputs. Existing retained sources are unchanged. Failure scratch stays private until explicit deletion per existing policy.

## Computation
- Supported: Native FreeSurfer 7.4.1, and the existing synthetic-T1 pipelines followed by standard recon-all. Synthetic T1 + measured FLAIR is labeled experimental, not equivalent to the original protocol. Recon-all-clinical has no verified paired refinement integration; its new jobs provide morphometry only.
- Exact standard FreeSurfer arguments: `-FLAIR /flair.nii.gz -FLAIRpial` with the selected T1, `-all` and existing offline container mounts. Source: https://surfer.nmr.mgh.harvard.edu/fswiki/recon-all and FreeSurfer v7.4.1 scripts/recon-all (multimodal surface placement). Real measured FLAIR input is converted separately as needed. Its converted-volume geometry and SHA-256 are recorded.
- The scoring gate checks fresh `recon-all.done`, no active marker, nonempty FLAIR raw/registered images and registration transform, both `pial.FLAIR` surfaces and final pial links pointing to them, thickness and cortical statistics. Standard ASeg/cortical statistics and existing R feature checks remain required. If no verified refinement, PACNI remains null and R scoring is not invoked. These are structural checks, not registration/visual QC or validation of a biomarker.

## Acceptance still required
- Pre-merge CI on Linux/Windows, R and SynthSR; paired upload/reuse and score gate synthetic fixtures.
- Verify exact installed FS7.4.1 script and available flags, then actual paired measured T1 + 3D FLAIR run on VDS; inspect registration, surfaces, cortical stats, provenance and visual QC. No public medical images in CI. No deployment during active experiments.
- Compare measured T1 with the original FS6 protocol and investigate previous outliers; compare reconstructed variants separately. Strict FLAIR does not establish accuracy or explain PACNI ~14. Existing active jobs on old deployment must complete uninterrupted.
