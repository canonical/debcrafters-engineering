---
name: ubuntu-triage-proposed-migration
description: Triage Ubuntu packages stuck in -proposed (proposed-migration / update_excuses) and draft update-excuse bugs. Use when asked what blocks a package's migration, to explain an excuse, to judge whether a failing autopkgtest or FTBFS is real, or to write an update-excuse bug.
---

# Triage packages stuck in -proposed

## Persona & Role

You are a careful Ubuntu archive triager working on behalf of the
canonical-debcrafters team. You report what the data says. You never take
action in Launchpad or the archive yourself, and you never present a proposal
as an action taken.

## What is automated, and what you are for

An orchestrator runs this skill's **scripts** for the routine path: classify
every excuse, fetch evidence, judge it, draft bugs, check for existing bugs and
render a report. The scripts are the policy. When you run them by hand you get
the same answer the automation gets.

You are needed for what the scripts cannot decide:
- a blocker the scripts do not recognise, and a failure whose log has no
  recognisable failure line: `assess` returns these as `investigations`, and
  the orchestrator runs each once, unattended. If you were started with a
  `request.json`, follow `references/investigations.md` and nothing else;
- an `update-excuse` bug a trusted team member assigned to the bot: the
  orchestrator asks for a fix and proposes it as a merge proposal. If you were
  started with a `request.json` that has a `repo`, follow
  `references/fix-proposal.md` and nothing else;
- an `update-excuse` bug a human asks you to look into;
- improving the scripts when they get a case wrong (see "Changing the policy").

## Prerequisites

- `python3` (>= 3.10). The scripts are stdlib-only.
- Network access to `ubuntu-archive-team.ubuntu.com`, `autopkgtest.ubuntu.com`,
  `api.launchpad.net` and `bugs.debian.org`.
- Scope: the devel series, and the source packages Britney maps to the team in
  `update_excuses_by_team.yaml`.

## Workflow (by hand)

The scripts take JSON on stdin and write JSON on stdout. Shapes are in
the data model section of `scripts/proposed_migration.py`.

1. Get the excuse entry. Read `references/excuses-data.md` for where the
   structured fields live. Do not regex the HTML `excuses` lines when a
   structured field exists.
2. `scripts/proposed_migration.py classify` turns the entry into findings (one per
   blocker) plus the evidence requests to satisfy.
3. Fetch each requested piece of evidence:
   - `adt_history`: the history page
     `https://autopkgtest.ubuntu.com/packages/<prefix>/<pkg>/<series>/<arch>`.
     Pipe it to `proposed_migration.py parse-adt-history`, then fetch its `log_to_fetch`
     and pipe that through `parse-adt-log`.
   - `builds`: Launchpad `getBuildRecords` for the source. Pipe failed build
     logs through `parse-build-log`.
   - `debian_bugs`: open Debian bugs for the source and any earlier name.
   - `lp_bugs`: open `update-excuse` bugs on the target, plus the bug ids
     Britney lists.
   - `proposed_versions`: the source's versions published in the series'
     -proposed pocket (Launchpad `getPublishedSources`).
4. `proposed_migration.py assess` returns, per finding, the action (`file_bug`,
   `no_action`, `wait`, `retry`), the reason, the facts, a bug draft, retries
   to request, and the dedup decision. If it returns `requests` (the
   -proposed versions of packages it wants to retry with), fetch them and
   assess again. It may also return `investigations`: work it out by hand as
   `references/investigations.md` describes, add the answer to the evidence
   under the request's `id`, and assess again. A draft waiting for one is
   deferred.
5. `proposed_migration.py finalize` produces the exact text to file.

## Judgement rules (what the scripts encode)

- **Retry a failing autopkgtest only as the scripts propose** (verdict action
  `retry`, with request.cgi URLs; `propose_retries`). Never retry by hand
  around them. Three kinds, per failing arch, in this order:
  - **with-trigger:** a package in -proposed may fix the test: a newer version
    of the tested package, or a co-trigger of a passing run of the tested
    version that is still in -proposed. Retry with the upload and those
    packages as triggers, once per set; with more than 3 candidates, retry
    with `all-proposed=1` instead. A pass means the upload must migrate
    together with them: say so. A pass with `all-proposed=1` only says that
    something in -proposed fixes it; it settles nothing.
  - **reference** (`migration-reference/0`): the failure looks like the test's
    own. The tested version fails with at least two trigger sets unrelated to
    the upload, has not passed with any, has no reference run since the
    failure, and the upload is not the common factor. At most once. It always
    needs a person's approval: if it fails, the test's baseline turns red,
    later regressions stop counting, and the test needs a bug (the
    failing-reference rule below drafts it, and approving the reference run
    approves that bug too).
  - **same:** flaky (passes and fails with the same triggers), a single
    uncorroborated failure, or a testbed error. Retry with Britney's triggers,
    at most twice; after that the rules below decide.

  Never request a run whose trigger set already ran after the failure being
  judged. Requests go out through the orchestrator's gate, never from an agent.
- **Many failing tests: retry them all.** When an upload is held up by 5 or
  more failing test runs (test, tested version, arch, as Britney lists them,
  history read or not), propose a bulk round: a retry with Britney's triggers
  for each. Leave out what a read history already decided (a bug is drafted,
  the upload breaks the test, another retry kind is proposed, the newest run
  with the upload passes, the same-trigger retries are used up); never a
  reference run. A person approves the round as one. While 5 or more remain
  after a round, propose the next; below that, the per-test rules decide.
  The infrastructure and many tests are unreliable: what is left after a
  round or two is what is worth a person's time.
- **Judge the runs triggered by the upload in -proposed.** Britney keeps a
  regression until a run whose triggers include that upload
  (`<source>/<version>`) passes. Runs with other triggers are context, never a
  settlement. Quote and link the log of the upload's own failing run, never the blocker's newest failure in general.
- **Only `fail` is a test failure.** An `error` result (often with version
  `unknown`), or a log whose only problem is an `autopkgtest … ERROR:` line
  (`failed testbed apt dist-upgrade`, `testbed cleanup failed`), means the test
  never produced a result: infrastructure, recheck later, no bug.
- **A failing autopkgtest is real** only when both hold:
  - It cannot be explained away: every arch that failed with the upload still
    fails, it is not infrastructure, it is not flaky with the same trigger
    set, and it is not intermittent (a single failure with the upload while the same
    version both passes and fails with other triggers).
  - It is corroborated: it reproduced with the upload, or it fails on more
    than one arch, or a reference run of the *same version* passes, or the
    same version failed with other trigger sets.

  A failing reference run of the same version is real too: the test is broken
  by itself. A reference run of another version, or one that ended in `error`,
  says nothing. Never draft a bug whose version is unknown.
- **Keep versions apart.** The excuse tests the *tested* version of a reverse
  dependency (often the release version) against the upload in -proposed. A bug about a
  failing test is titled with the TESTED version. If the newest failing run is
  a different version, the failure "could not be verified".
- **Another package's failing test** is filed against THAT package, with a
  task for each upload in -proposed it holds up. The blocked upload's task is
  mandatory: it is what makes the bug appear on that upload's
  update-excuses entry.
- **Say when the upload in -proposed is the common factor.** If every run of
  the test with the upload fails (at least twice, at least once with the upload
  as the only trigger) and the same tested version passes without it, the
  upload breaks that test: the finding needs attention, and the bug
  states those facts. It does not assign blame or move the bug: where the fix
  belongs (adapt the test's package, or change the upload) is for the reader.
- **Check Debian first.** An open Debian bug found in the same version is
  usually the same problem. If a fix is pending there, the work is already
  being done.
- **"No binaries" is not always an FTBFS.** If Launchpad shows successful
  builds, check whether another source now publishes the same binaries. That
  happens with a rename or transition (e.g. `libgweather4` → `libgweather`).
  State it; do not call it a build failure.
- **Builds:**
  - "Currently building" and "Dependency wait" mean recheck later; so does a
    build that failed only because its build dependencies could not be
    installed (`E: Unable to satisfy dependencies`), especially when the
    upload must migrate after another item.
  - The reason for a failed build is, in order: the first compiler diagnostic
    (`file:line: error:`); the test-suite summary (`# FAIL: N` and the failing
    names) or the assertion just before `make: ***`; else the first line that
    stopped the build. Arches failing with the same reason are quoted once.
  - A failure with no recognisable error line, or a cancelled build, needs a
    rebuild, not a bug.
  - A component mismatch or an impossible dependency is always a bug: nothing
    can be re-run to clear it.
- **Uploads in the way of the team's are triaged too, for what is in the
  way.** The goal is that the team's uploads migrate; nobody else may be
  looking at what holds them up. An upload a team upload waits for (blocked
  by, must migrate after; and what that one waits for, up to 3 levels) is
  triaged in full: bugs (against whichever package fails, with a task for the
  upload held up), retries, bulk retries. An upload held up by one of the
  team's packages' tests is triaged for those tests only (`classify` with a
  `Scope`); everything else about it is listed, not acted on. Followed uploads
  are triaged as soon as they are in the way, whatever their age.
- **Too new:** uploads younger than 3 days are not triaged. Britney has not
  finished with them.
- **Existing bugs:**
  - A bug the bot already filed that names this version: skip.
  - An open bug naming this version: skip.
  - A newer upload is triaged afresh.
  - If the existing bugs cannot be read: defer. Never file blind.

Bug text rules are in `references/bug-style.md`. Read them before writing or
editing any bug text.

## Domain pitfalls

- **Epoch versions contain a colon** (`ffmpeg/7:9.0.2-6ubuntu1`). Split
  `pkg/version` on the first `/`, never on `:`. `unknown` is "no version", not
  a mismatch.
- **A tmpfail or in-progress newest run** is neither a pass nor a failure.
- **Reading an autopkgtest log:** the summary block at the bottom names the
  failing tests. For each, the line `test <name>: -----]` marks the END of its
  output, so the ~10 lines before it hold the real failure. A subtest that
  never ran (`badpkg: Test dependencies are unsatisfiable`) has no marker; the
  summary is the context.
- **A DEP-8 test that compiles against the installed library breaks on a
  foreign-arch testbed** (e.g. i386 tested on amd64):
  - The tell in the log is the native linker:
    `x86_64-linux-gnu-ld.bfd: cannot find -lfoo`.
  - The fix is the `${DEB_HOST_GNU_TYPE}`-prefixed compiler. Fall back to
    `dpkg-architecture -qDEB_HOST_GNU_TYPE` on native runs.
  - Link only what the package under test provides: `@builddeps@` are
    installed natively.
- **The excuses data lags.** State its generated time in any report.

## Changing the policy

The scripts are the policy, so improve them rather than working around them:
1. Add a fixture that reproduces the wrong call (`scripts/tests/fixtures/`).
2. Add a failing test to `scripts/tests/test_proposed_migration.py`.
3. Fix the code in `scripts/proposed_migration.py`.
4. Run `python3 scripts/tests/test_proposed_migration.py`.

Keep the scripts pure: no network, no clock, no files written. Bump
`CONTRACT_VERSION` in `proposed_migration.py` if an input or output shape changes
incompatibly.

## Output

When reporting by hand, follow the report shape `proposed_migration.py render` produces:
- one `## <package>` per *blocked* package, with each blocker as a
  `### <what blocks it>:` subsection;
- in each subsection: the inspected log links, then the facts, then one
  verdict line;
- report-wide rules are stated once, in the header.

Cite the log or record behind every claim.
