# Portable local-first Brain Cloud

Founder request, 2026-12-13: browser-initiated localization and a reusable portable installation pattern for Biodata services, local MRI folders and optional local neural networks, with remote inference by explicit choice.

## Current delivery
- Existing HTTPS Basic authentication requests username `pacni` and password before application/API access. It is a single-account private service, not a multi-user authentication/authorization system.
- The VDS connection menu offers **Локализовать данные** and opens the existing local folder picker. Header scanning happens on the device; registering a catalog sends metadata, and selected MRI data are transferred only after explicit consent. Reports and derived volumes may be deliberately exported or retained. This is not a portable installation or offline runtime. The current viewer uses the verified VDS NIfTI preview for originals and retained reconstructions.
- Viewer changes do not alter source MRI bytes, clinical computations or server credentials.

## Next implementation contract
1. Versioned, verifiable portable package or genuinely offline-capable installed application on Windows and Linux; launch without an external paid distributor. Evaluate a loopback-only local launcher versus PWA: a PWA shortcut alone does not provide a local inference runtime. No automatic execution of downloaded binaries.
2. Offline local catalog, MRI viewer and report reading; support NIfTI and appropriate local DICOM conversion without network transfer. Explicit user-selected folder and no patient data in shared browser caches. Test with network disconnected.
3. Simple login/password for remote compute, individual accounts, server-side per-user authorization and isolated storage/queues. No exposure of one user's catalogs, reports, jobs, logs or derivatives to another. Current single-account service stays private until two-account isolation tests pass. Passwords hashed, secure sessions and rate limiting; no credentials in portable archives or localStorage.
4. Local-first storage by default. Remote connector uses authenticated TLS, restricted origin and CSRF controls; explicit transfer and retention permissions, provenance and deletion. No wildcard CORS and no direct browser access to local Docker sockets.
5. Optional local compute service with pinned model weights/images, verification, disk/RAM checks and offline inference. Remote/local backend selection explicit; no silent fallback or transfer. License checks for redistribution.
6. Versioned updates, rollback, migration compatibility, Linux/Windows CI and offline/local and remote deployment acceptance. Reuse this pattern across services only after Brain Cloud proves it.

This document is a design/acceptance checklist, not evidence that portable installation, multi-account isolation or local compute are implemented.
