"""Tests for the triage scripts. Stdlib only:

    python3 scripts/tests/test_proposed_migration.py      (from the skill dir)
    # or, from any venv with pytest: pytest scripts/tests

Fixtures are real data recorded from tenacious on 2026-12-10.
"""

from __future__ import annotations

import gzip
import json
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
sys.path.insert(0, str(SCRIPTS))

import proposed_migration as M  # noqa: E402
from proposed_migration import (
    adt_facts,
    assess,
    dedup,
    finalize,
    judge_adt,
    version_in_text,
)  # noqa: E402
from proposed_migration import classify  # noqa: E402
from proposed_migration import (
    log_to_read,
    parse_adt_history,
    parse_adt_log,
    parse_build_log,
)  # noqa: E402
from proposed_migration import render  # noqa: E402

FX = HERE / "fixtures"
CFG = M.Config(series="tenacious", bot="the-bot")
ENTRIES = {
    k: M.from_dict(M.ExcuseEntry, v)
    for k, v in json.loads((FX / "entries.json").read_text()).items()
}


def text(name: str) -> str:
    raw = (FX / name).read_bytes()
    return (gzip.decompress(raw) if name.endswith(".gz") else raw).decode(
        "utf-8", "replace"
    )


def adt(pkg: str, arch: str, page: str, log: str | None = None) -> M.AdtHistory:
    h = parse_adt_history(text(page), pkg, "tenacious", arch)
    if log:
        h.failure = parse_adt_log(text(log))
    return h


def builds(src: str, version: str, logs: dict[str, str] | None = None) -> M.Builds:
    b = M.Builds(src, version)
    for e in json.loads(text(f"{src}_builds.json"))["entries"]:
        if (
            e["source_package_version"] != version
            or "/tenacious" not in e["distro_series_link"]
        ):
            continue
        info = M.BuildInfo(
            state=e["buildstate"],
            date=e["datecreated"],
            web_link=e["web_link"],
            log_url=e["build_log_url"] or "",
        )
        if logs and e["arch_tag"] in logs:
            parsed = parse_build_log(text(logs[e["arch_tag"]]))
            info.reason, info.snippet, info.reason_kind = (
                parsed["reason"],
                parsed["snippet"],
                parsed["reason_kind"],
            )
        b.arches[e["arch_tag"]] = info
    return b


C2ESP_BUG = M.LpBug(
    id="2175474",
    title="c2esp 27-12 FTBFS",
    owner="dcrtester",
    description="c2esp 27-12 fails to build from source in tenacious-proposed.",
    tags=["update-excuse", "ftbfs"],
    statuses=["Confirmed"],
)


class Parsers(unittest.TestCase):
    def test_history_and_log(self) -> None:
        h = adt("lz4", "armhf", "lz4_armhf.html", "lz4_armhf_log.gz")
        self.assertEqual(
            (h.runs[0].version, h.runs[0].result, h.runs[0].triggers),
            ("1.11.1-2", "fail", "lz4/1.11.1-2"),
        )
        self.assertTrue(h.log_to_fetch.endswith("20261203_042406_dc087@/log.gz"))
        self.assertEqual(h.failure.failing, ["abiTests"])
        self.assertIn("Error 1", h.failure.reason)
        self.assertTrue(any("GnuTLS, handshake failed" in s for s in h.failure.snippet))

    def test_epoch_versions_in_history(self) -> None:
        h = adt("ffmpeg", "i386", "ffmpeg_i386.html")
        self.assertEqual(h.runs[0].version, "7:9.0.2-6ubuntu1")
        self.assertEqual(h.runs[0].result, "pass")
        self.assertIn("unknown", {r.version for r in h.runs})

    def test_build_log(self) -> None:
        b = parse_build_log(text("c2esp_amd64_build.txt.gz"))
        self.assertIn("unknown type name", b["reason"])
        self.assertEqual(
            b["reason_line"], 1625
        )  # not the earlier "configure: ***" banner
        g = parse_build_log(text("lgw_amd64_build.txt.gz"))
        self.assertEqual(
            g["binaries"],
            [
                "gir1.2-gweather-4.0",
                "libgweather-4-0t64",
                "libgweather-4-common",
                "libgweather-4-dev",
            ],
        )


class Classify(unittest.TestCase):
    def test_statuses(self) -> None:
        got = {k: classify(e, CFG).status for k, e in ENTRIES.items()}
        self.assertEqual(got["brltty"], "candidate")
        self.assertEqual(got["harfbuzz"], "blocked-by-others")
        self.assertEqual(got["c2esp"], "needs-action")
        self.assertEqual(got["libre-engine-re2-perl"], "waiting")

    def test_findings_keep_tested_version(self) -> None:
        c = classify(ENTRIES["harfbuzz"], CFG)
        (f,) = c.findings
        self.assertEqual(
            (f.id, f.package, f.version, f.arches),
            ("rdep:ffmpeg/unknown", "ffmpeg", "", ["i386"]),
        )
        self.assertEqual(
            [r.id for r in c.requests],
            ["adt:ffmpeg/i386", "debian:ffmpeg", "lp:ffmpeg", "proposed:ffmpeg"],
        )

    def test_evidence_budget(self) -> None:
        c = classify(
            ENTRIES["sphinx-rtd-theme"], M.Config(series="tenacious", max_rdep_probed=1)
        )
        probed = {
            r.params["package"] for r in c.requests if r.kind == "adt_history"
        } - {"sphinx-rtd-theme"}
        self.assertEqual(len(probed), 1)

    def test_rules(self) -> None:
        (f,) = classify(
            ENTRIES["advancecomp"], CFG
        ).findings  # mismatch + impossible depends: one cause
        self.assertEqual(f.kind, "component")
        self.assertTrue(
            f.lines[0].startswith("advancecomp/amd64 in main cannot depend")
        )
        self.assertTrue(any(ln.startswith("Impossible Depends") for ln in f.lines))


class Assess(unittest.TestCase):
    def _assess(self, name: str, ev: dict) -> M.Assessment:
        e = ENTRIES[name]
        return assess(e, classify(e, CFG), ev, CFG)

    def test_settled_rdep(self) -> None:
        a = self._assess(
            "harfbuzz", {"adt:ffmpeg/i386": adt("ffmpeg", "i386", "ffmpeg_i386.html")}
        )
        (v,) = a.verdicts
        self.assertEqual(v.action, "no_action")
        self.assertIn("now passes", v.reason)
        self.assertIsNone(v.draft)

    def test_ftbfs_existing_bug(self) -> None:
        ev = {
            "builds:c2esp/27-12": builds(
                "c2esp", "27-12", {"amd64": "c2esp_amd64_build.txt.gz"}
            ),
            "lp:c2esp": M.LpBugs("c2esp", [C2ESP_BUG]),
            "debian:c2esp": M.DebianBugs(["c2esp"]),
        }
        (v,) = self._assess("c2esp", ev).verdicts
        self.assertEqual(v.action, "file_bug")
        self.assertEqual(
            v.draft.title,
            "c2esp: 27-12 FTBFS on amd64, amd64v3, ppc64el (+1): unknown type name 'cups_lut_t'",
        )
        self.assertIn("ftbfs", v.draft.tags)
        self.assertEqual(v.dedup.action, "skip-existing")

    def test_rename_no_binaries(self) -> None:
        b = builds("libgweather4", "4.6.0-2")
        b.binaries = ["libgweather-4-0t64"]
        b.superseded_by = [M.OtherSource("libgweather", "4.6.0-5", "Proposed")]
        ev = {
            "builds:libgweather4/4.6.0-2": b,
            "lp:libgweather4": M.LpBugs("libgweather4"),
        }
        (v,) = self._assess("libgweather4", ev).verdicts
        self.assertEqual(v.action, "file_bug")
        self.assertIn("superseded by libgweather 4.6.0-5", v.draft.title)
        self.assertNotIn("ftbfs", v.draft.tags)
        self.assertEqual(v.dedup.action, "create")

    def test_missing_evidence_waits_and_never_files_blind(self) -> None:
        a = self._assess(
            "c2esp",
            {"builds:c2esp/27-12": M.Builds("c2esp", "27-12", error="HTTP 503")},
        )
        self.assertEqual(a.verdicts[0].action, "wait")
        a = self._assess("advancecomp", {})
        self.assertTrue(all(v.dedup.action == "defer" for v in a.verdicts))
        self.assertEqual(a.recheck_hours, 12.0)

    def test_blocker_draft_held_up_and_finalize(self) -> None:
        f = M.Finding(
            "rdep:foo/1.0-1", "rdep_test", 2, "foo", "1.0-1", ["amd64", "s390x"]
        )
        runs = [
            M.AdtRun("1.0-1", "bar/2.0-1", "2026-12-01", "fail", "L1"),
            M.AdtRun("1.0-1", "bar/2.0-1", "2026-11-30", "fail", "L0"),
        ]
        h = M.AdtHistory(
            "foo",
            "tenacious",
            "amd64",
            runs,
            "L1",
            M.AdtFailure("summary FAIL: t1", ["t1"], ["x"]),
        )
        facts = [adt_facts(h, "amd64", "1.0-1"), adt_facts(None, "s390x", "1.0-1")]
        action, _, _ = judge_adt(f, facts, CFG)
        self.assertEqual(action, "file_bug")
        from proposed_migration import draft_test

        d = draft_test(f, facts, own=False, blocked={"bar": "2.0-1"})
        self.assertEqual(d.title, "foo: 1.0-1 autopkgtest t1 fails on amd64, s390x")
        d.blocked["baz"] = "3-1"
        final = finalize(d)
        self.assertIn(
            "Held up in -proposed by this failure: bar 2.0-1, baz 3-1.",
            final.description,
        )
        self.assertNotIn("@@", final.description)
        self.assertNotIn("migration-reference", final.description)


class Judge(unittest.TestCase):
    F = M.Finding("own_test", "own_test", 1, "pkg", "2:1.0-1", ["amd64"])

    def judge(
        self,
        runs: list[M.AdtRun],
        failure: M.AdtFailure | None = None,
        arches: list[str] | None = None,
    ) -> str:
        h = M.AdtHistory(
            "pkg",
            "tenacious",
            "amd64",
            runs,
            log_to_read(runs),
            failure or M.AdtFailure(),
        )
        f = M.Finding(**{**self.F.__dict__, "arches": arches or ["amd64"]})
        return judge_adt(f, [adt_facts(h, a, f.version) for a in f.arches], CFG)[0]

    def run_(
        self, result: str, triggers: str = "pkg/2:1.0-1", version: str = "2:1.0-1"
    ) -> M.AdtRun:
        return M.AdtRun(version, triggers, "d", result, f"L-{result}-{triggers}")

    def test_single_run_waits(self) -> None:
        self.assertEqual(self.judge([self.run_("fail")]), "wait")

    def test_reproduced_files(self) -> None:
        self.assertEqual(self.judge([self.run_("fail"), self.run_("fail")]), "file_bug")

    def test_flaky(self) -> None:
        self.assertEqual(
            self.judge(
                [self.run_("fail"), self.run_("pass", "x/1"), self.run_("pass")]
            ),
            "no_action",
        )

    def test_settled(self) -> None:
        self.assertEqual(
            self.judge(
                [self.run_("pass", "x/1"), self.run_("fail"), self.run_("fail")]
            ),
            "no_action",
        )

    def test_infra(self) -> None:
        self.assertEqual(
            self.judge(
                [self.run_("fail"), self.run_("fail")],
                M.AdtFailure(infra="testbed failure"),
            ),
            "wait",
        )
        # autopkgtest "error" runs are not test results either
        self.assertEqual(self.judge([self.run_("error"), self.run_("error")]), "wait")

    def test_reference_red_files(self) -> None:
        self.assertEqual(
            self.judge([self.run_("fail"), self.run_("fail", "migration-reference/0")]),
            "file_bug",
        )

    def test_tmpfail_only_waits(self) -> None:
        self.assertEqual(self.judge([self.run_("tmpfail")]), "wait")

    def test_version_mismatch(self) -> None:
        # The excuse tests 2:1.0-1 but the newest failing run is another version.
        self.assertEqual(
            self.judge(
                [self.run_("fail", version="3.0-1"), self.run_("fail", version="3.0-1")]
            ),
            "no_action",
        )


class UploadTrigger(unittest.TestCase):
    """Only runs triggered by the upload in -proposed settle (or prove) anything about its migration.
    Shapes recorded from tenacious, 2026-12-14."""

    F = M.Finding("rdep:blk/1.0-1", "rdep_test", 2, "blk", "1.0-1", ["ppc64el"])

    def judge(self, runs: list[M.AdtRun], trigger: str) -> str:
        h = M.AdtHistory(
            "blk",
            "tenacious",
            "ppc64el",
            runs,
            "",
            M.AdtFailure("summary FAIL: t", ["t"], ["x"]),
        )
        return judge_adt(self.F, [adt_facts(h, "ppc64el", "1.0-1", trigger)], CFG)[0]

    def test_others_passing_does_not_settle_ours(self) -> None:
        # brotli blocked by mupdf: every recent pass came from other triggers
        runs = [
            M.AdtRun("1.0-1", "migration-reference/0", "d5", "pass"),
            M.AdtRun("1.0-1", "zlib/2-1", "d4", "pass"),
            M.AdtRun("1.0-1", "brotli/1.2.1-1", "d3", "fail", "L3"),
            M.AdtRun("1.0-1", "brotli/1.2.1-1", "d2", "fail", "L2"),
        ]
        self.assertEqual(
            self.judge(runs, "brotli/1.2.1-1"), "file_bug"
        )  # not "settled"

    def test_our_newest_run_passing_settles(self) -> None:
        # cmake blocked by scikit-build: the newest run WITH cmake passes
        runs = [
            M.AdtRun("1.0-1", "wheel/1 pip/2 cmake/4.4.5-1ubuntu1", "d3", "pass"),
            M.AdtRun("1.0-1", "cmake/4.4.5-1ubuntu1", "d2", "pass"),
            M.AdtRun("1.0-1", "wheel/1 pip/2 cmake/4.4.5-1ubuntu1", "d1", "fail"),
        ]
        self.assertEqual(self.judge(runs, "cmake/4.4.5-1ubuntu1"), "no_action")

    def test_one_arch_passing_does_not_settle_another(self) -> None:
        # groff blocked by man-db: amd64 still fails with groff, ppc64el now passes
        f = M.Finding(
            "rdep:man-db/2.13-1",
            "rdep_test",
            2,
            "man-db",
            "2.13-1",
            ["amd64", "ppc64el"],
        )
        t = "groff/1.24-1"
        amd = M.AdtHistory(
            "man-db",
            "tenacious",
            "amd64",
            [
                M.AdtRun("2.13-1", t, "d2", "fail", "L"),
                M.AdtRun("2.13-1", t, "d1", "fail", "L"),
            ],
            "L",
            M.AdtFailure("summary FAIL: x", ["x"], ["y"]),
        )
        ppc = M.AdtHistory(
            "man-db", "tenacious", "ppc64el", [M.AdtRun("2.13-1", t, "d2", "pass")]
        )
        facts = [
            adt_facts(amd, "amd64", "2.13-1", t),
            adt_facts(ppc, "ppc64el", "2.13-1", t),
        ]
        self.assertEqual(judge_adt(f, facts, CFG)[0], "file_bug")
        facts[0] = adt_facts(
            M.AdtHistory(
                "man-db", "tenacious", "amd64", [M.AdtRun("2.13-1", t, "d3", "pass")]
            ),
            "amd64",
            "2.13-1",
            t,
        )
        self.assertEqual(judge_adt(f, facts, CFG)[0], "no_action")

    def test_no_run_with_our_trigger_waits(self) -> None:
        runs = [
            M.AdtRun("1.0-1", "zlib/2-1", "d2", "fail"),
            M.AdtRun("1.0-1", "zlib/2-1", "d1", "fail"),
        ]
        self.assertEqual(self.judge(runs, "brotli/1.2.1-1"), "wait")

    def test_trigger_matches_whole_tokens(self) -> None:
        runs = [
            M.AdtRun("1.0-1", "brotli/1.2.1-10", "d1", "pass")
        ]  # not brotli/1.2.1-1
        self.assertEqual(self.judge(runs, "brotli/1.2.1-1"), "wait")


class LiveRunCalibration(unittest.TestCase):
    """Wrong calls found reviewing the tenacious dry-run of 2026-12-14, each
    pinned with the evidence that exposed it."""

    def adt_for(
        self, pkg: str, arch: str, page: str, trigger: str, log: str | None = None
    ) -> M.AdtHistory:
        h = parse_adt_history(text(page), pkg, "tenacious", arch, trigger)
        if log:
            h.failure = parse_adt_log(text(log))
        return h

    def judge(self, f: M.Finding, h: M.AdtHistory, trigger: str) -> tuple[str, str]:
        action, reason, _ = judge_adt(
            f, [adt_facts(h, f.arches[0], f.version, trigger)], CFG
        )
        return action, reason

    def test_log_is_the_run_with_our_trigger(self) -> None:
        # bzip2 held up by dracut on s390x: the newest dracut failure is 113-5/libzstd;
        # the log to read is bzip2's own run of 112-7.
        h = self.adt_for("dracut", "s390x", "dracut_s390x.html", "bzip2/1.0.8-7")
        self.assertIn("20261202_063142", h.log_to_fetch)
        self.assertIn(
            "20261213_145205",
            parse_adt_history(
                text("dracut_s390x.html"), "dracut", "tenacious", "s390x"
            ).log_to_fetch,
        )  # without trigger: any run
        f = adt_facts(h, "s390x", "112-7", "bzip2/1.0.8-7")
        self.assertEqual((f.failure_version, f.failure_log), ("112-7", h.log_to_fetch))
        h.failure = M.AdtFailure("summary FAIL: other", ["other"], ["x"])
        h.log_to_fetch = (
            "https://elsewhere/log.gz"  # a log of another run: never quoted
        )
        self.assertEqual(
            adt_facts(h, "s390x", "112-7", "bzip2/1.0.8-7").failing_tests, []
        )

    def test_reference_of_another_version_does_not_count(self) -> None:
        h = self.adt_for("dracut", "s390x", "dracut_s390x.html", "bzip2/1.0.8-7")
        self.assertEqual(
            adt_facts(h, "s390x", "112-7", "bzip2/1.0.8-7").reference, ""
        )  # only 113-5 on file

    def test_intermittent_single_failure_waits(self) -> None:
        f = M.Finding("rdep:dracut/112-7", "rdep_test", 2, "dracut", "112-7", ["s390x"])
        action, reason = self.judge(
            f,
            self.adt_for("dracut", "s390x", "dracut_s390x.html", "bzip2/1.0.8-7"),
            "bzip2/1.0.8-7",
        )
        self.assertEqual(action, "wait")
        self.assertIn("intermittently", reason)

    def test_testbed_error_is_infra_and_never_drafted(self) -> None:
        # brotli held up by mupdf: the upload's only run is an `error`, version unknown, apt dist-upgrade failed
        h = self.adt_for(
            "mupdf",
            "ppc64el",
            "mupdf_ppc64el.html",
            "brotli/1.2.1-1",
            "mupdf_ppc64el_log.gz",
        )
        self.assertEqual(h.failure.infra, "failed testbed apt dist-upgrade")
        f = M.Finding("rdep:mupdf/unknown", "rdep_test", 2, "mupdf", "", ["ppc64el"])
        action, reason = self.judge(f, h, "brotli/1.2.1-1")
        self.assertEqual(action, "wait")
        self.assertIn("apt dist-upgrade", reason)
        from proposed_migration import adt_fact_line

        line = adt_fact_line("mupdf", adt_facts(h, "ppc64el", "", "brotli/1.2.1-1"))
        self.assertIn("ended in an autopkgtest error", line)
        self.assertNotIn("failed at", line)

    def test_reference_error_is_not_a_red_baseline(self) -> None:
        # taurus: the newest reference run is `error` with version unknown
        h = self.adt_for("taurus", "amd64", "taurus_amd64.html", "setuptools/84.2.0-1")
        f = M.Finding(
            "rdep:taurus/5.2.3-3", "rdep_test", 2, "taurus", "5.2.3-3", ["amd64"]
        )
        facts = adt_facts(h, "amd64", "5.2.3-3", "setuptools/84.2.0-1")
        self.assertEqual(
            facts.reference, "pass"
        )  # the 5.2.3-3 reference, not the error
        action, reason = self.judge(f, h, "setuptools/84.2.0-1")
        self.assertNotIn("fails too", reason)

    def test_summary_with_leading_spaces_and_stderr_only(self) -> None:
        a = parse_adt_log(text("libimobiledevice-glue_s390x_log.gz"))
        self.assertEqual(
            (a.failing, a.stderr_only),
            (["compile-and-execute"], ["compile-and-execute"]),
        )
        self.assertIn("only because of output on stderr", a.reason)
        from proposed_migration import draft_test

        f = M.Finding(
            "own_test", "own_test", 1, "libimobiledevice-glue", "1.3.3-2", ["s390x"]
        )
        runs = [
            M.AdtRun("1.3.3-2", "libimobiledevice-glue/1.3.3-2", "d2", "fail", "L"),
            M.AdtRun("1.3.3-2", "libimobiledevice-glue/1.3.3-2", "d1", "fail", "L0"),
        ]
        facts = [
            adt_facts(
                M.AdtHistory(
                    "libimobiledevice-glue", "tenacious", "s390x", runs, "L", a
                ),
                "s390x",
                "1.3.3-2",
                "libimobiledevice-glue/1.3.3-2",
            )
        ]
        self.assertEqual(
            draft_test(f, facts, own=True, blocked={}).title,
            "libimobiledevice-glue: 1.3.3-2 autopkgtest compile-and-execute fails on s390x (output on stderr)",
        )

    def test_titles_take_compiler_errors_only(self) -> None:
        from proposed_migration import _title_err

        self.assertEqual(
            _title_err("109s error: test failed, to rerun pass `--test cli`"), ""
        )
        self.assertEqual(_title_err("make[2]: *** [Makefile:49: test] Error 2"), "")
        self.assertTrue(
            _title_err("c2esp.c:520:18: error: unknown type name 'cups_lut_t'")
        )

    def test_build_reasons(self) -> None:
        r = parse_build_log(text("rsyslog_armhf_build.txt.gz"))
        self.assertEqual(r["reason_kind"], "test-suite")
        self.assertTrue(r["reason"].startswith("test suite: 5 failed (imrelp-manyconn"))
        s = parse_build_log(text("libselinux_amd64_build.txt.gz"))
        self.assertEqual(s["reason_kind"], "test-suite")
        self.assertIn("Assertion `allocations >= first' failed", s["reason"])
        d = parse_build_log(text("libsemanage_i386_build.txt.gz"))
        self.assertEqual(
            (d["reason_kind"], d["reason"]),
            ("build-deps", "build dependencies cannot be installed"),
        )

    def test_dependency_blocked_builds_wait(self) -> None:
        # libsemanage: 6 arches in Dependency wait, i386 failed installing build-deps; migrates after libselinux
        from proposed_migration import judge_build

        b = M.Builds(
            "libsemanage",
            "3.12-1",
            {
                a: M.BuildInfo(state="Dependency wait")
                for a in ("amd64", "amd64v3", "arm64", "armhf", "ppc64el", "s390x")
            },
        )
        b.arches["i386"] = M.BuildInfo(
            state="Failed to build",
            reason="build dependencies cannot be installed",
            reason_kind="build-deps",
        )
        b.arches["riscv64"] = M.BuildInfo(state="Successfully built")
        f = M.Finding("build", "build", 1, "libsemanage", "3.12-1", ["amd64"])
        action, reason, _ = judge_build(f, b, CFG, ["libselinux"])
        self.assertEqual(action, "wait")
        self.assertIn("must migrate after libselinux", reason)

    def test_identical_build_failures_quoted_once(self) -> None:
        from proposed_migration import draft_build

        logs = {
            a: "libselinux_amd64_build.txt.gz"
            for a in ("amd64", "amd64v3", "arm64", "armhf", "ppc64el", "s390x")
        }
        b = builds("libselinux", "3.12-1", logs)
        f = M.Finding("build", "build", 1, "libselinux", "3.12-1", [])
        d = draft_build(f, b, "tenacious")
        self.assertEqual(
            d.description.count("Assertion `allocations >= first' failed"), 1
        )
        self.assertIn(
            "Failure on amd64, amd64v3, arm64, armhf, ppc64el, s390x (the same error; amd64 shown):",
            d.description,
        )
        self.assertEqual(
            d.title,
            "libselinux: 3.12-1 FTBFS on amd64, amd64v3, arm64 (+3): test suite fails",
        )


class Attribution(unittest.TestCase):
    """pillow 13.0.0-1 held up by fpdf2 2.8.8-1 on i386 (tenacious, 2026-12-14): every
    run with pillow fails (also with pillow alone); 2.8.8-1 passes without it."""

    TRIG = "pillow/13.0.0-1"
    F = M.Finding("rdep:fpdf2/2.8.8-1", "rdep_test", 2, "fpdf2", "2.8.8-1", ["i386"])

    def facts(self):
        h = parse_adt_history(
            text("fpdf2_i386.html"), "fpdf2", "tenacious", "i386", self.TRIG
        )
        return adt_facts(h, "i386", "2.8.8-1", self.TRIG)

    def test_caused_by_upload(self) -> None:
        f = self.facts()
        self.assertEqual(f.attribution, "caused-by-upload")
        self.assertEqual(f.n_pass, 0)
        self.assertGreaterEqual(f.upload_alone_fail, 1)
        self.assertGreaterEqual(f.without_pass, 1)
        self.assertTrue(
            any(t.startswith("fonttools/") for t in f.other_breakers)
        )  # also broken by fonttools

    def test_assessment_moves_to_needs_action_and_bug_states_the_facts(self) -> None:
        e = M.ExcuseEntry(
            "pillow",
            "13.0.0-1",
            verdict="REJECTED_PERMANENTLY",
            autopkgtest=[M.AdtResult("fpdf2", "2.8.8-1", "i386", "REGRESSION")],
        )
        h = parse_adt_history(
            text("fpdf2_i386.html"), "fpdf2", "tenacious", "i386", self.TRIG
        )
        a = assess(
            e,
            classify(e, CFG),
            {"adt:fpdf2/i386": h, "lp:fpdf2": M.LpBugs("fpdf2")},
            CFG,
        )
        (v,) = a.verdicts
        self.assertEqual(
            (a.status, v.action, v.attribution),
            ("needs-action", "file_bug", "caused-by-upload"),
        )
        self.assertEqual(
            v.heading, "The upload in -proposed breaks `fpdf2` 2.8.8-1's test on i386:"
        )
        # bug assignment unchanged: against the failing test's package, the blocked upload as a task
        self.assertEqual(
            (v.draft.target, v.draft.blocked), ("fpdf2", {"pillow": "13.0.0-1"})
        )
        body = finalize(v.draft).description
        self.assertIn("Held up in -proposed by this failure: pillow 13.0.0-1.", body)
        self.assertIn("It fails in every run triggered by pillow/13.0.0-1 since", body)
        self.assertIn("as the only trigger", body)
        self.assertIn(
            "It has also failed in runs triggered by: pikepdf/10.18.4-1, fonttools/",
            body,
        )
        self.assertNotIn("….", body)
        self.assertIn("including a baseline run with nothing from -proposed", body)
        self.assertNotIn("migration-reference", body)

    def test_not_caused_when_ours_sometimes_passes_or_never_alone(self) -> None:
        t = "up/1-1"

        def facts(runs):
            return adt_facts(
                M.AdtHistory("blk", "tenacious", "amd64", runs, "L"), "amd64", "2-1", t
            )

        base = [M.AdtRun("2-1", "migration-reference/0", "d0", "pass")]
        never_alone = [
            M.AdtRun("2-1", f"x/1 {t}", "d2", "fail", "L"),
            M.AdtRun("2-1", f"y/1 {t}", "d1", "fail"),
        ]
        self.assertEqual(facts(never_alone + base).attribution, "unclear")
        mixed = [
            M.AdtRun("2-1", t, "d2", "fail", "L"),
            M.AdtRun("2-1", t, "d1", "pass"),
        ]
        self.assertEqual(facts(mixed + base).attribution, "unclear")
        no_pass_without = [
            M.AdtRun("2-1", t, "d2", "fail", "L"),
            M.AdtRun("2-1", t, "d1", "fail"),
        ]
        self.assertEqual(facts(no_pass_without).attribution, "unclear")
        self.assertEqual(facts(no_pass_without + base).attribution, "caused-by-upload")

    def test_blocker_bug_always_names_the_blocked_upload(self) -> None:
        from proposed_migration import draft_test

        with self.assertRaises(ValueError):
            draft_test(self.F, [self.facts()], own=False, blocked={})


class Investigations(unittest.TestCase):
    """What only an agent can work out: a log with no recognisable failure line,
    and a blocker the scripts do not recognise."""

    E = M.ExcuseEntry(
        "foo",
        "1.0-1",
        verdict="REJECTED_PERMANENTLY",
        autopkgtest=[M.AdtResult("foo", "1.0-1", "amd64", "REGRESSION")],
    )
    LOG = "https://autopkgtest.example/foo/log.gz"
    TAIL = "autopkgtest [12:00:00]: @@@@@@@@@@@@@@@@@@@@ summary"

    def _assess(self, inv: dict | None = None, log_reason: str = M.NO_FAILURE_LINE):
        runs = [
            M.AdtRun("1.0-1", "foo/1.0-1", "d2", "fail", self.LOG),
            M.AdtRun("1.0-1", "foo/1.0-1", "d1", "fail", "L0"),
        ]
        failure = M.AdtFailure(log_reason, [], [self.TAIL])
        h = M.AdtHistory("foo", "tenacious", "amd64", runs, self.LOG, failure)
        ev = {"adt:foo/amd64": h, "lp:foo": M.LpBugs("foo")}
        a0 = assess(self.E, classify(self.E, CFG), dict(ev), CFG)
        if inv is not None:
            ev[a0.investigations[0].id] = M.from_dict(M.Investigation, inv)
        return assess(self.E, classify(self.E, CFG), ev, CFG)

    def test_no_failure_line_asks_and_never_files_meanwhile(self) -> None:
        a = self._assess()
        (v,), (req,) = a.verdicts, a.investigations
        self.assertEqual((v.action, v.dedup.action), ("file_bug", "defer"))
        self.assertEqual(
            (req.kind, req.log_url, req.package), ("failure-line", self.LOG, "foo")
        )
        self.assertEqual(
            req.id, self._assess().investigations[0].id
        )  # stable: run once
        # a recognised failure line needs no agent
        self.assertEqual(self._assess(log_reason="summary FAIL: t1").investigations, [])

    def test_verified_excerpt_is_quoted(self) -> None:
        a = self._assess(
            {
                "found": True,
                "summary": "the smoke test segfaults",
                "failing": ["smoke"],
                "excerpt": ["Segmentation fault (core dumped)"],
                "verified": True,
                "run": "agent/1",
            }
        )
        (v,) = a.verdicts
        self.assertEqual(
            (v.action, v.dedup.action, a.investigations), ("file_bug", "create", [])
        )
        self.assertEqual(v.draft.title, "foo: 1.0-1 autopkgtest smoke fails on amd64")
        self.assertIn("  Segmentation fault (core dumped)", v.draft.description)
        self.assertNotIn("segfaults", v.draft.description)  # the agent's words stay out
        self.assertTrue(any("agent run agent/1" in ln for ln in v.facts))

    def test_unverified_or_failed_answers_change_nothing(self) -> None:
        for inv in (
            {
                "found": True,
                "excerpt": ["made up"],
                "failing": ["x"],
                "verified": False,
            },
            {"error": "AgentTimeout: 900s"},
            {"found": False},
        ):
            (v,) = self._assess(inv).verdicts
            self.assertEqual((v.action, v.dedup.action), ("file_bug", "create"), inv)
            self.assertIn(self.TAIL, v.draft.description)
            self.assertNotIn("made up", v.draft.description)

    def test_verified_testbed_problem_stops_the_draft(self) -> None:
        (v,) = self._assess(
            {
                "found": True,
                "infra": True,
                "summary": "the testbed ran out of disk",
                "excerpt": ["No space left on device"],
                "verified": True,
            }
        ).verdicts
        # no draft; the run is retried with the same triggers instead
        self.assertEqual((v.action, v.draft), ("retry", None))
        self.assertEqual([r.kind for r in v.retries], ["same"])

    def test_unrecognised_blocker(self) -> None:
        e = M.ExcuseEntry("bar", "2-1", verdict="REJECTED_TEMPORARILY", reasons=["odd"])
        c = classify(e, CFG)
        self.assertEqual(
            ([f.kind for f in c.findings], c.status), (["unrecognised"], "waiting")
        )
        a = assess(e, c, {}, CFG)
        (v,), (req,) = a.verdicts, a.investigations
        self.assertEqual((v.action, v.draft, req.kind), ("wait", None, "blocker"))
        self.assertIn("verdict: REJECTED_TEMPORARILY", req.lines)
        self.assertIn("pending", v.reason)
        inv = M.Investigation(
            True, "waits for a manual hint", sources=["https://x"], run="agent/2"
        )
        a = assess(e, c, {req.id: inv}, CFG)
        (v,) = a.verdicts
        self.assertEqual((v.action, v.draft, a.investigations), ("wait", None, []))
        self.assertIn("unverified", v.reason)
        self.assertIn("- investigation: waits for a manual hint", v.facts)


class Retries(unittest.TestCase):
    """When a failing test should be run again instead of (or before) a verdict.
    The upload up/2-1 is held up by foo 1.0-1's test on amd64."""

    UP = "up/2-1"
    BRITNEY = (
        "https://autopkgtest.ubuntu.com/request.cgi?release=tenacious&arch=amd64"
        "&package=foo&trigger=up%2F2-1"
    )

    def assess(self, runs, **evidence):
        e = M.ExcuseEntry(
            "up",
            "2-1",
            verdict="REJECTED_PERMANENTLY",
            autopkgtest=[
                M.AdtResult("foo", "1.0-1", "amd64", "REGRESSION", "L", self.BRITNEY)
            ],
        )
        h = M.AdtHistory("foo", "tenacious", "amd64", runs, runs[0].log_url)
        ev = {"adt:foo/amd64": h, "lp:foo": M.LpBugs("foo")}
        ev.setdefault("proposed:foo", M.ProposedVersions("foo"))
        ev.update(evidence)
        return assess(e, classify(e, CFG), ev, CFG)

    @staticmethod
    def mk(triggers, result, d, version="1.0-1"):  # also used by BulkRetries
        return M.AdtRun(version, triggers, d, result, f"L{d}")

    def test_flaky_is_retried_with_britneys_triggers_up_to_the_limit(self) -> None:
        r = self.mk
        a = self.assess([r(self.UP, "fail", "d3"), r(self.UP, "pass", "d2")])
        (v,) = a.verdicts
        (rr,) = v.retries
        self.assertEqual((v.action, rr.kind, rr.triggers), ("retry", "same", [self.UP]))
        self.assertIn("passes and fails", rr.why)
        self.assertIsNone(v.draft)
        self.assertEqual(a.retries, v.retries)
        self.assertEqual(
            rr.url,
            "https://autopkgtest.ubuntu.com/request.cgi?release=tenacious&arch=amd64"
            "&package=foo&trigger=up%2F2-1",
        )
        # 1 original + 2 retries with the same triggers: no more
        a = self.assess(
            [
                r(self.UP, "fail", "d3"),
                r(self.UP, "pass", "d2"),
                r(self.UP, "fail", "d1"),
            ]
        )
        (v,) = a.verdicts
        self.assertEqual((v.action, v.retries), ("no_action", []))

    def test_single_failure_and_testbed_error_are_retried(self) -> None:
        r = self.mk
        (v,) = self.assess([r(self.UP, "fail", "d1")]).verdicts
        self.assertEqual((v.action, [x.kind for x in v.retries]), ("retry", ["same"]))
        (v,) = self.assess([r(self.UP, "error", "d1", version="unknown")]).verdicts
        self.assertEqual([x.kind for x in v.retries], ["same"])
        self.assertIn("testbed", v.retries[0].why)

    def test_newer_version_in_proposed_is_tried_together_once(self) -> None:
        r = self.mk
        runs = [r(self.UP, "fail", "d2"), r(self.UP, "fail", "d1")]
        newer = {"proposed:foo": M.ProposedVersions("foo", ["1.1-1"])}
        (v,) = self.assess(runs, **newer).verdicts
        (rr,) = v.retries
        self.assertEqual(
            (rr.kind, rr.triggers), ("with-trigger", [self.UP, "foo/1.1-1"])
        )
        self.assertIn("trigger=up%2F2-1&trigger=foo%2F1.1-1", rr.url)
        # already tried with both (and failed): not again
        tried = [r(f"{self.UP} foo/1.1-1", "fail", "d3")] + runs
        (v,) = self.assess(tried, **newer).verdicts
        self.assertNotIn("with-trigger", [x.kind for x in v.retries])

    def test_co_trigger_of_a_passing_run_is_looked_up_first(self) -> None:
        r = self.mk
        runs = [
            r(self.UP, "fail", "d3"),
            r(f"bar/3-1 {self.UP}", "pass", "d2"),
            r("baz/1-1", "pass", "d2"),  # without the upload: not a candidate
            r(self.UP, "fail", "d1"),
        ]
        a = self.assess(runs)
        self.assertEqual([q.id for q in a.requests], ["proposed:bar"])
        self.assertNotIn("reference", [x.kind for x in a.retries])  # not while unsure
        a = self.assess(runs, **{"proposed:bar": M.ProposedVersions("bar", ["3-1"])})
        (rr,) = a.retries
        self.assertEqual(
            (rr.kind, rr.triggers, a.requests),
            ("with-trigger", [self.UP, "bar/3-1"], []),
        )
        # migrated meanwhile: no longer a candidate
        a = self.assess(runs, **{"proposed:bar": M.ProposedVersions("bar", [])})
        self.assertNotIn("with-trigger", [x.kind for x in a.retries])

    def test_many_candidates_use_all_proposed(self) -> None:
        r = self.mk
        names = ["b1", "b2", "b3", "b4"]
        runs = [r(self.UP, "fail", "d9")]
        runs += [r(f"{n}/1-1 {self.UP}", "pass", f"d{i}") for i, n in enumerate(names)]
        ev = {f"proposed:{n}": M.ProposedVersions(n, ["1-1"]) for n in names}
        (rr,) = self.assess(runs, **ev).retries
        self.assertEqual((rr.triggers, rr.all_proposed), ([self.UP], True))
        self.assertTrue(rr.url.endswith("&trigger=up%2F2-1&all-proposed=1"))

    def test_reference_when_the_failure_looks_like_the_tests_own(self) -> None:
        r = self.mk
        runs = [
            r(self.UP, "fail", "d5"),
            r(self.UP, "fail", "d4"),
            r("x/1-1", "fail", "d3"),
            r("y/1-1", "fail", "d2"),
        ]
        a = self.assess(runs)
        (v,) = a.verdicts
        (rr,) = v.retries
        self.assertEqual(
            (v.action, rr.kind, rr.triggers),
            ("retry", "reference", ["migration-reference/0"]),
        )
        self.assertIsNone(v.draft)  # no bug until the reference run says so
        self.assertIn("approval", v.reason)
        # a reference run after the failure: not again; the normal rules apply
        ref_pass = [r("migration-reference/0", "pass", "d6")] + runs
        (v,) = self.assess(ref_pass).verdicts
        self.assertEqual((v.action, v.retries), ("file_bug", []))
        ref_fail = [r("migration-reference/0", "fail", "d6")] + runs
        (v,) = self.assess(ref_fail).verdicts
        self.assertEqual((v.action, v.basis), ("file_bug", "reference-fail"))
        self.assertIn("fails too", v.reason)
        self.assertIn("with nothing from -proposed fails too", v.draft.description)
        self.assertNotIn("migration-reference", v.draft.description)
        (v,) = self.assess(ref_pass).verdicts
        self.assertEqual(v.basis, "")
        # it passed sometime: not the test's own
        (v,) = self.assess(runs + [r("z/1-1", "pass", "d1")]).verdicts
        self.assertNotIn("reference", [x.kind for x in v.retries])

    def test_settled_passes_do_not_retry_and_say_what_it_passed_with(self) -> None:
        r = self.mk
        (v,) = self.assess(
            [r(f"{self.UP} foo/1.1-1", "pass", "d2"), r(self.UP, "fail", "d1")]
        ).verdicts
        self.assertEqual((v.action, v.retries), ("no_action", []))
        self.assertTrue(any("passes together with `foo/1.1-1`" in x for x in v.facts))

    def test_report_lists_the_retries(self) -> None:
        r = self.mk
        a = self.assess([r(self.UP, "fail", "d3"), r(self.UP, "pass", "d2")])
        md, summary, _ = render(
            M.ReportInput(
                "tenacious",
                "t",
                "g",
                "n",
                "dry-run",
                3,
                [
                    M.ItemReport(
                        "up", "2-1", "1-1", 9.0, "blocked-by-others", assessment=a
                    )
                ],
            )
        )
        self.assertIn("Retry (same) on amd64, triggers `up/2-1`", md)
        self.assertIn("[request](https://autopkgtest.ubuntu.com/request.cgi?", md)
        self.assertIn("1 test retry proposed (0 against the release pocket)", summary)


class BulkRetries(unittest.TestCase):
    """Many failing tests: retry them all, round after round, until few remain."""

    UP = "up/2-1"

    def entry(self, n: int) -> M.ExcuseEntry:
        rs = [
            M.AdtResult(
                f"t{i}",
                "1-1",
                "amd64",
                "REGRESSION",
                f"https://autopkgtest.ubuntu.com/results/t{i}/{i}@/log.gz",
                "https://autopkgtest.ubuntu.com/request.cgi?release=tenacious"
                f"&arch=amd64&package=t{i}&trigger=up%2F2-1&trigger=x%2F1",
            )
            for i in range(n)
        ]
        return M.ExcuseEntry(
            "up", "2-1", verdict="REJECTED_PERMANENTLY", autopkgtest=rs
        )

    def assess(self, e, **ev):
        return assess(e, classify(e, CFG), ev, CFG)

    def test_below_the_threshold_nothing_in_bulk(self) -> None:
        a = self.assess(self.entry(4))
        self.assertFalse([r for r in a.retries if r.bulk])

    def test_unread_tests_are_retried_with_britneys_triggers(self) -> None:
        a = self.assess(self.entry(9))  # 6 probed (budget), none readable here
        bulk = [r for r in a.retries if r.bulk]
        self.assertEqual(len(bulk), 9)
        self.assertEqual(bulk[0].kind, "same")
        self.assertEqual(bulk[0].triggers, [self.UP, "x/1"])
        self.assertEqual(len({r.id for r in bulk}), 9)
        self.assertEqual(a.recheck_hours, 12.0)
        md, summary, _ = render(
            M.ReportInput(
                "tenacious",
                "t",
                "g",
                "n",
                "dry-run",
                3,
                [
                    M.ItemReport(
                        "up", "2-1", "1-1", 9.0, "blocked-by-others", assessment=a
                    )
                ],
            )
        )
        self.assertIn("### Bulk retry: 9 failing test run(s)", md)
        self.assertIn(
            "- `t0` 1-1: [amd64](https://autopkgtest.ubuntu.com/request.cgi?", md
        )
        self.assertIn("bulk retries for 1 upload(s) (9 runs)", summary)
        states = {bulk[0].id: "sent", bulk[1].id: "passed"}
        md, _, _ = render(
            M.ReportInput(
                "tenacious",
                "t",
                "g",
                "n",
                "dry-run",
                3,
                [
                    M.ItemReport(
                        "up",
                        "2-1",
                        "1-1",
                        9.0,
                        "blocked-by-others",
                        assessment=a,
                        retry_states=states,
                    )
                ],
            )
        )
        self.assertIn("&trigger=x%2F1) (sent)", md)

    def test_a_newer_failure_is_a_new_round(self) -> None:
        e = self.entry(5)
        first = {r.package: r.id for r in self.assess(e).retries}
        e.autopkgtest[0].log_url = (
            "https://autopkgtest.ubuntu.com/results/t0/new@/log.gz"
        )
        second = {r.package: r.id for r in self.assess(e).retries}
        self.assertNotEqual(first["t0"], second["t0"])
        self.assertEqual(first["t1"], second["t1"])

    def test_decided_tests_stay_out(self) -> None:
        e = self.entry(6)
        r = Retries.mk
        bug = M.AdtHistory(  # corroborated: a bug, not a retry
            "t0",
            "tenacious",
            "amd64",
            [r(self.UP, "fail", "d2", "1-1"), r(self.UP, "fail", "d1", "1-1")],
            "Ld2",
        )
        settled = M.AdtHistory(
            "t1", "tenacious", "amd64", [r(self.UP, "pass", "d2", "1-1")], ""
        )
        used = M.AdtHistory(
            "t2",
            "tenacious",
            "amd64",
            [r(self.UP, "fail", f"d{i}", "1-1") for i in (3, 2, 1)],
            "Ld3",
        )
        # t3's test fails on one arch only, once: a per-test same retry, joining the round
        once = M.AdtHistory(
            "t3", "tenacious", "amd64", [r(self.UP, "fail", "d1", "1-1")], "Ld1"
        )
        a = self.assess(
            e,
            **{
                "adt:t0/amd64": bug,
                "adt:t1/amd64": settled,
                "adt:t2/amd64": used,
                "adt:t3/amd64": once,
            },
        )
        bulk = {r.package for r in a.retries if r.bulk}
        self.assertEqual(bulk, {"t3", "t4", "t5"})
        self.assertEqual(len([r for r in a.retries if r.package == "t3"]), 1)
        self.assertFalse(any(r.kind == "reference" and r.bulk for r in a.retries))


class Followed(unittest.TestCase):
    """Uploads from outside the team, triaged for what is in the way of ours."""

    OTHER = M.ExcuseEntry(
        "other",
        "5-1",
        verdict="REJECTED_PERMANENTLY",
        missing_builds=["amd64"],
        autopkgtest=[
            M.AdtResult("ours", "1-1", "amd64", "REGRESSION"),
            M.AdtResult("theirs", "2-1", "s390x", "REGRESSION"),
        ],
    )

    def test_scope_limits_findings_requests_and_status(self) -> None:
        c = classify(self.OTHER, CFG, M.Scope(tests_of=["ours"]))
        inside = [f.id for f in c.findings if not f.out_of_scope]
        self.assertEqual(inside, ["rdep:ours/1-1"])
        self.assertEqual(c.status, "blocked-by-others")  # the build is not ours
        self.assertTrue(
            all("theirs" not in r.id and "builds" not in r.id for r in c.requests)
        )
        a = assess(self.OTHER, c, {}, CFG)
        out = [v for v in a.verdicts if v.evidence == "out-of-scope"]
        self.assertEqual({v.finding_id for v in out}, {"build", "rdep:theirs/2-1"})
        self.assertTrue(all(v.draft is None and not v.retries for v in out))
        # unscoped: everything
        c = classify(self.OTHER, CFG)
        self.assertFalse(any(f.out_of_scope for f in c.findings))
        self.assertEqual(c.status, "needs-action")

    def test_scope_over_the_cli(self) -> None:
        r = subprocess.run(
            [sys.executable, str(SCRIPTS / "proposed_migration.py"), "classify"],
            input=json.dumps(
                {
                    "entry": M.to_dict(self.OTHER),
                    "config": {"series": "tenacious"},
                    "scope": {"tests_of": ["ours"]},
                }
            ),
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        c = json.loads(r.stdout)
        self.assertEqual(
            [f["id"] for f in c["findings"] if not f["out_of_scope"]], ["rdep:ours/1-1"]
        )

    def test_report_nests_followed_uploads(self) -> None:
        ours = M.ExcuseEntry(
            "mine",
            "3-1",
            verdict="REJECTED_BLOCKED_BY_ANOTHER_ITEM",
            blocked_by=["blk"],
        )
        blk = M.ExcuseEntry(
            "blk", "4-1", verdict="REJECTED_PERMANENTLY", missing_builds=["amd64"]
        )
        deeper = M.ExcuseEntry(
            "deep", "6-1", verdict="REJECTED_PERMANENTLY", missing_builds=["arm64"]
        )
        scope = M.Scope(tests_of=["ours"])

        def item(e, follow=None, scope=None):
            c = classify(e, CFG, scope)
            return M.ItemReport(
                e.source,
                e.new_version,
                "0",
                9.0,
                "x",
                assessment=assess(e, c, {}, CFG),
                follow=follow,
            )

        md, summary, _ = render(
            M.ReportInput(
                "tenacious",
                "t",
                "g",
                "n",
                "dry-run",
                3,
                [
                    item(ours),
                    item(blk, M.Follow(blocks=["mine/3-1"])),
                    item(deeper, M.Follow(blocks=["blk/4-1"])),
                    item(self.OTHER, M.Follow(held_up_by=["ours"]), scope),
                ],
            )
        )
        self.assertIn("**Waiting for other uploads (1)**", md)
        self.assertIn("## mine", md)
        self.assertIn("### Waits for `blk` 4-1", md)
        self.assertIn("#### Waits for `deep` 6-1", md)
        self.assertIn("## The team's tests holding up other uploads (1)", md)
        self.assertIn("### `other` 5-1, held up by the test of `ours`", md)
        self.assertIn(
            "Also blocked by (not followed: not in the way of the team's uploads)", md
        )
        self.assertNotIn("`theirs/2-1` (s390x)", md)  # not listed as judged
        self.assertNotIn("Also missing only the amd64 build: `other`", md)
        self.assertNotIn("Waiting (no action now)", md)  # mine is shown in full
        self.assertIn(
            "1 waiting", summary
        )  # followed uploads are not counted as the team's
        self.assertIn("3 upload(s) from outside the team followed", summary)
        md, _, _ = render(
            M.ReportInput(
                "tenacious", "t", "g", "n", "dry-run", 3, followed_capped=True
            )
        )
        self.assertIn("the limit on followed uploads was reached", md)


class DebianTask(unittest.TestCase):
    D = M.BugDraft("libselinux", "3.12-1", "libselinux: 3.12-1 FTBFS", "body")

    def test_a_matching_debian_bug_gives_a_linked_task(self) -> None:
        d = M.BugDraft(**self.D.__dict__)
        bugs = M.DebianBugs(
            ["libselinux"],
            [
                M.DebianBug(
                    "1157219",
                    "libselinux",
                    subject="FTBFS",
                    found=["libselinux/3.12-1"],
                )
            ],
        )
        M.add_debian(d, bugs)
        self.assertEqual((d.debian_source, d.debian_bug), ("libselinux", "1157219"))
        self.assertIn("Debian bug #1157219", d.description)

    def test_no_matching_debian_bug_no_task(self) -> None:
        d = M.BugDraft(**self.D.__dict__)
        other = M.DebianBug(
            "1", "libselinux", subject="old", found=["libselinux/3.9-1"]
        )
        M.add_debian(d, M.DebianBugs(["libselinux"], [other]))
        self.assertEqual((d.debian_source, d.debian_bug), ("", ""))


class Dedup(unittest.TestCase):
    D = M.BugDraft("pkg", "4:26.8.3.1-0ubuntu1", "pkg: 4:26.8.3.1-0ubuntu1 x", "")

    def test_version_scoped_own_bug(self) -> None:
        own_old = M.LpBug(
            "1", "pkg: 4:26.8.2-0ubuntu1 x", owner="the-bot", statuses=["New"]
        )
        self.assertEqual(
            dedup(self.D, M.LpBugs("pkg", [own_old]), "the-bot").action, "create"
        )
        own_new = M.LpBug(
            "2",
            "pkg: 4:26.8.3.1-0ubuntu1 x",
            owner="the-bot",
            statuses=["Fix Released"],
        )
        self.assertEqual(
            dedup(self.D, M.LpBugs("pkg", [own_old, own_new]), "the-bot").action,
            "skip-own",
        )

    def test_settled_other_bug_does_not_block(self) -> None:
        b = M.LpBug(
            "3", "pkg 4:26.8.3.1-0ubuntu1 fails", owner="someone", statuses=["Invalid"]
        )
        self.assertEqual(
            dedup(self.D, M.LpBugs("pkg", [b]), "the-bot").action, "create"
        )

    def test_epoch_matching(self) -> None:
        self.assertTrue(
            version_in_text(
                "libreoffice/4:26.8.3.1-0ubuntu1 fails", "4:26.8.3.1-0ubuntu1"
            )
        )
        self.assertFalse(version_in_text("4:26.8.3.1-0ubuntu10", "4:26.8.3.1-0ubuntu1"))


class Render(unittest.TestCase):
    def test_shape(self) -> None:
        ev = {
            "builds:c2esp/27-12": builds(
                "c2esp", "27-12", {"amd64": "c2esp_amd64_build.txt.gz"}
            ),
            "lp:c2esp": M.LpBugs("c2esp"),
            "adt:ffmpeg/i386": adt("ffmpeg", "i386", "ffmpeg_i386.html"),
        }
        items = []
        for name in ("c2esp", "harfbuzz", "brltty", "trace-cmd"):
            e = ENTRIES[name]
            items.append(
                M.ItemReport(
                    e.source,
                    e.new_version,
                    e.old_version,
                    e.age_days,
                    "assessed",
                    assessment=assess(e, classify(e, CFG), ev, CFG),
                )
            )
        items.append(M.ItemReport("young", "1-1", age_days=0.5, state="too-new"))
        md, summary, drafts = render(
            M.ReportInput(
                "tenacious",
                "debcrafters-packages",
                "2026-12-10 12:34",
                "now",
                "dry-run",
                3.0,
                items,
                77,
            )
        )
        self.assertIn("## c2esp: 27-12 FTBFS", drafts)  # full text: drafts document
        self.assertIn("- `c2esp: 27-12 FTBFS", md)  # report: one line
        self.assertNotIn("Failure on", md)
        heads = [ln for ln in md.splitlines() if ln.startswith("## ")]
        self.assertEqual(heads[:2], ["## c2esp", "## harfbuzz"])
        self.assertIn("## Bugs to file (1)", heads)
        self.assertIn("1 need attention", summary)
        self.assertIn("77 item(s)", md)
        self.assertIn("`young` (0.5d)", md)

    def test_unjudged_blockers_collapse(self) -> None:
        e = ENTRIES["lz4"]
        a = assess(e, classify(e, CFG), {}, CFG)
        md, _, _ = render(
            M.ReportInput(
                "tenacious",
                "t",
                "g",
                "now",
                "dry-run",
                3.0,
                [M.ItemReport(e.source, e.new_version, assessment=a, state="assessed")],
            )
        )
        self.assertIn("other failing test(s), not judged", md)
        self.assertEqual(
            sum(1 for ln in md.splitlines() if ln.startswith("### Blocked by")), 0
        )

    def test_single_arch_cluster_note(self) -> None:
        e = M.ExcuseEntry(
            "cairo",
            "2-1",
            verdict="REJECTED_PERMANENTLY",
            autopkgtest=[
                M.AdtResult(f"rdep{i}", "1-1", "ppc64el", "REGRESSION")
                for i in range(6)
            ],
        )
        a = assess(e, classify(e, CFG), {}, CFG)
        md, _, _ = render(
            M.ReportInput(
                "tenacious",
                "t",
                "g",
                "now",
                "dry-run",
                3.0,
                [M.ItemReport(e.source, e.new_version, assessment=a, state="assessed")],
            )
        )
        self.assertIn("6 of these 6 fail only on ppc64el", md)


class Cli(unittest.TestCase):
    def cli(self, *args: str, stdin: str = "") -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "proposed_migration.py"), *args],
            input=stdin,
            capture_output=True,
            text=True,
        )

    def test_roundtrip_and_exit_codes(self) -> None:
        e = json.loads((FX / "entries.json").read_text())["harfbuzz"]
        r = self.cli(
            "classify",
            stdin=json.dumps({"entry": e, "config": {"series": "tenacious"}}),
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        c = json.loads(r.stdout)
        r = self.cli(
            "assess",
            stdin=json.dumps(
                {
                    "entry": e,
                    "classification": c,
                    "evidence": {},
                    "config": {"series": "tenacious"},
                }
            ),
        )
        self.assertEqual(json.loads(r.stdout)["verdicts"][0]["action"], "wait")
        # unavailable evidence arrives as {"error": ...} for every kind (seen live: SourceBlocked)
        err = {r["id"]: {"error": "SourceBlocked: refused"} for r in c["requests"]}
        r = self.cli(
            "assess",
            stdin=json.dumps(
                {
                    "entry": e,
                    "classification": c,
                    "evidence": err,
                    "config": {"series": "tenacious"},
                }
            ),
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        v = json.loads(r.stdout)["verdicts"][0]
        self.assertEqual(v["action"], "wait")
        self.assertIn("could not be read (SourceBlocked)", v["reason"])
        self.assertEqual(
            (v["evidence"], v["evidence_error"]), ("unavailable", "SourceBlocked")
        )
        self.assertEqual(self.cli("classify", stdin="nope").returncode, 64)
        self.assertEqual(self.cli("classify", stdin="{}").returncode, 64)
        self.assertEqual(
            self.cli(
                "assess",
                stdin=json.dumps(
                    {
                        "entry": e,
                        "classification": c,
                        "evidence": {"zz:x": {}},
                        "config": {"series": "t"},
                    }
                ),
            ).returncode,
            64,
        )
        self.assertEqual(json.loads(self.cli("contract").stdout), {"version": 1})
        d = {
            "target": "pkg",
            "version": "1-1",
            "title": "pkg: 1-1 x",
            "description": "",
        }
        r = self.cli(
            "dedup",
            stdin=json.dumps(
                {
                    "draft": d,
                    "lp_bugs": {
                        "bugs": [
                            {
                                "id": "9",
                                "title": "pkg: 1-1 x",
                                "owner": "the-bot",
                                "statuses": ["New"],
                            }
                        ]
                    },
                    "config": {"series": "t", "bot": "the-bot"},
                }
            ),
        )
        self.assertEqual(json.loads(r.stdout)["action"], "skip-own")


if __name__ == "__main__":
    unittest.main()
