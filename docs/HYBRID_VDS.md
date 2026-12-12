# Hybrid VDS pilot

Windows launcher remains unchanged. This is a private single-operator
research pilot, not a medical diagnostic service. Never expose the HTTP
listener to the public Internet. Use VPN plus trusted TLS or SSH local
forwarding (localhost is a browser secure context). Do not bypass
certificate warnings. Linux service user must be non-root with isolated
rootless Docker; no global Docker socket or Engineering Control changes.

## Resource preflight (no patient data)

Inspect RAM, CPU, filesystem free space, Docker storage and listening
addresses before installation. SuperSynth needs at least 24 GiB of
available container budget plus OS reserve; FS8.2 image is large. Cloud
worker reserves RAM, limits CPU/memory, requires rootless Docker, and
requires at least 15 GiB free scratch space. One calculation at a time.
Image and weight installation can be performed explicitly in model tab.
Prepare FreeSurfer 7.4.1 and build the R image using the repository
Dockerfile before calculations; supply valid private FreeSurfer license.

## Local private deployment

Clone reviewed master into a dedicated user application directory. Create
a separate private data directory (mode 0700) outside the checkout.
The service stores auth, jobs, reports and scratch there. Put the valid
FreeSurfer license in DATA/shared/license.txt (mode 0600). Never commit it.
Initialize password with python3 scripts/cloud_server.py --data DATA --init-password.
Use a unique, randomly generated password of at least 12 characters. Keep
VPN/SSH-only access; the password does not replace transport protection.
Start the pilot with python3 scripts/cloud_server.py --data DATA --port 18766.
Bind defaults to 127.0.0.1. Use SSH local forwarding to 127.0.0.1:18766
and open http://127.0.0.1:18766 on the client. A private VPN IPv4 bind
requires --bind PRIVATE_IP --cert TRUSTED_CERT --key PRIVATE_KEY, and
firewall restriction to VPN peers; use HTTPS with matching trusted IP SAN.
No public binding or wildcard listener. Set up a dedicated systemd user
service only after smoke test; avoid restarting while jobs run.
On restart interrupted jobs block new computations until reviewed/deleted.

## Work flow

Select an individual study folder using Chromium File System Access API.
The application creates DunedinPACNI/study.json to preserve a random study
identifier; original images are untouched. For NIfTI select one file. For
DICOM select an individual series folder within the chosen study (a dedicated
rootless dcm2niix image is required; reject multiple converted volumes). Supply exam date and contrast explicitly;
native requires high-resolution anatomical T1. Do not select unrelated
files. Maximum 2 GiB and 3000 files in this pilot. Upload is sequential,
not resumable; incomplete job can be deleted. Disconnecting after
confirmed start does not stop calculation; server restart does.
The report stores calculation times, exam date, method, immutable runtime
IDs, source SHA, QC, absolute regional stats and the no-GWR PACNI score
if compatible. Same study/date native report is a technical comparison
reference; exact coefficient attribution is verified against score delta.
No reference is invented. Clinical output can be morphometry-only when
standard stats are missing. Save JSON into the matching local study
folder; write and read back verified. Download works independently.
Server report stays until explicit DELETE. Successful jobs discard raw
scratch after report publication; failed/interrupted jobs retain scratch
for review until deletion. Deletion is application-level, not guaranteed
forensic erasure of SSDs/backups; arrange storage retention separately.
Reports and source hashes remain sensitive; do not attach them to public
issues or CI. Older desktop scores can be kept as separate historical
records; no automatic import or provenance rewriting is implemented.
A selected series folder must remain the same for study ID reuse; copying
study.json to another series is explicit operator responsibility.
For demo use synthetic fixtures; real model/clinical/VDS acceptance
is still required. No cloud inference is executed on GitHub runners.

Build the isolated converter image explicitly with docker build -f docker/Dockerfile.dicom -t dunedinpacni-dicom:local . (no patient data in context). The service refuses host DICOM conversion. Select one study folder; its NIfTI and DICOM-series subfolders are scanned to a bounded depth of three.


## Private reverse proxy

Use a dedicated DNS hostname resolving internally to the proxy, not a
public HTTP listener. The backend supports explicit proxy mode only with
TLS, a single private bind IP and a distinct private IPv4 proxy peer.
Example arguments: --bind 192.168.10.20 --port 18766 --cert /private/backend.crt
--key /private/backend.key --proxy-origin https://pacni.example.test
--proxy-peer 192.168.10.11. The server checks the actual socket peer, exact
Host, Origin and CSRF token. It does not trust X-Forwarded-For or rewrite
Origin. The proxy must preserve the browser Host, Authorization and Origin.
Use trusted HTTPS on the browser side, HTTPS on the backend, and configure
the proxy to verify the backend certificate against a dedicated trusted
certificate/CA and matching DNS SAN. Restrict ingress at the proxy to the
approved LAN/VPN source ranges and, if possible, at the backend firewall to
the proxy IP. Do not expose a public route. Keep keys outside Git; never
transfer a backend private key to the proxy. Use per-host configuration:
client_max_body_size 2g; proxy_request_buffering off; proxy_buffering off;
proxy_max_temp_file_size 0; proxy_read_timeout 180s; proxy_send_timeout 180s.
Verify the effective Nginx configuration and test authentication, Origin
checks, backend certificate verification, and deny from outside the VPN
with no medical data before actual use. Stop any running job before changing
service configuration. Direct backend access is intentionally rejected
when proxy mode is active.


## Local study inventory (browser pilot)

Selecting a study folder reads bounded DICOM and NIfTI-1 headers locally and writes
`DunedinPACNI/series-catalog.json` beside the study. It does not upload images.
DICOM is grouped by StudyInstanceUID and SeriesInstanceUID, not folder names.
The catalog checks per-instance UID uniqueness, common image orientation and
matrix, pixel spacing, projected slice positions, gaps, acquisition/date/contrast
consistency and rough field of view. Mixed study UIDs or dates block selection.
Unknown or unsupported series remain visible with a reason; the scanner is not a
full DICOM validator or a pixel decoder.

- Green: candidate 3D T1, maximum spacing/thickness <= 1.2 mm, spacing
  anisotropy <= 1.3, reasonable dimensions/FOV, no documented injected agent.
- Red: supported anatomical series needing resolution or contrast synthesis
  (SuperSynth candidate). Red is not a medical assessment of scan quality.
- Gray: incomplete, unsupported or ambiguous metadata; some single-volume
  series can be selected after manual confirmation, while mixed or geometrically
  invalid series cannot. The operator may deliberately override a recommendation.
- Sequence contrast is inferred from protocol/series metadata, not pixel content;
  contrast agent evidence is a separate field. Missing agent tags do not establish
  absence of injection. The date comes from StudyDate or a matching NIfTI JSON
  sidecar; a shared date from nearby DICOM is only a suggestion for an NIfTI.
- Pilot supports classic single-frame MR DICOM (implicit/explicit VR little
  endian, explicit big endian, common encapsulated transfer syntaxes for header
  inspection) and NIfTI-1 in explicit millimeter units. Enhanced/multiframe,
  mosaic, derived images, unsupported encodings and unreadable headers need
  local review/conversion; header parsing is bounded at 2 MiB per DICOM.
  Whole-image QC, complete pixel checks, artifact assessment and detection of
  missing end slices are not implemented. Coverage is a coarse geometry check.
- The separate **Save catalog on VDS** action sends only a fixed structured
  allowlist (random study/series/revision IDs, date, acquisition, geometry,
  enums/counts/recommendations and optional total byte size). No raw tags, UIDs, descriptions, file names,
  paths or pixels are sent. Exact dates and geometry remain sensitive even
  with pseudonymous identifiers. Storage is private under `data/catalogs/`
  outside the checkout; one latest catalog per study. A revision-specific local
  copy retains the file mapping; if a saved revision is used to launch a job,
  its selected metadata is retained in the job and report. Deleting the catalog
  does not delete reports or local files; it is blocked while retained originals exist or an original-retaining upload is active. Image upload still requires separate
  consent and the server still independently converts/checks the selected volume.
- Limits: 6000 directory entries, 8 nested levels, 300 series; 3000 files /
  2 GiB per uploaded series. Re-check file size and modification time before
  transfer (not a cryptographic integrity guarantee); server computes source
  digest during processing. No patient data in tests or repository.

## Reopening registered studies

The **Choose from previously saved catalogs** control lists existing private
server catalogs directly, including schema-1 catalogs created before this feature.
No data migration or repeated registration is required. Entries are sorted by
exam date, labeled as brain MRI studies in this application, and use the study
ID to distinguish duplicate labels. Unknown dates remain unknown.

Opening a catalog fetches metadata and availability information. It does not expose local file paths. A retained original can be viewed and used for another calculation without connecting the original folder. For all other calculations, connect the original study folder. The browser checks the local study.json
identifier, rescans the files and compares their relative file sets and structured
metadata against the saved local revision mapping. If these match, the registered
catalog and series IDs are retained for subsequent report provenance. This is
not byte-level identity verification. Use **Повторная индексация каталога** to add series and previously missing size metadata while keeping existing IDs, rows, reports and synthetic results. It requires the original folder and a matching local revision mapping. If an existing series is missing or its metadata has changed, reindexing fails closed; no replacement or deletion is performed. The original source files and prior reports are not modified by browsing or reindexing.

New registrations may include an optional patient pseudonym derived locally from
the DICOM PatientID and issuer with a browser-local HMAC key. Neither the raw
identifier, issuer nor secret is uploaded. Conflicting identifiers block the
mixed study. Missing or inconsistent identifiers and unavailable local key
storage yield no pseudonym. Without an issuer the pseudonym is scoped to the
study, not a cross-study patient identifier. Different browser profiles, origins
or cleared local storage can generate different codes; this is not a master
patient index or an identity verification mechanism. Legacy catalogs may lack a
patient code or size until explicitly enriched through reindexing. Existing dates,
series IDs and stored catalogs remain compatible.

The registered catalog picker is a single dropdown beside the folder picker.
It loads the existing server registry automatically and refreshes after registration
or deletion. **Nothing selected** detaches the current study in the browser,
clears its local selection and consent, and leaves original files, registered
catalogs, reports and server-side running jobs untouched. Selection is disabled
during scanning/upload, so an in-flight transfer cannot lose its source.


## Retaining and reusing original series

For an already registered and connected series, explicitly select **Сохранить оригинал на VDS** before starting the first calculation. After a complete upload the server stores an independent private copy under `data/sources/`, keyed by study/catalog/series IDs, with per-file SHA-256 digests. The original DICOM files are retained unchanged; they may contain identifiable patient information. Use retention only with authorization and appropriate storage and retention controls. Original retention is off by default.

The catalog shows file count and total bytes, and the retained server copy separately. The **Открыть** action becomes available when the worker publishes a validated format-only NIfTI preview of the measured image, not a synthetic reconstruction. A preview is limited to 256 MiB compressed; an invalid/unsupported preview does not imply the original is absent. Choose the retained series and another method to run without uploading the originals again. The server verifies each copied file against its retained SHA-256 before processing. The existing synthetic retention and report export options remain independent.

**Удалить с VDS** removes the retained original and its preview only, with confirmation, when no calculation is active or interrupted. Prior reports, synthetic reconstructions, local files and catalog entries are preserved. Previously cleaned-up originals cannot be recovered by reindexing; upload once with retention enabled. This is a research viewer, not a clinical diagnostic tool.

## Exporting synthetic MRI

For SynthSR / SuperSynth, explicitly check the reconstruction-retention option before launching a job. By default only the research report survives successful processing. With synthetic retention selected, a completed job (including a published `pacni_blocked` report) preserves the validated synthetic T1 NIfTI, up to 256 MiB compressed, in private job storage; ordinary scratch is still cleaned up. Original retention is a separate explicit choice. A failed computation or retention failure keeps scratch for troubleshooting; a failed pipeline does not publish an export through the report API.

Open the report and connect the matching original study folder to enable the local export. The browser verifies the byte length and SHA-256, saves the volume to `DunedinPACNI-synthetic/<method>-<job-id>.nii.gz`, checks the saved file again and writes a JSON provenance sidecar. Conflicting existing files are not overwritten. The authenticated server copy remains available until explicitly deleted; deleting just that copy preserves the report and its digest. Neither the synthetic volume nor its provenance is a clinical validation of the reconstruction.

Use additive reindexing to scan exported data and enrich the registered catalog if desired. Known synthetic series (explicit metadata or recognizable synthesis names) display a yellow badge and cannot be selected as original acquisitions. A derived/secondary tag alone does not establish AI synthesis, and undocumented synthetic data may remain undetected. Older registered catalogs continue to work; existing structured metadata must match during reindexing.


The study table also lists available retained synthetic images for the selected
study, independently of whether a local source folder is connected. These
are live server rows, not additions to the persisted local inventory; a local
copy and a server copy may appear separately. Select opens the reconstruction
report; the report's local export action saves a verified NIfTI and provenance JSON to the matching study folder. The catalog itself no longer has a Download action. Delete from VDS removes only the retained image, with confirmation. Reports and local files remain intact.
Synthetic local series can be selected for inspection of metadata, but never
submitted as original acquisitions. A server row disappears when its retained
file is deleted or no longer available. Geometry is actual reconstruction
geometry from new reports; older reports may not contain it.

The contrast column distinguishes documented administration, explicit absence,
and absence of information. Old catalogs without a positive or negative tag
remain unknown. The voxel geometry column reports in-plane spacing and slice
step separately from slice thickness.


### Remembered source folders and processing progress

After a successful local scan, the browser stores the authorized directory handle
in origin-local IndexedDB under the study ID. The handle and local path are
never uploaded. Selecting a registered catalog reuses an already attached folder
or attempts to recover its saved handle. If read/write permission is granted,
the application reconnects and performs the existing study-ID and revision checks
automatically. If permission needs renewal, use the access button (also next to
Run); if denied, missing, or the drive has been disconnected, select the folder
manually. Pre-existing registered catalogs need one successful folder connection
in this version to remember their handle. Browser profile/site data changes can
invalidate the link. Reconnection never starts an upload or calculation.

After file transfer, the UI shows completed processing stages (not elapsed
work/time percentage) and an indeterminate indicator for the active stage.
The phase marker is stored in private per-job metadata independent of console
log truncation. Existing FreeSurfer timing estimates remain separate; no
numerical inference percentage is fabricated for SuperSynth. Failed, interrupted
and PACNI-blocked jobs do not display successful completion.
