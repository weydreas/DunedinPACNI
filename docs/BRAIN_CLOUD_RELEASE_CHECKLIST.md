# Brain Cloud release checklist — Agentic CI Light / Sprint Policy Light

A sprint is not complete at merge. Preserve the existing PR and resolve failures in it before merge. Never bypass repository protection or run unreviewed code on persistent runners. Use only nonpatient fixtures in CI.

1. Review the current target branch, exact PR head, changed files, requirements, data retention and security invariants.
2. Implement all accepted requirements and regression tests; preserve previous features and data.
3. Review the final diff and resolve blockers; check conflicts, exact head and integration base.
4. Require completed successful Linux AND Windows regression jobs for the final PR head/integration. Skipped, queued, pending, cancelled, missing or failed jobs are not success.
5. Merge only the verified head through the PR; record resulting stable-branch commit.
6. Independently read back the merged PR and stable branch (currently master), verify the actual merge commit and its push-triggered CI. Require completed successful Linux AND Windows jobs on that exact commit. Do not mark the sprint complete, issue an update/install link as ready, or request deployment while checks remain non-green. Investigate red checks and verify any corrective PR and resulting stable commit.
7. Report PR, exact stable commit, pre-merge and post-merge workflow links/results, remaining runtime acceptance limitations and update instructions. Never claim real VDS or medical-image testing from synthetic CI.

This is a repository-local lightweight policy; it does not change Engineering Control infrastructure or policies.

## UI compactness review

- Keep primary data, current selection, progress, actionable warnings, consent and destructive-action confirmations visible. Do not duplicate counts already available in selectors.
- Place contextual actions in the section heading when space permits; use responsive wrapping on narrow screens.
- Move static explanatory paragraphs, legends and optional context to the shared circled-i information widget. It must support mouse hover, keyboard focus, touch/click, Escape, and outside dismissal. The panel must remain readable while the pointer moves onto it.
- Preserve the full wording of safety caveats in the relevant context; compactness must not remove necessary information or functionality.
- Include regression checks for visibility/state transitions and keyboard/touch access. Distinguish DOM-contract tests from actual browser layout acceptance.
