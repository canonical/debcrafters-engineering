# DEP-5 / machine-readable debian/copyright — Format 1.0 reference

A faithful, neutral summary of the official specification:
<https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/>
(Format version 1.0; spec tracked in Debian Policy, e.g. 4.7.4.1).

This is the **general format reference** for any `debian/copyright` work —
authoring a file from scratch, reviewing one, or validating one — independent
of the optional vendored-Rust and licenserecon workflows in SKILL.md. Use it as
a lookup. The conventions in SKILL.md §1 layer on top of this specification;
where SKILL.md is silent, this document and the official specification are
authoritative.

The `Format:` URI declaring this version is exactly:
```
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
```
The old `http://` form is also valid and parsers must treat both as identical;
the `https` form is preferred. Use of the whole format is **optional** for a
package, and nothing in it overrides Debian Policy's requirements on the detail
or granularity of copyright/license documentation.

---

## 1. File syntax

The file uses the **same syntax as Debian control files** (Debian Policy §5.1):
stanzas (paragraphs) separated by blank lines, `Field: value` lines, and
folded/continued values. Notes:

- **Extra fields** may be added to any stanza. No prefix is needed; just avoid
  names close to standard ones so typos are easy to catch.
- The file has **two or more stanzas**; at minimum **one header stanza plus one
  Files stanza**. The first stanza is always the header.

### Four field value types

Every field is defined as exactly one of these value types:

| Type | Meaning | Example field |
|------|---------|---------------|
| **Single-line** | The entire value sits on one line. | `Format` |
| **Whitespace-separated list** | Values split on any whitespace (space, tab, **or newline**); may span many lines. | `Files` |
| **Line-based list** | One value per line. | `Upstream-Contact` |
| **Formatted text** | Same folding rules as a control file `Description` long description (blank lines written as a single `.` indented by one space). Sometimes the **first line is a synopsis**, like `Description`'s short description. | `License` (with synopsis), `Source`/`Disclaimer`/`Comment`/`Copyright` (no synopsis) |

---

## 2. The three stanza kinds

### 2.1 Header stanza (exactly once, first)

Allowed fields:

| Field | Status |
|-------|--------|
| `Format` | **required** |
| `Upstream-Name` | optional |
| `Upstream-Contact` | optional |
| `Source` | optional |
| `Disclaimer` | optional |
| `Comment` | optional |
| `License` | optional |
| `Copyright` | optional |

Header-level `Copyright` and `License` **complement but do not replace** the
per-`Files` fields. When present they summarise the copyright notices or
redistribution terms for the **package as a whole** — e.g. to clarify the
combined terms when a work is offered under both a permissive and a copyleft
license, or to document a **compilation copyright/license**. Rule: `License`
may appear in the header **without** `Copyright`, but `Copyright` alone in the
header is **not** sufficient.

### 2.2 Files stanza (repeatable)

Allowed fields:

| Field | Status |
|-------|--------|
| `Files` | **required** |
| `Copyright` | **required** |
| `License` | **required** |
| `Comment` | optional |

The simplest possible body is a single stanza with `Files: *` stating the
license and copyright for the whole package. Only the license and copyright
information **required by the Debian archive** must be listed.

### 2.3 Stand-alone License stanza (optional, repeatable)

Allowed fields: `License` (**required**), `Comment` (optional).

Used to give the **full text of a license once**, instead of repeating it in
every `Files` stanza that references it. The **synopsis (first line)** must be a
**single** license short name, or a short name followed by a single license
exception — never an `or`/`and` expression.

---

## 3. Fields (definitions)

- **`Format`** — single-line URI of the format spec (the 1.0 URL above).
- **`Upstream-Name`** — single-line; the name upstream uses for the software.
- **`Upstream-Contact`** — line-based list; preferred address(es) to reach
  upstream. Free-form, but conventionally RFC5322 addresses or URIs.
- **`Source`** — formatted text, no synopsis; where the upstream source came
  from (usually a URL, but may be free-form). **Debian Policy §12.5 requires
  this** unless there are no upstream sources (native packages). If non-free
  parts were removed from upstream, explain that here.
- **`Disclaimer`** — formatted text, no synopsis; used by **non-free or contrib**
  packages to state they are not part of Debian and why (Policy §12.5).
- **`Comment`** — formatted text, no synopsis; any extra information (e.g. an
  upstream e-mail justifying the license, or how a DFSG-free fork was made).
- **`License`** — formatted text **with synopsis**; see §4–§5.
- **`Copyright`** — formatted text, no synopsis; one or more free-form copyright
  statements. If a work has **no copyright holder (public domain)**, record
  that fact here. The field may copy the original notice **exactly** (including
  the word "Copyright"), or shorten/merge statements **as long as no information
  is lost**.
- **`Files`** — whitespace-separated list of glob patterns; see §6.

### Copyright field — merging holders and years (canonical example)

You may gather several holders/years into one stanza even when no single file
carries them all. If file A has `Copyright 2008 John Smith` /
`Copyright 2009 Angela Watts` and file B has `Copyright 2010 Angela Watts`, one
stanza may cover both with:
```
Copyright: 2008 John Smith
           2009, 2010 Angela Watts
```
(Continuation lines are indented; one logical notice per holder, years merged.)

---

## 4. The License field — synopsis + body

`License` is formatted text whose **first line is a synopsis**: an abbreviated
short name, or an expression combining short names (see §5). In each context:

- **Header stanza** — license of the package as a whole (may be simplified vs.
  the union of per-file licenses).
- **Files stanza** — terms for the files matched by that stanza's `Files`.
- **Stand-alone License stanza** — terms for whichever stanzas reference it.

**Body rules:**

- If the synopsis is the **only** line, then every short name (and any
  short-name-plus-exception) in it **must** be described in a **stand-alone
  License stanza** elsewhere in the file.
- Otherwise the field should either **include the full license text** OR a
  **pointer to `/usr/share/common-licenses`**. The text must satisfy both
  Policy §12.5 (ship a copy of the distribution license) and any warranty
  disclaimers / notices the license itself requires.

Arbitrary short names are allowed for licenses with no standard short name; such
names are only guaranteed unique **within that one copyright file**.

---

## 5. License short names

The spec defines standard short names so parsers can correlate licenses across
packages **without parsing license text**. These names have fixed meanings
across all uses of the format and **must not** be reused for other licenses.
The list can change between format versions, so parsers must not assume meanings
for unknown `Format` versions. Using a standard short name **does not** remove
the Policy obligation to include the full license text (in a stand-alone
`License` stanza or the relevant `Files` stanza).

### Versioning and the `+` suffix

- Multi-version families: `<family>-<version>`, e.g. `GPL-2`, `LGPL-2.1`.
- **Omitted version ⇒ lowest version implied.** `GPL` ≡ `GPL-1` (write `GPL-1`;
  it is clearer and preferred).
- **`+` ⇒ "or any later version"**: GPLv1-or-later is `GPL-1+`.
- **SPDX dot-zero equivalence**: trailing `.0`s are equal, so `2.0.0` = `2.0` =
  `2`.
- License names are **case-insensitive** and **may not contain spaces**.

### Standard short-name list (canonical, from the spec)

| Short name | License | Versions noted in spec |
|------------|---------|------------------------|
| `public-domain` | Not subject to copyright anywhere; no license needed | (see §5.2) |
| `Apache` | Apache License | 1.0, 2.0 |
| `Artistic` | Artistic License | 1.0, 2.0 |
| `BSD-2-clause` | BSD, 2-clause | |
| `BSD-3-clause` | BSD, 3-clause | |
| `BSD-4-clause` | BSD, 4-clause | |
| `ISC` | Internet Systems Consortium (a.k.a. OpenBSD License) | |
| `CC-BY` | Creative Commons Attribution | 1.0, 2.0, 2.5, 3.0 |
| `CC-BY-SA` | CC Attribution-ShareAlike | 1.0, 2.0, 2.5, 3.0 |
| `CC-BY-ND` | CC Attribution-NoDerivatives | 1.0, 2.0, 2.5, 3.0 |
| `CC-BY-NC` | CC Attribution-NonCommercial | 1.0, 2.0, 2.5, 3.0 |
| `CC-BY-NC-SA` | CC Attribution-NonCommercial-ShareAlike | 1.0, 2.0, 2.5, 3.0 |
| `CC-BY-NC-ND` | CC Attribution-NonCommercial-NoDerivatives | 1.0, 2.0, 2.5, 3.0 |
| `CC0` | Creative Commons Zero 1.0 Universal | Omit "Universal" from the version |
| `CDDL` | Common Development and Distribution License | 1.0 |
| `CPL` | Common Public License | |
| `EFL` | Eiffel Forum License | 1.0, 2.0 |
| `Expat` | The Expat license (use this for MIT-style; see below) | |
| `GPL` | GNU General Public License | 1.0, 2.0, 3.0 |
| `LGPL` | GNU Lesser GPL (2.1, 3.0) or GNU Library GPL (2.0) | 2.0, 2.1, 3.0 |
| `GFDL` | GNU Free Documentation License | 1.0, 1.1, 1.2, 1.3 |
| `GFDL-NIV` | GFDL with No Invariant sections / no Cover Texts | same versions as GFDL |
| `LPPL` | LaTeX Project Public License | 1.0, 1.1, 1.2, 1.3c |
| `MPL` | Mozilla Public License | 1.1 |
| `Perl` | Perl license — **use `GPL-1+ or Artistic-1` instead** | |
| `Python` | Python license | 2.0 |
| `QPL` | Q Public License | 1.0 |
| `W3C` | W3C Software License | |
| `Zlib` | zlib/libpng license | |
| `Zope` | Zope Public License | 1.0, 1.1, 2.0, 2.1 |

**MIT:** there are many MIT-style licenses — **use `Expat`** when it matches.
For `GFDL`, prefer `GFDL-NIV` when there are no Front-Cover/Back-Cover Texts or
Invariant Sections.

### 5.1 Exceptions (`with … exception`)

An exception/clarification that **adds permissions** to a common license is
written by appending `with <keyword> exception` to the short name, e.g.:
```
License: GPL-2+ with OpenSSL exception
```
Rules:

- The spec provides standard keywords for the most frequent exceptions; for
  other added-permission exceptions you **may invent an arbitrary keyword**.
- When the deviation **adds restrictions** rather than permissions, do **not**
  use `with … exception` — assign a **distinct short name** instead.
- **Only one exception per license** within a single license specification. If
  several exceptions apply to one license, use a single arbitrary short name for
  that combination.

Two canonical exception texts the spec spells out verbatim:

- **GPL Font exception** — the "if you create a document which uses this font …
  this font does not by itself cause the resulting document to be covered by
  the GPL …" grant (per the FSF "How does the GPL apply to fonts" text).
- **GPL OpenSSL exception** — "as a special exception, the copyright holders
  give permission to link the code … with the OpenSSL library … and distribute
  linked combinations …". A `GPL-2+ with OpenSSL exception` work is effectively
  dual: redistributable under plain `GPL-2+` **or** under `GPL-2+` plus the
  OpenSSL grant.

### 5.2 public-domain

`public-domain` is **not** a set of license terms; it asserts the files are not
subject to copyright in any jurisdiction. Because "public domain" is widely
misasserted, when a stanza's `License` synopsis is `public-domain` the
**remaining lines must explain exactly what exemption** the files have from
default copyright restrictions. (Do not invent a copyright holder for such
files; record the dedication in `Copyright`.)

---

## 6. Files field — glob pattern syntax

`Files` is a whitespace-separated list of **simplified shell-glob** patterns:

- Only **`*`** and **`?`** are wildcards: `*` matches any number of characters
  (including none), `?` matches exactly one. **Both match `/` and leading
  dots**, unlike normal shell globs. So `*.in` matches a `.in` file **anywhere**
  in the tree, not just at the top level.
- Patterns are **rooted at the source-tree root**: `Makefile.in` matches only
  the root file; `*/Makefile.in` matches at **any depth**.
- **Backslash** removes the magic from the next character:

  | Escape | Matches |
  |--------|---------|
  | `\*` | a literal `*` (asterisk) |
  | `\?` | a literal `?` (question mark) |
  | `\\` | a literal `\` (backslash) |

  Any **other** character after a backslash is an **error**.
- Equivalent to `fnmatch(3)` **without** `FNM_PATHNAME`, or GNU `find -path`,
  **except** that `[...]` bracket wildcards are **not** recognised.
- **Last match wins.** With multiple `Files` stanzas, the **last** stanza
  matching a file applies. Put **general patterns first, specific overrides
  after**. Exclusions are expressed only by adding a later overriding stanza.
- **No file-vs-directory distinction.** A **trailing slash never matches** any
  real path; select a whole subtree with `foo/*`.
- The separating **space cannot be backslash-escaped**. To match a path with a
  space (`foo bar`), use `?` as the separator stand-in: `foo?bar`.

---

## 7. License expression grammar (`or`, `and`, comma)

In a `License` **synopsis** (Files or header stanza), combine short names:

- **`or`** — the user may **choose** between the licenses (dual/multi-license).
- **`and`** — the work must **simultaneously** comply with all the licenses.
- **comma** — disambiguates precedence. **`and` binds tighter than `or`, unless
  preceded by a comma.** Formally:
  - `A or B and C` ≡ `A or (B and C)`
  - `A or B, and C` ≡ `(A or B) and C`

Examples straight from the spec:
```
License: GPL-2+                              # GPLv2 or later
License: GPL-1+ or Artistic                  # dual (Perl-style)
License: GPL-2+ and BSD-3-clause             # a file containing both GPL and BSD code
License: GPL-2+ or Artistic-2.0, and BSD-3-clause   # Perl code + BSD code
```
> NOTE: the grammar uses **commas, not parentheses**, to group. SKILL.md §1
> reinforces this (parsers such as `cme check dpkg-copyright` reject `(`/`)`).

---

## 8. SPDX relationship

SPDX and the machine-readable `debian/copyright` format both describe
components/licenses/copyrights and **aim to be somewhat compatible**, but they
have different goals and are **not identical**. Treat SPDX license identifiers
as a starting point that must be **translated** to DEP-5 short names (e.g. SPDX
`MIT` → `Expat`, SPDX `Apache-2.0 OR MIT` → `Apache-2 or Expat`). The DEP5 wiki
page tracks the differences. The full canonical license texts live in the SPDX
license registry.

---

## 9. Worked examples (from the spec)

### 9.1 Simple (`xsol`)

```
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Source: ftp://ftp.example.com/pub/games
Upstream-Name: X Solitaire
Files: *
Copyright: 1998 John Doe <jdoe@example.com>
   1998 Jane Smith <jsmith@example.net>
License: GPL-2+
 This program is free software; you can redistribute it and/or modify
 it under the terms of the GNU General Public License as published by
 the Free Software Foundation; either version 2 of the License, or
 (at your option) any later version.
 .
 [...]
Comment:
 On Debian systems, the full text of the GNU General Public License
 version 2 can be found in the file '/usr/share/common-licenses/GPL-2'.
```

### 9.2 Complex (`planet-venus`) — multiple Files + stand-alone License stanzas

Demonstrates: a `*` catch-all under `PSF-2`; a `debian/*` stanza under an
inline `permissive` license; per-patch and per-vendored-subtree overrides
(`planet/vendor/compat_logging/*` MIT, `planet/vendor/httplib2/*` MIT2, single
files `planet/vendor/feedparser.py` PSF-2, `planet/vendor/htmltmpl.py` GPL-2+);
and stand-alone `License: PSF-2` / `License: GPL-2+` stanzas carrying the full
texts that the Files stanzas reference by synopsis only. (Note the spec's
example pre-dates the "use `Expat` not `MIT`" convention — see SKILL.md §1.)

### 9.3 Tri-licensed file (choice) + stand-alone texts

```
Files: src/js/editline/*
Copyright: 1993, John Doe
           1993, Joe Average
License: MPL-1.1 or GPL-2 or LGPL-2.1
License: MPL-1.1
 [LICENSE TEXT]
License: GPL-2
 [LICENSE TEXT]
License: LGPL-2.1
 [LICENSE TEXT]
```

### 9.4 Recurrent license (text given once)

```
Files: src/js/editline/*
Copyright: 1993, John Doe
           1993, Joe Average
License: MPL-1.1
Files: src/js/fdlibm/*
Copyright: 1993, J-Random Corporation
License: MPL-1.1
License: MPL-1.1
 [LICENSE TEXT]
```

Two `Files` stanzas share one `MPL-1.1`; a single stand-alone `License: MPL-1.1`
stanza carries the text once.

---

## 10. Quick checklist for a from-scratch / general file

1. **Header**: `Format:` (the 1.0 https URI), plus `Upstream-Name`,
   `Upstream-Contact`, `Source` (Policy §12.5 — required unless native). Add
   `Disclaimer` for non-free/contrib.
2. **One `Files: *` stanza** with the package-wide `Copyright` + `License`, then
   **override stanzas** for any files with different terms — general globs
   first, specific paths after (**last match wins**).
3. **Every `Files` stanza** has all three of `Files`, `Copyright`, `License`.
4. **License bodies**: full text inline **or** a `/usr/share/common-licenses`
   pointer; or synopsis-only **iff** a **stand-alone License stanza** supplies
   the text. Run `ls /usr/share/common-licenses/` to see what may be pointed at.
5. **Short names** from §5; `+` for "or later"; `with … exception` for added
   permissions; **commas not parens** to group `and`/`or`.
6. **Validate**: `cme check dpkg-copyright -file debian/copyright` (exit 0).
   Install if missing: `sudo apt-get install -y cme libconfig-model-dpkg-perl`.
