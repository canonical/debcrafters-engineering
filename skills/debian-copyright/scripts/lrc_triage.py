#!/usr/bin/env python3
"""Triage licenserecon output for a monolithic debian/copyright.

Usage:
    python3 lrc_triage.py <lrc-output> [PATH_PREFIX]

With no PATH_PREFIX, all parseable difference rows are examined. A prefix such
as vendor/, extra/, or deps/ limits the report to that source subtree.

Rows are divided into compound `and/or` results, likely generated scaffolding,
and SUSPECT clean single-license disagreements. The buckets prioritize source
inspection; they do not decide which license is correct.

Only GENERATED files should be dismissed as scaffolding. Hand-written build
scripts, BUILD.bazel, fuzzing harnesses, CMake modules, and code generators can
carry their own licenses and must be inspected like other source files.
"""

from collections import Counter
import sys


# Heuristic path markers for generated build/specification scaffolding. Do not
# add generic names such as "build" or "cmake": those hide authored source.
SCAFFOLD = (
    "aclocal",
    "configure",
    "install-sh",
    "ltmain",
    "/m4/",
    "libtool",
    "/LICENSES/",
    ".reuse",
    "dep5",
    "config.guess",
    "config.sub",
    "missing",
    "compile",
    "depcomp",
)

# Status and structural lines that cannot be parsed as license difference rows.
SKIP_PREFIX = (
    "C.:",
    "Parsing",
    "Reading",
    "Running",
    "d/copyright",
    "[d/copyright]",
    "Globing",
    "Superfluous",
    "**",
    "lrc ",
)


def parse(filename, prefix=None):
    """Return (copyright license, scanner license, path) tuples.

    Split on the first `|` and take the last token on the right as the path.
    Composite `and/or` scanner results make whitespace-alignment regexes unsafe.
    """
    rows = []
    with open(filename, encoding="utf-8", errors="replace") as stream:
        for line in stream:
            stripped = line.rstrip()
            if not stripped or "|" not in stripped:
                continue
            if stripped.startswith(SKIP_PREFIX):
                continue
            left, right = stripped.split("|", 1)
            parts = right.split()
            if not parts:
                continue
            path = parts[-1]
            scanner_license = " ".join(parts[:-1])
            if prefix is None or path.startswith(prefix):
                rows.append((left.strip(), scanner_license.strip(), path))
    return rows


def main():
    if len(sys.argv) not in (2, 3):
        print(__doc__)
        sys.exit(2)

    filename = sys.argv[1]
    prefix = sys.argv[2] if len(sys.argv) == 3 else None
    rows = parse(filename, prefix)

    compound = [row for row in rows if "and/or" in row[1]]
    clean = [row for row in rows if "and/or" not in row[1]]
    scaffold = [
        row for row in clean if any(marker in row[2] for marker in SCAFFOLD)
    ]
    suspect = [
        row for row in clean if not any(marker in row[2] for marker in SCAFFOLD)
    ]

    scope = prefix if prefix is not None else "<all paths>"
    print(
        "%s rows: %d  | compound(and/or): %d  | clean: %d  | "
        "scaffolding: %d  | SUSPECT: %d\n"
        % (scope, len(rows), len(compound), len(clean), len(scaffold), len(suspect))
    )

    print("=== SUSPECT clean disagreements (header-check each) ===")
    for copyright_license, scanner_license, path in sorted(
        suspect, key=lambda row: row[2]
    ):
        print("  [%s | %s]  %s" % (copyright_license, scanner_license, path))
    if not suspect:
        print("  (none)")

    # A path heuristic can incorrectly sweep genuine findings into scaffolding.
    # Surface every scaffolded license pair with an example for a sanity check.
    scaffold_pairs = Counter((d, scanner) for d, scanner, _ in scaffold)
    examples = {}
    for copyright_license, scanner_license, path in scaffold:
        examples.setdefault((copyright_license, scanner_license), path)

    print(
        "\n=== clean rows filtered as SCAFFOLDING "
        "(sanity-check each pair is really generated) ==="
    )
    for (copyright_license, scanner_license), count in sorted(
        scaffold_pairs.items(), key=lambda item: -item[1]
    ):
        print(
            "  %3d  [%s | %s]  e.g. %s"
            % (
                count,
                copyright_license,
                scanner_license,
                examples[(copyright_license, scanner_license)],
            )
        )
    if not scaffold:
        print("  (none)")


if __name__ == "__main__":
    main()
