# Brain Lab — Woodpecker migration candidate

Separate CI-only change, based on master 2056fdefc10c42ad581dd435869cb68a2d67c2a9.
Do not start this candidate until platform prerequisites are accepted. No shared runner,
VDS production stack, or Gate service is modified by this branch.

## Admission blockers

* GitHub ID 1450140618 is a **public fork** with default branch master.
  The deployed Gate's ordinary forge profile/onboarding contract requires a private,
  non-fork repository. Keep the existing source and history; obtain an explicit
  compatible profile through the existing Vibe CI sprint, or owner-approved
  independent private repository migration. Never bypass admission.
* The GitHub Actions workflow is active on the base branch. Disable it in GitHub
  repo settings before opening this PR; confirm disabled readback. The candidate
  removes the hosted workflow; no hosted fallback is introduced.
* Linux must retain real Docker build and inference checks. The current standard
  Docker runner step cannot be assumed to have a separate isolated Docker daemon.
  Approve and validate an isolated build executor and its CLI/Python/Node image
  before admission. Do not mount the production/shared host Docker socket or
  enable trusted volumes/security flags. Until then the Linux candidate fails closed.
* Confirm Windows pool includes trusted agent ID 5 and has Python 3.11, Node,
  PowerShell 7 and Windows PowerShell 5.1. Use existing pool; no new runner.
* Before PR CI, append the actual PR-specific CHANGELOG entry and regenerate
  help using scripts/sync_brain_help.py. Do not guess the PR number.
* Require both platform workflows at the reviewed exact HEAD and BASE, real R and
  SynthSR checks, no patient data, no stale evidence. Preserve existing MRI PR #50
  and EEG feature branch. No deployment in this change.

## Test parity

Portable runner script: full Python suite, append-only release history and generated help,
JS syntax, exact checkout and current target ancestry. Windows script exercises both
PowerShell versions and real menu navigation. Linux container script preserves R model
build/test, official SynthSR cache download/check, embedded-weight adoption, cache-only
runtime restoration, offline inference and shape/voxel/finite-output assertions.
No skipped container tests accepted.

## EEG dependency

The established GitHub execution inbox (#18 in weydreas/vibe-ci) supports bounded
typed operations and receipts. It is not a generic shell or artifact upload channel.
After reviewed CI onboarding, use a Brain Lab build step to fetch the pinned
EpiCurrents release, verify SHA-256, and consume it locally; never send raw EEG
or publish credentials. A separate verified artifact transport would be needed if
the archive must be returned to ChatGPT rather than consumed by the build.
