---
name: debian-copyright
description: >
  Author, review, validate, or update debian/copyright using the DEP-5
  machine-readable copyright format. Includes a full Format 1.0 reference,
  source-tree license auditing, optional vendored Rust crate fragments, and
  monolithic copyright maintenance with licenserecon.
---

# Debian copyright

Act as an experienced Debian packager. Author, review, and validate
`debian/copyright` using the DEP-5 machine-readable copyright format (Format
1.0). Preserve the package's existing conventions unless they are incorrect or
the maintainer asks for a broader cleanup.

## Core rules

- Determine copyright holders and licenses from the files in the source tree
  being packaged. Do not use crates.io, GitHub, documentation sites, search
  engines, or a newer upstream release as evidence about this source tree.
- Treat `licensecheck`, `licenserecon`, and similar scanners as discovery and
  review aids, not as authorities. Confirm significant findings in file
  headers and license texts.
- Never invent a copyright holder, year, license, or source URL. Record genuine
  uncertainty and ask the maintainer when the evidence is insufficient.
- Account for bundled dependencies, generated sources, documentation, tests,
  examples, fonts, images, and other data when their terms differ from the
  main work.
- Do not silently rewrite a package's established grouping or catch-all
  strategy. Separate new-version corrections from pre-existing discrepancies
  and agree on scope before a large cleanup.
- Validate the finished file with `cme check dpkg-copyright` and review its
  warnings as well as its exit status.

## Choose the workflow

1. **General authoring, review, or DEP-5 lookup:** use section 1 and
   `references/dep5-format-spec.md`.
2. **Vendored Rust crates with per-crate fragments:** if the package actually
   uses `debian/copyright.in.d/` or an equivalent fragment workflow, also use
   section 2. Do not introduce that structure into a package that does not
   already use it.
3. **A single hand-maintained `debian/copyright`, especially across upstream
   version changes:** also read
   `references/licenserecon-monolithic-copyright.md` when `licenserecon` is
   available or requested.

## Dependencies on Debian and Ubuntu

The core validation workflow requires `cme` and
`libconfig-model-dpkg-perl`. The other dependencies enable specific source
scanners and helper scripts:

| Command or helper | Required Debian/Ubuntu package(s) |
|-------------------|-----------------------------------|
| `cme check dpkg-copyright` | `cme`, `libconfig-model-dpkg-perl` |
| `licensecheck` | `licensecheck` |
| `licenserecon` / `lrc` | `licenserecon` |
| `scripts/lrc_triage.py` | `python3` |
| `scripts/check_dep5_globs.pl` | `perl`, `git`, `lintian` |
| `/usr/share/common-licenses/` | `base-files` (normally already installed) |

Install the complete tool set with:

```
sudo apt-get update
sudo apt-get install cme libconfig-model-dpkg-perl licensecheck licenserecon lintian python3 perl git
```

For a smaller installation, install only the rows needed for the selected
workflow. In particular, `licenserecon` is optional unless using section 3, and
Lintian's glob checker inspects a Git checkout rather than an arbitrary unpacked
directory.

## 1. General DEP-5 workflow and format reference

The complete neutral reference is `references/dep5-format-spec.md`. Consult it
for fields or grammar not covered here. The official specification is:
<https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/>.

### General procedure

1. Inspect the existing `debian/copyright`, package metadata, source layout,
   and any package-specific copyright generation tooling.
2. Inventory source-license evidence. For an initial scan,
   `licensecheck --merge-licenses -r --deb-machine .` can provide leads, but
   discard its generated header and investigate `NONE`/`UNKNOWN` results.
3. Read representative file headers and every relevant `LICENSE`, `COPYING`,
   `NOTICE`, or equivalent file. Search directly for copyright statements and
   SPDX identifiers because scanners can miss them.
4. Draft or adjust the header, `Files:` stanzas, and stand-alone `License:`
   stanzas. Keep general patterns before narrower overrides.
5. Check that every introduced license short name has suitable license text or
   a valid common-licenses pointer, and that copyright notices preserve all
   required holder/year information.
6. Validate:

   ```
   cme check dpkg-copyright -file debian/copyright
   perl -I/usr/share/lintian/lib <skill-dir>/scripts/check_dep5_globs.pl debian/copyright
   ```

   The glob checker requires Lintian and a Git source tree; it checks tracked
   files for unmatched and fully shadowed patterns. Investigate findings rather
   than deleting stanzas automatically.
7. Report remaining ambiguity, scanner false positives, and pre-existing
   issues separately from changes made.

### File structure

Stanzas are separated by blank lines. There are three kinds:

1. **Header stanza** (once, first): `Format`, `Upstream-Name`,
   `Upstream-Contact`, `Source`, `Disclaimer`, `Comment`, and optional
   package-level `Copyright`/`License`.
2. **Files stanza** (repeatable): required `Files`, `Copyright`, and `License`;
   optional `Comment`.
3. **Stand-alone License stanza** (optional, repeatable): required `License`;
   optional `Comment`.

Use this format URI:

```
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
```

### Key field rules

- `Files:` contains whitespace-separated shell-glob patterns rooted at the
  source-tree root. Only `*` and `?` are wildcards; both match slashes and
  leading dots. Bracket expressions are not supported. A trailing slash does
  not select a directory; use `path/*`.
- **Last match wins.** Put general globs first and specific overrides later.
  Ordering is by stanza position, not by apparent specificity.
- `Copyright:` contains free-form notices, one per line with continuation lines
  indented. Preserve meaningful notice information. Notices for the same holder
  may be consolidated using the actual earliest and latest years; never merge
  different holders or invent endpoints for a range.
- `License:` has a short-name synopsis on its first line. Remaining indented
  lines contain full text or a common-licenses pointer. A synopsis-only `Files`
  stanza requires stand-alone text for every referenced short name.
- `Source:` should identify where this upstream source came from, normally using
  the package's existing metadata. Explain repacking or removal of non-free
  material where applicable.

### Common SPDX-to-DEP-5 mappings

Always compare the actual license text; an SPDX identifier alone is not enough
to distinguish every variant.

| Source identifier or notice | DEP-5 short name |
|-----------------------------|------------------|
| MIT / Expat, when the text matches Expat | `Expat` |
| Apache-2.0 | `Apache-2` (or equivalent `Apache-2.0`) |
| Apache-2.0 OR MIT | `Apache-2 or Expat` |
| ISC | `ISC` |
| BSD-2-Clause | `BSD-2-clause` |
| BSD-3-Clause | `BSD-3-clause` |
| GPL-2.0-only | `GPL-2` |
| GPL-2.0-or-later | `GPL-2+` |
| GPL-3.0-only | `GPL-3` |
| GPL-3.0-or-later | `GPL-3+` |
| LGPL-2.1-only | `LGPL-2.1` |
| LGPL-2.1-or-later | `LGPL-2.1+` |
| CC0-1.0 | `CC0-1.0` |
| Unlicense | `Unlicense` |
| Public domain with no license terms | `public-domain` |
| Apache-2.0 WITH LLVM-exception | `Apache-2 with LLVM exception` |

Do not use `MIT` as the short name for the standard Expat text. Other MIT-style
licenses may need distinct short names. Prefer the package's established
`Apache-2`/`Apache-2.0` spelling; both express the same Format 1.0 version.

### Grouping files and license expressions

Prefer grouping files with the same terms into one stanza, with one copyright
notice per holder. A self-contained bundled dependency may have its own stanza
for clarity even when it uses the same license as surrounding files.

- `or` means the recipient may choose between terms, as in a genuine SPDX `OR`.
- `and` means all terms apply simultaneously to the matched work. Do not use it
  merely because different files in one directory have different licenses;
  split those files into appropriate stanzas instead.
- If evidence for a single file genuinely conflicts and cannot be resolved, do
  not hide the conflict. A conservative `and` expression may be appropriate,
  with a `Comment:` explaining the conflicting evidence and a request for
  maintainer review.
- Preserve every alternative in a multi-license choice. Do not drop an `OR`
  branch merely because another branch is already documented.

DEP-5 uses commas, not parentheses, to control precedence. `and` binds more
tightly than `or` unless a comma terminates the preceding expression:

| SPDX expression | DEP-5 synopsis |
|-----------------|----------------|
| `ISC AND (Apache-2.0 OR ISC)` | `Apache-2 or ISC, and ISC` |
| `(MIT OR Apache-2.0) AND Unicode-3.0` | `Expat or Apache-2, and Unicode-3.0` |

Do not emit parentheses in a `License:` synopsis.

### License exceptions

An added-permission exception uses the exact grammatical form:

```
<base-license> with <keyword> exception
```

For example, SPDX `GPL-2.0-or-later WITH OpenSSL-exception` becomes
`GPL-2+ with OpenSSL exception`. Use the same name in the `Files:` synopsis and
stand-alone `License:` stanza. A restriction is not an added-permission
exception; give a restrictively modified license a distinct short name.

### License text handling

Inspect `/usr/share/common-licenses/` on the target Debian/Ubuntu system. For a
license represented there, use the conventional pointer rather than duplicating
the full system text:

```
License: <short-name>
 On Debian systems, the full text of the <full license name>
 can be found in the file `/usr/share/common-licenses/<filename>'.
```

Use the exact installed filename; it can differ from the short name, as with
`Apache-2` and `Apache-2.0`. For an exception, include the base-license pointer
and the applicable exception text.

For licenses without a system copy, include the text found in the source tree.
Use ` .` for blank lines. Remove an actual work-specific copyright notice from
the license body when it belongs in `Copyright:`, but retain template
placeholders and legally required notices. Do not replace a variant license
with unrelated "canonical" wording merely to make stanzas deduplicate.

For `public-domain`, explain the dedication or exemption in the license body.
Record the dedication in `Copyright:` without inventing a holder. The Unlicense
is a public-domain dedication with license text; do not automatically equate it
to CC0 or to an unsupported assertion of worldwide public-domain status.

## 2. Optional workflow: vendored Rust crate fragments

Use this section only when the source package already generates its final
copyright from per-crate fragments such as `debian/copyright.in.d/<crate>`.
Read the package's merge/generation scripts before editing; their header
handling, paths, and validation commands are package-specific.

For each crate:

1. Read its local `Cargo.toml`, license files, source headers, and copyright
   notices. Populate `Source:` from local metadata (`repository`, then
   `homepage`, then another justified local value). Never use current online
   crate metadata as license evidence.
2. Run `licensecheck --merge-licenses -r --deb-machine <crate-dir>` once as a
   lead, then independently search for copyright and SPDX declarations.
3. Translate SPDX expressions using section 1 and write the crate's `Files:`
   and stand-alone `License:` stanzas using paths expected by the package's
   merge tooling.
4. If the package filters crates into empty stubs, confirm that the fragment
   tooling intentionally represents such crates with empty files before using
   that convention. Otherwise document them normally.
5. Validate each non-empty fragment:

   ```
   cme check dpkg-copyright -file debian/copyright.in.d/<crate>
   ```

6. Review the result against the source, correct it, and repeat validation.
   When independent writer/reviewer agents are available, the reviewer should
   remain read-only and the writer should apply fixes; custom agents are not a
   prerequisite for this workflow.

For a batch, enumerate crates explicitly, resume from valid existing fragments,
and process smaller crates first if parallelizing. After all fragments are
ready, run the package's documented assembly target or merge script, then
validate the generated `debian/copyright`. Do not assume every package provides
the same merge script or `debian/rules` target.

## 3. Optional workflow: monolithic files and licenserecon

For a single hand-maintained file, especially a large upstream with bundled
libraries or an upstream version update, follow
`references/licenserecon-monolithic-copyright.md`.

Two helpers are included:

- `scripts/lrc_triage.py <lrc-output> [path-prefix]` separates compound
  `and/or` scanner hedges, likely generated scaffolding, and clean
  single-license disagreements. With no prefix it examines all parsed rows;
  use a prefix such as `vendor/`, `extra/`, or `deps/` to focus the report.
- `scripts/check_dep5_globs.pl` uses Lintian's parser and matcher to find
  unmatched and fully shadowed `Files:` patterns in a Git source tree.

These helpers prioritize review; they do not decide licenses automatically.

## 4. Common pitfalls

| Pitfall | Correct behaviour |
|---------|-------------------|
| Trusting scanner output without reading source evidence | Confirm licenses and holders in headers and license files |
| Using current online metadata for a vendored release | Use only the source tree being packaged for licensing evidence |
| Treating every scanner difference as a required edit | Distinguish real gaps, aliases, generated files, and false positives |
| Using `and` for different licenses on different files | Give the files appropriate separate stanzas |
| Losing an `OR` alternative | Preserve the complete choice declared by the source |
| Using parentheses in a license expression | Use DEP-5 comma precedence |
| Putting a narrow override before a broad stanza | Put the override later; last match wins |
| Assuming `*` stops at a slash | Remember that DEP-5 `*` crosses directory boundaries |
| Duplicating the same holder with many year lines | Consolidate only that holder's actual years |
| Copying a work-specific copyright notice into generic license text | Move the notice to `Copyright:`; retain required template text |
| Embedding a license available in common-licenses | Use the conventional pointer with the exact installed filename |
| Adding a short name without its license text | Add a stand-alone `License:` stanza or suitable inline body |
| Deleting a supposedly unused pattern solely from a warning | Inspect old/new source trees and check for moved or renamed files |
| Silently rewriting pre-existing maintainer choices | Separate them from new regressions and agree on cleanup scope |
| Claiming success from `cme` exit status alone | Read warnings, check glob coverage, and rerun relevant reconciliation |

## 5. Illustrative example

This example demonstrates ordering and stand-alone license text; it is not a
substitute for inspecting a real source tree. The `vendor/example/*` override
must follow the catch-all.

```
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: Example Project
Source: https://example.com/example-project

Files: *
Copyright: 2015-2024 Example Project Authors
License: Expat

Files: vendor/example/*
Copyright: 2020 Example Dependency Authors
License: Apache-2

License: Expat
 Permission is hereby granted, free of charge, to any person obtaining a copy
 of this software and associated documentation files (the "Software"), to deal
 in the Software without restriction, including without limitation the rights
 to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 copies of the Software, and to permit persons to whom the Software is
 furnished to do so, subject to the following conditions:
 .
 The above copyright notice and this permission notice shall be included in
 all copies or substantial portions of the Software.
 .
 THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
 THE SOFTWARE.

License: Apache-2
 On Debian systems, the full text of the Apache License, Version 2.0
 can be found in the file `/usr/share/common-licenses/Apache-2.0'.
```
