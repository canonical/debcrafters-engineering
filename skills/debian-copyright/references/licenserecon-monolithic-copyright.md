# Maintaining a monolithic debian/copyright with licenserecon

Use this workflow for a single hand-maintained `debian/copyright`, especially
for a large source tree, bundled third-party dependencies, or an upstream
version update. The DEP-5 rules in `SKILL.md` and `dep5-format-spec.md` still
apply; this document covers discovery, triage, editing, and verification.

`licenserecon` (`lrc`) compares license information derived from the source tree
with `debian/copyright`. Its output is review evidence, not an instruction to
make every row disappear.

## 1. Establish scope and a baseline

1. Inspect `git status`, recent history for `debian/copyright`, and staged or
   unstaged changes. The maintainer may already have started the update.
2. Work from a clean source snapshot when possible. Build products and other
   untracked files can contaminate scanner results. Do not discard the
   maintainer's changes to obtain cleanliness; preserve them and account for
   them in the review.
3. On a version update, compare the old and new source trees or import tags.
   Added paths are high-priority review targets:

   ```
   git diff --name-status <old-source-revision> <new-source-revision> -- . ':(exclude)debian'
   git diff --name-only --diff-filter=A <old-source-revision> <new-source-revision> -- . ':(exclude)debian'
   ```

   Use the repository's actual revision names. Also inspect changed top-level
   license and notice files.
4. Decide whether the task is a focused version update or a full copyright
   audit. Do not turn a small update into an unrequested rewrite of historical
   stanzas. Record pre-existing issues for maintainer review.

A small tree may produce only a few rows; read those directly. Programmatic
triage is intended for output too large to inspect comfortably.

## 2. Run and parse licenserecon

Run from the source-package root and save output outside the source tree:

```
licenserecon > "${TMPDIR:-/tmp}/lrc-output.txt" 2>&1
```

It can be slow on large trees. Common exit statuses are 0 for no differences,
1 for failure to run, and 3 for license differences; confirm the installed
version's documentation if behaviour differs.

A typical difference row has this shape:

```
<debian/copyright license> | <licensecheck result> <path>
```

Parse robustly: split at the first `|`, then take the last whitespace-separated
token on the right as the path. Composite scanner results containing `and/or`
make a "two spaces before the path" regex unreliable.

Bucket rows by top-level directory, bundled component, and license pair. This
usually separates a small number of useful findings from large groups of
repeated scanner noise.

The included helper automates a first pass:

```
python3 <skill-dir>/scripts/lrc_triage.py "${TMPDIR:-/tmp}/lrc-output.txt"
python3 <skill-dir>/scripts/lrc_triage.py "${TMPDIR:-/tmp}/lrc-output.txt" vendor/
```

The optional prefix limits output to a subtree such as `vendor/`, `extra/`, or
`deps/`. Without a prefix, all parseable rows are considered.

## 3. Triage without losing real findings

Separate these categories:

- **Compound `and/or` results:** often secondary detections or scanner hedges.
  Inspect representative files before dismissing a whole group.
- **Clean single-license disagreements:** the scanner reports one license that
  differs from the stanza. These deserve a second pass even after compound rows
  are understood; they can reveal copyleft mislabeled as permissive code, a
  missed BSD advertising clause, or a newly uncovered source file.
- **Likely generated scaffolding:** autotools output, `configure`, `ltmain.sh`,
  `aclocal.m4`, and REUSE license-text deposits often need different handling
  from authored source. Confirm generated provenance in the file itself.
- **Hand-written build tooling:** `build.sh`, `BUILD.bazel`, CMake modules,
  fuzzing harnesses, and code generators are real authored files. Never dismiss
  them merely because their paths sound build-related.
- **Aliases:** different names may represent the same terms. Confirm textual
  equivalence before adding an `lrc.config` alias.
- **Newly uncovered files:** an empty copyright-side value can mean no `Files:`
  pattern matched. Add appropriate coverage after reading the file header; do
  not assume the nearest directory's license.

The helper's scaffold filter is only a heuristic and can hide real findings as
well as surface false suspects. Review its pair summary, including example
paths in the scaffold bucket, before declaring the output clean.

For any significant disagreement:

1. Read the actual file header and nearby license/notice files.
2. For a bundled component, use its own license text and representative headers
   as the tiebreaker, not merely the most frequent scanner label.
3. Distinguish a file containing license-text data from a file governed by that
   license. A license template or REUSE deposit is not necessarily licensed
   under the text it contains.
4. Check whether the issue was introduced by the current update or predates it.
5. Record unresolved conflicts explicitly rather than guessing.

Mechanical checks can help classify BSD-family text, but always read the whole
notice:

- an advertising clause can indicate `BSD-4-clause`;
- a non-endorsement clause without the advertising clause can indicate
  `BSD-3-clause`;
- neither may indicate `BSD-2-clause`;
- "Lesser" or "Library General Public License" indicates LGPL, after which the
  exact version and "or later" language still must be read.

## 4. Edit carefully

- Put general stanzas first and narrow overrides after them. Last match wins by
  document position, not specificity.
- Give a self-contained bundled dependency its own stanza when that improves
  attribution and clarity. Preserve meaningful per-file exceptions with later,
  narrower stanzas.
- Add a stand-alone `License:` paragraph for each new short name referenced only
  by a synopsis. Text embedded in a `Files:` stanza does not declare a reusable
  stand-alone paragraph.
- Use `/usr/share/common-licenses/` pointers where appropriate and source-tree
  text otherwise. Do not replace a real variant with generic wording.
- Preserve existing valid maintainer conventions and unrelated copyright
  notices. Keep a focused update focused.
- If a catch-all deliberately covers a component despite embedded notices,
  discuss the discrepancy and scope with the maintainer rather than silently
  changing or preserving a legally significant choice.

### Glob precision traps

DEP-5 `*` matches `/`. A pattern such as `vendor/*/CMakeLists.txt` can match
nested files at many depths, not just one file per immediate component. When
only specific paths are intended, enumerate them or use a pattern whose actual
matches have been checked.

Similarly, `foo-*.h` does not match sibling `foo.h`. Check for base-name and
suffixed variants before relying on such a pattern.

Do not delete every path named by a superfluous-pattern warning. It may have
moved or been renamed. Compare old and new trees; update the path if it moved,
read the new file's notices, and remove the pattern only if coverage is truly
obsolete.

## 5. Validate structure and coverage

Run the model checker after each coherent batch:

```
cme check dpkg-copyright -file debian/copyright
```

Read warnings even when the command exits 0. Typical findings include:

- a `Files:` line accidentally indented as a continuation;
- an orphaned stanza without `Files:`;
- an empty mandatory `Copyright:` value;
- a misspelled field such as `Comments:` instead of `Comment:`;
- a referenced short name without a stand-alone paragraph;
- an unused stand-alone license paragraph after a license-name correction.

Do not blindly remove every unused paragraph or unknown copyright value; first
understand whether it is intentional package documentation.

When Lintian and Git are available, also run:

```
perl -I/usr/share/lintian/lib <skill-dir>/scripts/check_dep5_globs.pl debian/copyright
```

It reports `NO_MATCH` and `FULLY_SHADOWED` patterns against tracked files.
Licenserecon and this checker do not perform identical structural checks, so a
quiet license diff does not replace this pass.

Licenserecon may also emit structural warnings such as out-of-order or
superfluous glob patterns. Separate these from `|` license rows and inspect the
indicated stanzas; reported line numbers may be approximate.

## 6. Iterate and measure

Re-run licenserecon after meaningful batches and track both difference rows and
structural warnings:

- A falling difference count generally indicates convergence.
- A rising count often means a new broad glob has mislabeled files.
- A flat count with structural warnings disappearing can be a successful focused
  update when remaining rows are confirmed pre-existing or false positives.
- Exit 0 is not the only acceptable outcome if the maintainer intentionally
  retains documented scanner aliases or out-of-scope historical differences;
  report those residuals precisely.

For a focused version update, success normally means new files are covered, no
new mislabeling was introduced, relevant structural findings are resolved, and
all remaining differences are understood and disclosed.

## 7. Use lrc.config only for confirmed tool-level decisions

If the package uses `debian/lrc.config`, consult the installed example or
documentation (commonly `/usr/share/lrc/lrc.config`) for its exact syntax.
Aliases can equate confirmed scanner names, and directory exclusions can omit
intentionally unscanned paths.

Do not use aliases or exclusions to conceal a genuine licensing error. After
adding a recursive-looking exclusion, verify nested paths: some versions or
configurations require deeper leaf directories to be listed explicitly.

## Pitfall summary

| Pitfall | Correct behaviour |
|---------|-------------------|
| Reading a huge diff linearly | Bucket and parse it, then inspect representative evidence |
| Parsing paths by whitespace alignment | Split at the first `|` and take the final token as the path |
| Treating all `and/or` rows as noise | Inspect representatives and still perform the clean-row second pass |
| Dismissing all build files as generated | Check provenance and actual copyright/license headers |
| Trusting the most frequent scanner label over a component license | Read the component's own license and representative headers |
| Using a broad `*/filename` glob for immediate children only | Remember `*` crosses `/`; enumerate or verify actual matches |
| Placing a per-file override before its component glob | Move the narrow override after the broad stanza |
| Editing copyright to silence a mere name alias | Confirm equivalence and use the package's lrc alias mechanism |
| Removing all historical differences during a small update | Preserve scope; report pre-existing issues separately |
| Declaring success solely from one tool | Combine source inspection, `cme`, glob checks, reconciliation, and residual reporting |
