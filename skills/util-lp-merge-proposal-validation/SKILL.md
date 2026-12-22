---
name: util-lp-merge-proposal-validation
description: Collect read-only build and autopkgtest evidence for a public Launchpad git merge proposal, bind native package-validation to exact commits, and distinguish native results from commit-unbound manual PPA/log evidence. Use when checking an MP's current builds, test matrix, preview staleness, or PPA/autopkgtest links without sponsoring or changing anything.
---

# Launchpad merge proposal validation evidence

## Role and scope

This utility is an evidence collector, not a reviewer. It reports what Launchpad and autopkgtest expose, with deterministic per-item labels. It does **not** produce an overall pass, regression, sponsorship, or merge verdict.

It makes anonymous, read-only HTTPS **GET** requests only. It never retries jobs, uploads sources, builds packages, comments, votes, executes candidate code, or writes files.

## Prerequisites and input

- Python 3.10+; standard library only.
- Network access to `api.launchpad.net`, `launchpad.net`, and `autopkgtest.ubuntu.com`.
- A public git-backed MP web or devel API URL, for example:

  ```text
  https://code.launchpad.net/~user/ubuntu/+source/pkg/+git/pkg/+merge/123456
  https://api.launchpad.net/devel/~user/ubuntu/+source/pkg/+git/pkg/+merge/123456
  ```

Private MPs and Bazaar MPs are not supported.

## Run

From this skill directory:

```bash
python3 scripts/lp_mp_validation.py '<merge-proposal-url>'
python3 scripts/lp_mp_validation.py '<merge-proposal-url>' --json
```

Text mode is a readable rendering. JSON mode is the complete record and is preferable for automation. A successfully produced report exits 0 even when `collection_errors` is non-empty; usage errors or failure to fetch the initial MP exit 2.

## What is collected

1. **Candidate identity and observation time.** The MP, source package/repository, target repository, queue status, and UTC collection timestamp.
2. **Exact revisions, independently.** `getRefByPath` resolves source and target branch heads. The preview diff supplies its full source and target SHAs and Launchpad's own stale flag. Source-preview currency and target-preview currency are separate; one can be current while the other is stale. Both heads are resolved again after evidence collection, and a source change marks the collected native run stale.
3. **Current-head native validation.** The source repository's devel API operation

   ```text
   ?ws.op=getStatusReports&commit_sha1=<initial-source-head>
   ```

   is followed through `next_collection_link` pagination. Only `group_name=package-validation` is used, grouped by `properties.validation_id`. Reports for another SHA are never promoted to the current head. The `archive` report supplies PPA metadata but is excluded from all check counts.
4. **Native build chain.** PPA, source git build, source publications, and per-architecture binary builds are resolved through devel API URLs. The report includes raw states, build/upload log URLs, source version/series/pocket, and per-arch logs. A source git build's `version_suffix` selects its publication, so superseded PPA uploads do not validate a newer run. Native versions are expected to contain `~ppa...` and a `+git<sha-prefix>` matching the report commit.
5. **Native autopkgtests.** Requested parameters and triggers remain distinct from the actual `testpkg-version`. Raw Launchpad result/result summary, matched-result exit code, per-test outcomes, setup errors, log URL, and artifact URL are preserved. Matched results are selected only by exact report URL, unique listing-marker correlation, or a single result on a terminal report without a conflicting report URL; conflicting or uncorrelated history stays pending/unknown rather than becoming a current outcome. When Launchpad is still `Waiting` but supplies a `listing_marker`, the corresponding public result directory is inspected rather than mistaking a null report URL for absent external artifacts. Bounded log and `artifacts.tar.gz` parsing obtains actual source/test package version, summary outcomes, exit code, and relevant installed binary versions where available.
6. **Manual evidence.** Conventional PPA and `autopkgtest.ubuntu.com/results/.../log[.gz]` links are discovered in the MP description and general comments. PPA publications and build records are fetched through the devel API. Every item keeps description/comment provenance. Manual logs and publications can match a PPA and its exact source version while remaining **commit-unbound**; a version string alone is not revision proof. Only native Launchpad Git-build correlation produces `commit_binding.status=bound`.
7. **Helper errors.** API, download, gzip, and tar failures are `kind=helper_fetch` collection errors. They are not candidate validation failures. Missing completed-run artifacts additionally produce `artifact_unavailable`; an unknown actual version produces `version_unknown`.

## Labels

Labels are ordered and may coexist. In particular, `all_tests_skipped` and `wrong_or_mixed_version` can describe the same run, `pending` can coexist with `evidence_conflict`, and one architecture's `passed` never cancels another architecture's result.

| Label | Meaning |
| --- | --- |
| `passed` | A completed autopkgtest has passing evidence and no observed test failure/setup error. It says nothing about builds or other architectures. |
| `test_failed` | Autopkgtest exit 4/6 or a per-test `FAIL`. This is a completed test failure, **not a proven regression**. |
| `setup_or_network_error` | Autopkgtest setup/testbed/timeout class exit (12/14/16/20), or a recognized setup error without test outcomes. It is not `test_failed`. |
| `pending` | Launchpad/autopkgtest explicitly says waiting or pending. Absence of a report is not pending. |
| `not_reported` | No current-head native reports, or a stage/architecture is absent when current reports provide an expectation. It is not a test result. |
| `no_tests_defined` | The log explicitly reports no tests (including the `* SKIP no tests in this package` form). It is neither pass nor failure. |
| `all_tests_skipped` | All named per-test outcomes are `SKIP`. Intentional skips are neither pass nor failure. |
| `wrong_or_mixed_version` | Requested, actual source, relevant installed binary, or expected native version evidence disagrees; also used for an invalid native git suffix, wrong source package, or incoherent versions within one run. |
| `wrong_source_package` | The actual or explicitly requested test package is a different source package from the MP candidate, even if its version string matches. Its results are not candidate evidence. |
| `version_unknown` | A completed run has no actual testpkg/source version. |
| `artifact_unavailable` | A completed run's log or artifact tar could not be read, or its exit code is malformed. Raw LP results remain available separately and malformed evidence cannot produce `passed`. |
| `stale` | A side's preview SHA is not its branch head, or the source head changed during collection. Source and target fields carry this independently. |
| `source_build_succeeded`, `source_build_failed` | Source git build state. Build success does not imply tests passed. |
| `source_upload_failed` | The source stage failed to upload. This is **not** a compiler/build failure; absent downstream current results are `not_reported`. |
| `binary_build_succeeded`, `binary_build_failed` | Per-architecture binary build state. One architecture does not cancel another. |
| `build_cancelled` | The build was cancelled; it is terminal, not pending. |
| `build_superseded` | The build is for a superseded source; it is terminal, not current validation. |
| `build_blocked` | Launchpad reports a dependency wait or chroot problem. The raw state remains available and this is not a compiler verdict. |
| `preview_unavailable` | Preview metadata or the refs/SHAs needed to compare it are unavailable. Preview currency is unknown, not current. |
| `validation_unavailable` | Native status collection is incomplete. Missing reports or stages are unknown, not proven absent. |
| `evidence_conflict` | Log, artifact, and/or correlated Launchpad outcomes or exit codes disagree. Any observed failure prevents `passed`; the contradiction remains visible. |

Exit 8 by itself means “no tests **or** all non-superficial tests skipped.” If neither log nor artifact summary is available, the utility deliberately emits neither `no_tests_defined` nor `all_tests_skipped` rather than guessing.

## JSON map

- `candidate`, `observed_at`
- `revisions`: `preview_launchpad_stale`, `preview_labels`, and `source`/`target` records with initial/final heads, preview SHA, independent currency booleans, and change detection
- `native_labels`, `native_reports_complete`, `native_runs[]`: validation ID/commit, PPA, expected source versions and `expected_source_versions_complete`, `coherent_version_conflict` across reports/builds, source build/publications, binary builds, autopkgtests, actual `check_counts`, missing stages, and labels
- `manual_evidence.ppas[]`: provenance, publications, builds, and commit binding (including per-publication/per-build binding and build/PPA version match)
- `manual_evidence.complete`: whether comment and PPA/log discovery completed without truncation or caps. Incomplete discovery prevents definitive absence, association, and negative-match conclusions.
- `manual_evidence.autopkgtests[]`: provenance, PPA/version match fields, `actual_source_package_matched`, `coherent_version_conflict`, `actual_identity_conflict`, separate log/artifact identities, commit binding, and the same test evidence shape as native runs. `version_ppa_matched` requires the version, source package, PPA association, and within-run trigger/actual/installed versions to agree; conflicting candidate-trigger versions or log/artifact identities do not qualify.
- `collection_errors[]`: stage, URL, error, and `kind=helper_fetch`

There is intentionally no aggregate `verdict`, `approved`, `regression`, or `sponsor` field.

## Tests

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s scripts/tests -v
```

The small handcrafted/sanitized fixtures reduce the xwayland, cron, open-vm-tools, and rust-coreutils cases to their relevant API fields, log lines, and package inventories. Tests do not access the network.

## Limits and defensive behavior

- Only description and **general** comment links are discovered; inline diff comments and arbitrary non-conventional URLs are outside scope.
- The expected architecture matrix is not invented from a hard-coded Ubuntu architecture list. Missing architecture placeholders are added only when another current native report supplies evidence for that architecture; otherwise the observed matrix is reported as-is.
- Manual PPA/log association uses the log's `--add-apt-source=ppa:` argument. A same-provenance single-PPA fallback is allowed only when the log was read successfully and has no explicit PPA reference. An unreadable log supplies no association or native-version fallback, even if its artifact tar is readable. Multiple references set `association_ambiguous`, even when only one referenced PPA was discovered; an unresolved explicit reference likewise leaves the association unknown. PPA-less logs are compared with native candidate versions when available; that aggregate inherits any native status/publication incompleteness.
- Only triggers for the candidate source package contribute to or compare against `expected_source_versions`; dependency triggers remain in the raw request but are not candidate-version mismatches. Within one native validation run, candidate triggers, actual test packages, binary-build source versions, and selected publications must also be coherent. Native-version fallback is for PPA-less logs only—an associated PPA with unavailable publications remains unverified and cannot produce `version_ppa_matched`.
- Installed-binary reporting filters the artifact's full package inventory to the source package and packages identifiable as products of the candidate source from expected-version log lines. A small `observed_installed_packages` inventory is retained so late log-trigger backfill can recover related binaries and recheck their versions and native suffixes. It is intentionally not a dump of the entire testbed. Unusual binNMU/versioning arrangements may need human interpretation.
- Commit correlation recognizes native-style `+git<7-to-40-hex>` suffixes only together with native Launchpad Git-build evidence. Manual PPA/log evidence remains commit-unbound even if its version contains such a fragment. Other claims about commit identity are not treated as proof.
- Downloads and redirects are restricted to Launchpad and `autopkgtest.ubuntu.com`; links in MP content cannot send the helper to arbitrary hosts.
- Build logs are linked, not downloaded. Autopkgtest logs/artifacts are downloaded with 30-second timeouts, at most 8 MiB compressed and 32 MiB decompressed per item, including the entire tar stream before member parsing. JSON pages are capped at 4 MiB and 50 pages. Manual discovery is capped at 20 PPAs and 40 logs. Tar parsing reads only known regular metadata files in memory, with member/count/total bounds and no filesystem extraction or path traversal.
- Downloads use `util-launchpad-download`: at most five attempts per URL with immediate, 5 s, 30 s, and 120 s retry delays. HTTP 408/429/5xx and temporary connection failures are retryable; 401/403/404 and content/policy failures are not. Retry history is reported only on final failure. Partial output plus explicit collection errors is preferred to hiding incomplete evidence. Collection results carry a completeness flag: partial publications can still be shown, but they cannot produce a negative log or binary-build version match or `version_ppa_matched`; those conclusions remain unknown. Incomplete native status collection is `validation_unavailable`, not `not_reported`.
- Autopkgtest log parsing targets the standard `testing package ... version ...`, `@@@@ summary`, `PASS`/`FAIL`/`SKIP`/`FLAKY`, `testpkg-version`, and `testbed-packages` formats. Exit/outcome coherence is checked, including exit 2 requiring a skip or flaky result plus a non-superficial pass, exits 4/6 requiring an actual FAIL, exit 14 requiring a skip or flaky result, and no-tests evidence belonging only to exit 8 and an actual outcome marker. Superficial passes are neutral, not positive evidence. New or unusual formats can yield `version_unknown` or fewer outcomes; raw LP fields and URLs remain available for inspection.
