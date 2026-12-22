# Sponsoring review checks

Use these checks with [SKILL.md](SKILL.md). They curate the current [Ubuntu MP review checklist](https://ubuntu.com/project/docs/contributors/advanced/review-a-merge-proposal/#review-checklist-template) into readable review work; they do not replace current policy or specialist reviews.

Evaluate every applicable common check and every conditional check triggered by the candidate. Record evidence internally even when the final report summarizes a clean section in one entry. Omit wholly irrelevant sections. If omitting a known check could mislead the reader, use `Skipped` and explain why it is inapplicable or was not performed.

## Semantic results and severity

Use only these labels in reports and contributor feedback:

| Label | Expectation and use |
| --- | --- |
| `Remark` | No change or answer is expected. Use for a verified section, useful context, or earned positive feedback. |
| `Question` | An honest question expects an answer. Use for missing required evidence or unresolved reasoning, not rhetorical questions. |
| `Hint` | No change or answer is expected in this review; the information may help in the future. |
| `Suggestion` | The contributor should consider this optional improvement, but may accept or reject it. |
| `Important` | A change is expected before sponsorship; if the contributor strongly disagrees, discuss the technical reasoning. |
| `Crucial` | The candidate must not be uploaded in its current form because severe harm must be averted. Reserve this for severe issues, not routine formatting defects. |
| `Skipped` | A known check was not performed. State the reason and effect on confidence. Missing required evidence is `Question`, not `Skipped`. |

Determine severity from current policy and demonstrated risk, not reviewer preference. Most required corrections are `Important`; do not inflate them to `Crucial`. `Hint` and `Suggestion` never block. A clean `Remark` is evidence-backed, not an assumption.

## Document-guided next-version and race analysis

At review time, read the current [Ubuntu version-string documentation](https://ubuntu.com/project/docs/how-ubuntu-is-made/concepts/version-strings/). It is the **only** place that defines version scenarios and formulas. Do not hard-code a candidate-type taxonomy, formula table, or replacement rules in this skill or its utilities.

1. Pin the candidate version, intended series/pocket, prepared-from base, and exact source/diff. Establish the effective archive baseline using `rmadison`, `git ubuntu` history, and read-only queue/publication data. Include relevant pockets, visible queued uploads, competing proposals, Debian, and later/devel state.
2. Read the current documentation and identify the documented scenario that applies to the candidate's content and intent. Record the exact section used. If the scenario or formula is unclear or the document is inconsistent, ask instead of inventing a rule or copying an older example.
3. Derive the expected next version **only from that section**. New scenarios or variations belong in the documentation first; never add them to this skill as a second policy source.
4. Use `dpkg --compare-versions` to check ordering and archive history to check global uniqueness. The candidate must be greater than the effective baseline, must not already have been uploaded in any series, and must not collide with a queued or competing upload.
5. Verify ancestry and content, not just ordering. The candidate must contain every change from its claimed base and must not overwrite another upload. A higher version alone proves neither a valid base nor unique content.
6. Distinguish **no action**, **new version only**, **rebase only**, **rebase plus new version**, **already fixed/obsolete**, **sync instead**, and **coordinate ownership or an ordered stack**. A metadata-only version fix does not imply a code rebase; a moving Git ref does not imply either action when content is tree-identical or non-interfering.
7. For a current review, refresh refs, archive pockets/history, queues, competing candidates, Debian, and later/devel state before the recommendation. Reassess evidence if source or version changed. The human sponsor repeats the final version/archive check immediately before upload; a review cannot reserve a version.

Routine collisions and stale bases are normally `Important`/`Needs Fixing`. Missing history or unclear stacking intent is `Question`/`Needs Information`. A demonstrated sync/security/other wrong route follows the existing `Disapprove` rule. Do not inflate routine version defects to `Crucial`.

## Common checks

### 1. Changelog

Reference: [Ubuntu changelog review](https://ubuntu.com/project/docs/contributors/advanced/review-a-merge-proposal/#new-changelog-stanza), [Ubuntu version strings](https://ubuntu.com/project/docs/how-ubuntu-is-made/concepts/version-strings/), and [Debian Policy on changelog](https://www.debian.org/doc/debian-policy/ch-source.html#debian-changelog-debian-changelog).

- The new stanza has the intended version, target codename, and pocket-appropriate versioning.
- Formatting is valid and entries describe all changes clearly. On merges, use the documented merge-entry organization and explain dropped changes; where appropriate, give each added patch its own entry.
- Launchpad and other bug references are correct, complete, and associated with the relevant changes.
- For a merge, the old changelog content and logical tag match the expected archive/base history.

### 2. Release notes and documentation

- Relevant documentation was added, updated, or deliberately enqueued; otherwise record why none is needed.
- Relevant release notes were added, updated, or deliberately enqueued; do not require them for an unrelated small fix.

### 3. Package merge: indirect changes

Reference: [Ubuntu merge process](https://ubuntu.com/project/docs/contributors/merging/review-the-changelog/) and [Maintainer field policy](https://ubuntu.com/project/docs/how-ubuntu-is-made/concepts/debian-maintainer/).

- Upstream changes that require adaptation to Ubuntu's design were identified and handled.
- Newer upstream versions or relevant upstream changes were considered without turning the review into an unrelated upgrade request.
- Debian changes are compatible with the Ubuntu implementation.
- `update-maintainer` was run where an Ubuntu delta requires it; an unchanged Debian sync is different.

### 4. Package merge: old delta

- Every dropped Ubuntu change is safe to drop, with a reason where useful.
- Needed old delta was retained and obsolete delta was dropped; do not request unrelated drops merely to reduce the diff.
- Retained old delta was forwarded upstream/Debian or explicitly marked Ubuntu-only, with current rather than historical-only evidence.

### 5. New delta in `debian/*`

- Every new or changed packaging file is intentional, correct, and within the proposal's purpose.
- New delta was forwarded to Debian where appropriate or explicitly marked Ubuntu-only. For substantial or otherwise unexplained divergence, assess maintainability and ask for the rationale or a tracking bug/link proportionately. This is reviewer judgement guided by Debian-alignment best practice, not a universal rule that every `-0ubuntuN` upload must have a bug.

### 6. Patches

References: [Ubuntu patch guidance](https://ubuntu.com/project/docs/contributors/updating/work-with-debian-patches/) and [DEP-3 patch headers](https://ubuntu.com/project/docs/how-ubuntu-is-made/concepts/deb-3-patch-file-headers/).

- If no patch is intended, confirm none was added; otherwise inspect every new/changed patch and its interaction with existing patches.
- Patches match the proposed or committed upstream change, or differences are explained and reviewed.
- Every required patch is correctly included in `debian/patches/series` and the source format applies it as intended.
- DEP-3 metadata is accurate and complete where required, including description and origin/authorship/bug links as applicable.
- Patch naming and formatting are consistent enough to maintain. The Ubuntu guide explicitly makes style a non-strict check; do not block on mere preference.
- New code not taken from upstream was forwarded or marked Ubuntu-only.

### 7. Git and maintenance metadata

- Commits are logically split enough to review and maintain; this matters more in development than for a minimal SRU. Do not demand rewriting a sound small patch solely for aesthetic history.
- Author, committer, and changelog attribution are each correct for their own role. A difference between them is not inherently a defect; raise a mismatch only as explained reviewer judgement with concrete evidence and risk, never as an implied equality requirement.

### 8. Build and test evidence

Reference: [Ubuntu build/test review](https://ubuntu.com/project/docs/contributors/advanced/review-a-merge-proposal/#build-and-test) and [package testing](https://ubuntu.com/project/docs/contributors/building/run-package-tests/).

- Current external evidence establishes that the source and relevant binaries build for the intended series and architectures; each failure has a disposition.
- For an SRU, the bug's validation instructions are adequate. Record the separate SRU specialist result rather than recreating its checks here.
- Tests were added or adapted where applicable and proportionate; existing or genuinely unnecessary coverage is not a defect by itself.
- Relevant autopkgtest evidence against the actual candidate/PPA package was supplied and interpreted, including skips and no-tests results.
- Build logs and dependency/component evidence show no unresolved new component mismatch; route a concrete concern to the appropriate MIR/archive process rather than inventing one.
- Install/uninstall or upgrade evidence was assessed when relevant. These manual checks are not universal blockers, but a concrete packaging risk may require them.
- Any PPA source package matches the MP/debdiff source closely enough for its evidence to apply, and the exact relationship is stated.
- Manual functional verification covers the changed behavior where needed, with steps, environment, exact package version, and observed result.

A requester-documented `Trivial change` can omit PPA pre-building and autopkgtest pre-testing only when the reviewer agrees with that classification. A trivial label does not waive correctness.

## Release coverage and explanation handling

Record each relevant release with one of these evidence states:

- `covered`: a published fix or exact candidate covers it.
- `missing-explained`: coverage is absent but the explanation and source are recorded, with the SRU team or human sponsor identified as decision owner.
- `missing-unexplained`: no explanation exists.
- `evidence-unknown`: absence or required coverage cannot be established.

Apply these dispositions:

- Covered: `Remark`.
- Missing with explanation: `Remark` describing the explanation and who must decide. Do not call it an accepted exception or `N/A` merely because an explanation exists.
- Unexplained gap during devel-only sponsorship: nonblocking `Hint` or `Suggestion` asking for complete sibling uploads.
- Unexplained omission in an explicitly requested all-release sponsorship set: `Important`/`Needs Fixing`. Evaluate active series at review time.
- Unknown affectedness or inventory: `Question`, not a demonstrated omission.

The user's selected sponsorship set does not redefine which active releases require coverage. An explanation is not an exception approval. The independent SRU review and human sponsor decide whether an explained gap is acceptable; the sponsoring skill only records facts, explanation, and decision owner.

## Conditional packaging and archive checks

Apply these when the candidate triggers them. Link findings to the relevant current guide rather than presenting them as a universal extra checklist.

### Candidate identity and archive race

- Re-resolve source and target refs and compare the package version with the current archive. A current source can have a stale target without needing a content rebase; compare target content and the MP state before requesting one.
- Detect an already-published fix, duplicate/conflicting patches, a newer target version, or a transition/sync that makes the MP unnecessary.
- Distinguish PPA-only versions and changes from archive-intended content. A `~ppa` suffix or testing-only change must not leak accidentally into the final upload.
- A security issue follows the current [Ubuntu Security Team update process](https://documentation.ubuntu.com/security-team/content/explanation/updating/#releasing-an-update) and appropriate pocket/ownership, not an ordinary sponsorship shortcut. Resolve linked bugs and CVE/USN context even when the MP description and changelog lack an `LP:` reference; a demonstrated ordinary-route security upload is `Disapprove`.

### Change intent and technical correctness

- The patch addresses the reproduced/root-caused problem, and its assumptions hold on every targeted release. Equivalent text is not automatically equivalent behavior across releases.
- Inspect affected surrounding code and packaging, including generated files or source-format behavior where relevant.
- Dependency versions, feature availability, architecture-specific behavior, and package splits support the change on each target.
- Changes to maintainer scripts, services, init/systemd integration, file paths, or package relationships receive focused install/upgrade/runtime analysis only in the affected area.
- Documentation, release notes, copyright, and translation implications are checked when the change touches them; they are not generic demands on every patch.

### Debian and upstream alignment

- Check whether the same fix already exists upstream, in Debian, in later Ubuntu releases, or in another proposed form. Conflicting fixes require an explicit choice and rationale.
- Verify forwarded links and their current state. An old forwarded patch is not necessarily accepted or still applicable.
- An Ubuntu-only decision explains why syncing or contributing to Debian is not the better endpoint where that question is relevant.

References: [Ubuntu Debian guidance](https://ubuntu.com/project/docs/how-ubuntu-is-made/concepts/debian/for-ubuntu-developers/) and [merges and syncs](https://ubuntu.com/project/docs/how-ubuntu-is-made/processes/merges-and-syncs/).

### Integration and regression risk

- ABI/API, SONAME, symbols, dependency, reverse-dependency, seed, or transition impact is assessed when the change can affect it.
- A new runtime dependency/component mismatch or main-inclusion issue is identified and routed through the current MIR/archive process.
- Co-dependent uploads and required ordering are explicit where present.
- Package-specific documented procedures are consulted when applicable.

Use current [reverse-dependency guidance](https://ubuntu.com/project/docs/contributors/advanced/check-reverse-dependencies/), [new-package documentation](https://ubuntu.com/project/docs/how-ubuntu-is-made/processes/new-packages/), and [freeze documentation](https://ubuntu.com/project/docs/release-team/freezes/) for the triggered concern. Do not duplicate NEW, MIR, SRU, or freeze specialist reviews here.

### Evidence quality and failure disposition

- Every evidence item is tied to the candidate or explicitly labelled historical/version-matched/commit-unbound. Green human claims and PPA links alone are not proof.
- The observed build/test matrix is reported without hard-coding architectures. Missing expected results are distinguished from architectures never requested.
- Real test failures, infrastructure/setup errors, pending results, no tests, all-skipped tests, and wrong/mixed versions receive different feedback.
- A suspected pre-existing failure is compared with an appropriate baseline where feasible. Nonblocking means the evidence supports that decision, not merely that the failure looks unrelated.
- A successful build does not establish that a non-gating upstream test suite passed; inspect logs when that distinction matters.

## Checks not to turn into preferences or blockers

- An old `Standards-Version` alone is not a bug; a bump requires reviewing intervening policy changes. See [Debian Policy](https://www.debian.org/doc/debian-policy/ch-source.html#standards-conformance).
- Patch filename/content style is desirable but not a strict check by itself.
- DEP-5 copyright format, additional tests, wrap-and-sort, refactor opportunities, and general modernization are not universal requirements. Require only what current policy or a concrete candidate risk supports.
- Successful builds/tests do not replace source review, SRU/NEW/freeze gates, or the human sponsor's final inspection.

When making one of these as a `Suggestion` or `Hint`, explain the practical benefit and provide a current learning link where one exists. Otherwise leave it out rather than padding the review.

## Policy language and citation check

Before emitting a documentation-backed finding:

1. Read the linked current section, not just its title.
2. Confirm that it applies to Ubuntu and to this route; Debian's queue/stable processes do not replace Ubuntu's processes.
3. Preserve normative strength. Debian Policy distinguishes requirements from recommendations in [its scope](https://www.debian.org/doc/debian-policy/ch-scope.html#scope).
4. If the document is unfinished, historical, or inconsistent with a more specific current Ubuntu rule, do not use it as settled policy.
5. If no citation survives these checks, label the reasoning as judgement instead of implying project backing.
