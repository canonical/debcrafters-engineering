# Bug style for update-excuse bugs

An `update-excuse` bug is how a migration problem is handed on. Britney links
any bug with that tag from the update-excuses page.

## Tags
- `update-excuse`, always.
- `ftbfs` only when a build actually failed. A source whose binaries are
  superseded is not an FTBFS.
- `block-proposed` only if the package must be held back.

## Title
`<package>: <version> <brief one-line description>`

Examples:
- `lz4: 1.11.1-2 autopkgtest abiTests fails on armhf`
- `c2esp: 27-12 FTBFS on all architectures: unknown type name 'cups_lut_t'`
- `libfoo-perl: 1.0-1 component mismatch: libfoo-perl in main depends on libbar-perl in universe`
- `libgweather4: 4.6.0-2 has no published binaries (superseded by libgweather 4.6.0-5)`

Rules:
- Use the version that fails. For a test, that is the TESTED version, not the
  one in -proposed. When the excuse says `pkg/unknown`, use the failing run's
  version.
- Put only a compiler diagnostic (`file:line: error:`) in a title; for a
  test-suite failure say "test suite fails"; for a test failing only because
  it wrote to stderr add "(output on stderr)". Cargo's
  `error: test failed, to rerun …` is not a title. `make: *** ... Error 1`
  and test or SSL log noise belong in the body.

## Body
- **Facts only.** Every line must be verifiable from the excuse, a log, or
  Launchpad. Never add:
  - suggestions, options, fixes or next steps;
  - invented mechanisms. For example, there is no "archive admin exception"
    for a component mismatch.
- **Show the failure.** Quote about a dozen trimmed lines of log context
  around the failure, indented, with a blank line before and after. Then link
  the ONE log being quoted. Never dump a log.
- **FTBFS per arch.**
  - If the build failed on every arch it was attempted on, quote one arch as
    the example (amd64) and list the affected arches.
  - Otherwise give each failing arch its own block and log link: the cause can
    differ per arch.
- **No binaries without a failed build.** Say so factually and quote no log.
  If another source publishes the binaries, name it and its version.
- **Another package's failing test.** File against the package whose test fails.
  Include one line saying which uploads in -proposed it holds up
  (`Held up in -proposed by this failure: ...`). Each of those packages also
  gets a task on the bug (required: it is what links the bug from that
  package's update-excuses entry).
- **When the upload in -proposed is the common factor**, add one factual sentence: the runs
  with it (count, how many with it alone, since when) all fail, and the
  version passes in N runs without it (and in a baseline run with nothing
  from -proposed, if one passes). Name other uploads it also failed with. No conclusion.
- **Debian.** When an open Debian bug is found in the same version, mention
  it. Add a `Debian/<source>` task. Give the `forwarded` URL if there is one.
- **Never write:**
  - `migration-reference/0`, in any form. It reads as if we triggered a run.
  - the package's age. It goes stale within hours.
  - `Source:` or `Builds:` link lines. The Launchpad page already has them.
  - hand-off or process text ("someone will look at this", the triage
    reasoning).
