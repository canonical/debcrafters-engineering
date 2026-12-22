"""Focused stdlib tests; run from the skill directory:

    PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s scripts/tests -v

Fixtures are small, sanitized reductions of the MPs named in each test.
"""

from __future__ import annotations

import copy
import gzip
from contextlib import redirect_stdout
import io
import json
import sys
import tarfile
import unittest
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import lp_mp_validation as M  # noqa: E402

FX = HERE / "fixtures"


def fixture(name: str):
    return json.loads((FX / name).read_text())


def log(name: str) -> str:
    return (FX / name).read_text()


def make_artifacts(
    log_text: str,
    exitcode: int,
    packages: str = "",
    actual: dict | None = None,
) -> bytes:
    parsed = M.parse_log(log_text)
    actual = actual if actual is not None else parsed["actual_testpkg"]
    files = {
        "exitcode": f"{exitcode}\n",
        "summary": "".join(
            f"{item['test']} {item['result']}{(' ' + item['detail']) if item['detail'] else ''}\n"
            for item in parsed["test_outcomes"]
        ),
    }
    if actual:
        files["testpkg-version"] = f"{actual['source_package']} {actual['version']}\n"
    if packages:
        files["testbed-packages"] = packages
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as archive:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return raw.getvalue()


class FakeClient(M.Client):
    def __init__(self, json_routes=None, byte_routes=None):
        super().__init__()
        self.json_routes = json_routes or {}
        self.byte_routes = byte_routes or {}
        self.calls = []

    def json(self, url: str):
        self.calls.append(url)
        if url not in self.json_routes:
            raise M.FetchError(f"missing JSON fixture: {url}")
        value = self.json_routes[url]
        value = value() if callable(value) else value
        if isinstance(value, Exception):
            raise value
        return copy.deepcopy(value)

    def get_bytes(self, url: str, limit: int = M.MAX_DOWNLOAD) -> bytes:
        self.calls.append(url)
        if url not in self.byte_routes:
            raise M.FetchError(f"missing byte fixture: {url}")
        value = self.byte_routes[url]
        if isinstance(value, Exception):
            raise value
        raw = value.encode() if isinstance(value, str) else value
        if len(raw) > limit:
            raise M.FetchError("fixture exceeds bound")
        return raw


def test_report(package: str, sha: str, version: str, spec: dict) -> dict:
    status = "passed" if spec["result"] == "Succeeded" else "failed"
    url = f"https://autopkgtest.ubuntu.com/results/autopkgtest-noble-tester-mp/noble/{spec['arch']}/{package[0]}/{package}/run%40/log.gz"
    return {
        "self_link": f"https://api.launchpad.net/devel/+status/{spec['arch']}",
        "group_name": "package-validation",
        "title": f"autopkgtest: {package} ({spec['arch']})",
        "commit_sha1": sha,
        "distro_arch_series_link": f"https://api.launchpad.net/devel/ubuntu/noble/{spec['arch']}",
        "url": url if spec["result"] != "Waiting" else None,
        "result": spec["result"],
        "result_summary": f"exit {spec.get('exitcode')}" if spec.get("exitcode") is not None else None,
        "properties": {
            "validation_id": 1,
            "autopkgtest": {
                "status": "pending" if spec["result"] == "Waiting" else status,
                "service_metadata": {
                    "request_parameters": [
                        ["release", "noble"],
                        ["arch", spec["arch"]],
                        ["package", package],
                        ["ppa", "tester/mp"],
                        ["trigger", f"{package}/{version}"],
                    ],
                    "matched_results": (
                        {}
                        if spec["result"] == "Waiting"
                        else {status: {"url": url, "summary": "raw result", "exitcode": spec["exitcode"]}}
                    ),
                },
            },
        },
    }


class NativeCaseTests(unittest.TestCase):
    def test_cron_upload_failure_and_archive_sentinel(self) -> None:
        data = fixture("cron_upload.json")
        archive_api = M.web_to_api(data["reports"][0]["url"])
        source_api = M.web_to_api(data["reports"][1]["url"])
        client = FakeClient(
            {
                archive_api: {"web_link": data["reports"][0]["url"]},
                archive_api + "?" + urllib.parse.urlencode({"ws.op": "getPublishedSources", "source_name": "cron"}): {
                    "entries": [data["old_publication"]]
                },
                source_api: data["source_build"],
            }
        )
        run = M.process_native_run(client, "174", data["reports"], "cron", data["sha"])
        self.assertEqual(run["check_counts"], {"source_build": 1, "binary_build": 0, "autopkgtest": 0, "total": 1})
        self.assertEqual(run["source_build"]["labels"], ["source_upload_failed"])
        self.assertTrue(run["source_build"]["native_suffix_valid"])
        self.assertNotIn("source_build_failed", run["source_build"]["labels"])
        self.assertEqual(run["labels"], ["not_reported", "source_upload_failed"])
        self.assertEqual(run["missing_stages"], ["binary_build", "autopkgtest"])
        self.assertEqual(run["binary_builds"], [])
        self.assertEqual(run["autopkgtests"], [])
        self.assertEqual(run["source_publications"], [], "old PPA publications must not validate this head")
        self.assertTrue(run["source_build"]["build_log_url"].endswith("buildlog.txt.gz"))
        self.assertTrue(run["source_build"]["upload_log_url"].endswith("upload_174_log.txt"))

    def test_archive_only_run_reports_every_stage_missing(self) -> None:
        data = fixture("cron_upload.json")
        archive = data["reports"][0]
        archive_api = M.web_to_api(archive["url"])
        client = FakeClient(
            {
                archive_api: {"web_link": archive["url"]},
                archive_api + "?" + urllib.parse.urlencode({"ws.op": "getPublishedSources", "source_name": "cron"}): {"entries": []},
            }
        )
        run = M.process_native_run(client, "174", [archive], "cron", data["sha"])
        self.assertEqual(run["check_counts"]["total"], 0)
        self.assertEqual(run["labels"], ["not_reported"])
        self.assertEqual(run["missing_stages"], ["source_build", "binary_build", "autopkgtest"])

        publications_url = archive_api + "?" + urllib.parse.urlencode({"ws.op": "getPublishedSources", "source_name": "cron"})
        second_publications = publications_url + "&page=2"
        client.json_routes[publications_url] = {
            "entries": [],
            "next_collection_link": second_publications,
        }
        client.json_routes[second_publications] = M.FetchError("publication page unavailable")
        version = "3.0pl1-184ubuntu2.1" + data["version_suffix"]
        pending = test_report(
            "cron", data["sha"], version, {"arch": "amd64", "result": "Waiting", "exitcode": None}
        )
        partial = M.process_native_run(client, "174", [archive, pending], "cron", data["sha"])
        self.assertEqual(partial["expected_source_versions"], [version])
        self.assertFalse(partial["expected_source_versions_complete"])

        incomplete = M.process_native_run(
            client, "174", [archive], "cron", data["sha"], reports_complete=False
        )
        self.assertEqual(incomplete["labels"], ["validation_unavailable"])
        self.assertNotIn("not_reported", incomplete["labels"])

    def test_terminal_build_states_are_not_pending(self) -> None:
        expected = {
            "Cancelled build": "build_cancelled",
            "Build for superseded Source": "build_superseded",
            "Dependency wait": "build_blocked",
            "Chroot problem": "build_blocked",
        }
        for state, label in expected.items():
            with self.subTest(state=state):
                self.assertEqual(M.build_state_labels(state, state, "binary"), [label])
        for state in (
            "Needs building",
            "Currently building",
            "Uploading build",
            "Gathering build output",
            "Cancelling build",
            "Building",
        ):
            with self.subTest(active_state=state):
                self.assertEqual(M.build_state_labels(state, state, "binary"), ["pending"])

    def test_dependency_triggers_do_not_pollute_candidate_versions(self) -> None:
        matrix = fixture("cron_matrix.json")
        source = fixture("cron_upload.json")
        base_version = "3.0pl1-184ubuntu2.1"
        suffix = matrix["version"][len(base_version):]
        source_report = copy.deepcopy(source["reports"][1])
        source_report["commit_sha1"] = matrix["sha"]
        source_report["result"] = "Succeeded"
        source_report["result_summary"] = "Successfully built"
        source_build = copy.deepcopy(source["source_build"])
        source_build["commit_sha1"] = matrix["sha"]
        source_build["version_suffix"] = suffix
        source_build["buildstate"] = "Successfully built"
        spec = next(item for item in matrix["tests"] if item["arch"] == "s390x")
        test = test_report("cron", matrix["sha"], matrix["version"], spec)
        parameters = test["properties"]["autopkgtest"]["service_metadata"]["request_parameters"]
        parameters.append(["trigger", "dependency-source/1.0"])
        binary_url = "https://launchpad.net/~tester/+archive/ubuntu/mp-514208/+build/1"
        binary_report = {
            "self_link": "status/binary",
            "group_name": "package-validation",
            "title": "binary-build/s390x",
            "commit_sha1": matrix["sha"],
            "url": binary_url,
            "result": "Succeeded",
            "result_summary": "Successfully built",
            "properties": {"validation_id": 174},
        }
        binary_build = {
            "self_link": M.web_to_api(binary_url),
            "buildstate": "Successfully built",
            "arch_tag": "s390x",
            "source_package_version": matrix["version"],
            "distro_series_link": "https://api.launchpad.net/devel/ubuntu/noble",
            "pocket": "Release",
        }
        text = log(spec["log"])
        client = FakeClient(
            {
                M.web_to_api(source_report["url"]): source_build,
                M.web_to_api(binary_url): binary_build,
            },
            {
                test["url"]: text,
                M.urllib.parse.urljoin(test["url"], "artifacts.tar.gz"): make_artifacts(text, 0),
            },
        )
        run = M.process_native_run(client, "174", [source_report, binary_report, test], "cron", matrix["sha"])
        self.assertEqual(run["expected_source_versions"], [matrix["version"]])
        self.assertEqual(run["autopkgtests"][0]["labels"], ["passed"])
        self.assertNotIn("wrong_or_mixed_version", run["labels"])
        self.assertEqual(run["missing_stages"], [])

        incomplete = M.process_native_run(
            client,
            "174",
            [source_report, binary_report, test],
            "cron",
            matrix["sha"],
            reports_complete=False,
        )
        self.assertEqual(incomplete["missing_stages"], [])
        self.assertIn("validation_unavailable", incomplete["labels"])

        other_version = base_version.replace("ubuntu2.1", "ubuntu2.2") + suffix
        client.json_routes[M.web_to_api(binary_url)]["source_package_version"] = other_version
        binary_conflict = M.process_native_run(
            client, "174", [source_report, binary_report, test], "cron", matrix["sha"]
        )
        self.assertTrue(binary_conflict["coherent_version_conflict"])
        self.assertIn("wrong_or_mixed_version", binary_conflict["labels"])

        client.json_routes[M.web_to_api(binary_url)]["source_package_version"] = matrix["version"]
        second_spec = {**spec, "arch": "amd64"}
        second_test = test_report("cron", matrix["sha"], other_version, second_spec)
        second_text = log(spec["log"]).replace(matrix["version"], other_version)
        client.byte_routes[second_test["url"]] = second_text
        client.byte_routes[M.urllib.parse.urljoin(second_test["url"], "artifacts.tar.gz")] = make_artifacts(second_text, 0)
        cross_report = M.process_native_run(
            client,
            "174",
            [source_report, binary_report, test, second_test],
            "cron",
            matrix["sha"],
        )
        self.assertTrue(cross_report["coherent_version_conflict"])
        self.assertIn("wrong_or_mixed_version", cross_report["labels"])

        archive = copy.deepcopy(source["reports"][0])
        archive_api = M.web_to_api(archive["url"])
        publication = copy.deepcopy(source["old_publication"])
        publication["source_package_version"] = matrix["version"]
        publication["status"] = "Published"
        client.json_routes[archive_api] = {"web_link": archive["url"]}
        client.json_routes[
            archive_api + "?" + urllib.parse.urlencode({"ws.op": "getPublishedSources", "source_name": "cron"})
        ] = {"entries": [publication]}
        pending_test = test_report(
            "cron",
            matrix["sha"],
            other_version,
            {"arch": "amd64", "result": "Waiting", "exitcode": None},
        )
        publication_conflict = M.process_native_run(
            client, "174", [archive, pending_test], "cron", matrix["sha"]
        )
        self.assertTrue(publication_conflict["coherent_version_conflict"])
        self.assertIn("wrong_or_mixed_version", publication_conflict["labels"])

        publications_url = archive_api + "?" + urllib.parse.urlencode({"ws.op": "getPublishedSources", "source_name": "cron"})
        second_publications = publications_url + "&page=2"
        client.json_routes[publications_url] = {
            "entries": [publication],
            "next_collection_link": second_publications,
        }
        client.json_routes[second_publications] = M.FetchError("later publication page unavailable")
        incomplete_publication = M.process_native_run(
            client, "174", [archive, pending_test], "cron", matrix["sha"]
        )
        self.assertFalse(incomplete_publication["expected_source_versions_complete"])
        self.assertFalse(incomplete_publication["coherent_version_conflict"])
        self.assertNotIn("wrong_or_mixed_version", incomplete_publication["labels"])

        client.json_routes[M.web_to_api(binary_url)]["source_package_version"] = "3.0pl1-184ubuntu2"
        suffix_conflict = M.process_native_run(
            client, "174", [binary_report], "cron", matrix["sha"]
        )
        self.assertTrue(suffix_conflict["coherent_version_conflict"])
        self.assertIn("wrong_or_mixed_version", suffix_conflict["labels"])

        client.json_routes[M.web_to_api(source_report["url"])]["version_suffix"] = "1.0"
        source_suffix_conflict = M.process_native_run(
            client, "174", [source_report], "cron", matrix["sha"]
        )
        self.assertTrue(source_suffix_conflict["coherent_version_conflict"])
        self.assertIn("wrong_or_mixed_version", source_suffix_conflict["labels"])

        log_only = test_report("cron", matrix["sha"], matrix["version"], spec)
        parameters = log_only["properties"]["autopkgtest"]["service_metadata"]["request_parameters"]
        parameters[:] = [pair for pair in parameters if pair[0] != "trigger"]
        log_text = "  0s '--env=ADT_TEST_TRIGGERS=cron/1.0'\n  1s smoke PASS\n  2s @@@@ summary\n  2s smoke PASS\n"
        client.byte_routes[log_only["url"]] = log_text
        client.byte_routes[M.urllib.parse.urljoin(log_only["url"], "artifacts.tar.gz")] = make_artifacts(log_text, 0)
        log_only_run = M.process_native_run(client, "174", [log_only], "cron", matrix["sha"])
        self.assertEqual(log_only_run["expected_source_versions"], ["1.0"])
        self.assertTrue(log_only_run["coherent_version_conflict"])
        self.assertIn("wrong_or_mixed_version", log_only_run["labels"])
        self.assertIn("wrong_or_mixed_version", log_only_run["autopkgtests"][0]["labels"])

        prepopulated = test_report("cron", matrix["sha"], "1.0", spec)
        prepopulated_text = log(spec["log"]).replace(matrix["version"], "1.0")
        client.byte_routes[prepopulated["url"]] = prepopulated_text
        client.byte_routes[M.urllib.parse.urljoin(prepopulated["url"], "artifacts.tar.gz")] = make_artifacts(prepopulated_text, 0)
        prepopulated_run = M.process_native_run(client, "174", [prepopulated], "cron", matrix["sha"])
        self.assertIn("wrong_or_mixed_version", prepopulated_run["autopkgtests"][0]["labels"])

        valid_text = (
            f"  0s '--env=ADT_TEST_TRIGGERS=cron/{matrix['version']}'\n"
            f"  1s testing package cron version {matrix['version']}\n"
            "  2s smoke PASS\n  3s @@@@ summary\n  3s smoke PASS\n"
        )
        client.byte_routes[log_only["url"]] = valid_text
        client.byte_routes[M.urllib.parse.urljoin(log_only["url"], "artifacts.tar.gz")] = make_artifacts(valid_text, 0)
        valid_run = M.process_native_run(client, "174", [log_only], "cron", matrix["sha"])
        valid_test = valid_run["autopkgtests"][0]
        self.assertEqual(valid_test["expected_source_versions"], [matrix["version"]])
        self.assertTrue(valid_test["actual_version_matched"])
        self.assertFalse(valid_run["coherent_version_conflict"])
        self.assertNotIn("wrong_or_mixed_version", valid_run["labels"])

        late_one = test_report("cron", matrix["sha"], matrix["version"], {"arch": "arm64", "result": "Succeeded", "exitcode": 0, "log": spec["log"]})
        late_two = test_report("cron", matrix["sha"], matrix["version"], {"arch": "armhf", "result": "Succeeded", "exitcode": 0, "log": spec["log"]})
        for late_report in (late_one, late_two):
            late_parameters = late_report["properties"]["autopkgtest"]["service_metadata"]["request_parameters"]
            late_parameters[:] = [pair for pair in late_parameters if pair[0] != "trigger"]
        empty_text = (
            f"  0s Get:1 archive cron-daemon-common {matrix['version']}\n"
            "  0s Setting up cron-daemon-common\n  0s Setting up libc6\n"
            "  1s smoke PASS\n  2s @@@@ summary\n  2s smoke PASS\n"
        )
        client.byte_routes[late_one["url"]] = empty_text
        client.byte_routes[M.urllib.parse.urljoin(late_one["url"], "artifacts.tar.gz")] = make_artifacts(
            empty_text,
            0,
            f"cron\t{other_version}\ncron-daemon-common\t{other_version}\nlibc6\t2.42\n",
            actual={},
        )
        client.byte_routes[late_two["url"]] = valid_text
        client.byte_routes[M.urllib.parse.urljoin(late_two["url"], "artifacts.tar.gz")] = make_artifacts(valid_text, 0)
        late_run = M.process_native_run(
            client, "174", [late_one, late_two], "cron", matrix["sha"]
        )
        self.assertIn("wrong_or_mixed_version", late_run["autopkgtests"][0]["labels"])
        self.assertIn(
            "cron-daemon-common",
            late_run["autopkgtests"][0]["installed_binary_versions"],
        )
        self.assertNotIn(
            "libc6",
            late_run["autopkgtests"][0]["installed_binary_versions"],
        )
        self.assertTrue(late_run["coherent_version_conflict"])
        self.assertIn("wrong_or_mixed_version", late_run["labels"])

        client.byte_routes[M.urllib.parse.urljoin(late_one["url"], "artifacts.tar.gz")] = make_artifacts(
            empty_text, 0, "cron\t3.0pl1-184ubuntu2\n", actual={}
        )
        installed_suffix = M.process_native_run(
            client, "174", [late_one], "cron", matrix["sha"]
        )
        self.assertTrue(installed_suffix["coherent_version_conflict"])
        self.assertIn("wrong_or_mixed_version", installed_suffix["labels"])
        self.assertIn("wrong_or_mixed_version", installed_suffix["autopkgtests"][0]["labels"])
        self.assertTrue(installed_suffix["autopkgtests"][0]["coherent_version_conflict"])

    def test_cron_per_arch_matrix_and_mixed_versions(self) -> None:
        data = fixture("cron_matrix.json")
        entries = {}
        for spec in data["tests"]:
            text = log(spec["log"])
            packages = log(spec["packages"]) if spec.get("packages") else ""
            artifacts = M.parse_artifacts(make_artifacts(text, spec["exitcode"], packages))
            report = test_report("cron", data["sha"], data["version"], spec)
            entry = M.make_autopkgtest(
                report=report,
                log_url=report["url"],
                log_text=text,
                artifacts=artifacts,
                artifact_url=M.urllib.parse.urljoin(report["url"], "artifacts.tar.gz"),
                artifact_attempted=True,
                source_package="cron",
                expected_versions=(
                    [data["version"], "3.0pl1-184ubuntu2"]
                    if spec["arch"] == "riscv64"
                    else [data["version"]]
                ),
                commit_shas=[data["sha"]],
                native=True,
            )
            entries[spec["arch"]] = entry
        for arch in ("amd64", "i386"):
            self.assertEqual(entries[arch]["labels"], ["test_failed"])
            self.assertNotIn("setup_or_network_error", entries[arch]["labels"])
        for arch in ("arm64", "armhf", "ppc64el"):
            self.assertIn("setup_or_network_error", entries[arch]["labels"])
            self.assertNotIn("test_failed", entries[arch]["labels"])
            self.assertNotIn("passed", entries[arch]["labels"])
        riscv = entries["riscv64"]
        self.assertEqual(riscv["labels"], ["all_tests_skipped", "wrong_or_mixed_version"])
        self.assertEqual(
            riscv["installed_binary_versions"],
            {
                "cron": "3.0pl1-184ubuntu2",
                "cron-daemon-common": data["version"],
            },
        )
        self.assertNotIn("unrelated-package", riscv["installed_binary_versions"])
        self.assertEqual(entries["s390x"]["labels"], ["passed"])
        combined = M.labels(label for entry in entries.values() for label in entry["labels"])
        self.assertIn("passed", combined)
        self.assertIn("test_failed", combined, "s390x passing must not cancel other arches")
        self.assertIn("setup_or_network_error", combined)
        self.assertEqual(M.parse_log(log("cron_amd64.log"))["test_outcomes"][-1]["result"], "FAIL")

    def test_open_vm_tools_no_tests_is_not_pass_or_regression(self) -> None:
        data = fixture("open_vm_tools.json")
        text = log(data["log"])
        spec = {"arch": "amd64", "result": "Failed", "exitcode": 8}
        report = test_report("open-vm-tools", data["source_sha"], data["version"], spec)
        entry = M.make_autopkgtest(
            report=report,
            log_url=report["url"],
            log_text=text,
            artifacts=M.parse_artifacts(make_artifacts(text, 8)),
            artifact_url="artifacts.tar.gz",
            artifact_attempted=True,
            source_package="open-vm-tools",
            expected_versions=[data["version"]],
            commit_shas=[data["source_sha"]],
            native=True,
        )
        self.assertEqual(entry["labels"], ["no_tests_defined"])
        self.assertNotIn("passed", entry["labels"])
        self.assertNotIn("test_failed", entry["labels"])
        self.assertNotIn("all_tests_skipped", entry["labels"])
        ambiguous = M.make_autopkgtest(
            report=report,
            log_url=report["url"],
            log_text=None,
            artifacts=None,
            artifact_url="artifacts.tar.gz",
            artifact_attempted=True,
            source_package="open-vm-tools",
            expected_versions=[data["version"]],
            commit_shas=[data["source_sha"]],
            native=True,
        )
        self.assertNotIn("no_tests_defined", ambiguous["labels"])
        self.assertNotIn("all_tests_skipped", ambiguous["labels"])
        self.assertNotIn("passed", ambiguous["labels"])
        self.assertNotIn("test_failed", ambiguous["labels"])
        self.assertIn("artifact_unavailable", ambiguous["labels"])

    def test_successful_build_with_missing_test_is_not_pending_or_passed(self) -> None:
        data = fixture("cron_upload.json")
        reports = copy.deepcopy(data["reports"])
        reports[1]["result"] = "Succeeded"
        reports[1]["result_summary"] = "Successfully built"
        source_api = M.web_to_api(reports[1]["url"])
        source = copy.deepcopy(data["source_build"])
        source["buildstate"] = "Successfully built"
        binary_url = "https://launchpad.net/~tester/+archive/ubuntu/mp-514208/+build/1"
        reports.append(
            {
                "self_link": "status/binary",
                "group_name": "package-validation",
                "title": "binary-build/amd64",
                "commit_sha1": data["sha"],
                "url": binary_url,
                "result": "Succeeded",
                "result_summary": "Successfully built",
                "properties": {"validation_id": 174},
            }
        )
        version = "3.0pl1-184ubuntu2.1" + data["version_suffix"]
        pub = copy.deepcopy(data["old_publication"])
        pub["source_package_version"] = version
        archive_api = M.web_to_api(reports[0]["url"])
        client = FakeClient(
            {
                archive_api: {"web_link": reports[0]["url"]},
                archive_api + "?" + urllib.parse.urlencode({"ws.op": "getPublishedSources", "source_name": "cron"}): {"entries": [pub]},
                source_api: source,
                M.web_to_api(binary_url): {
                    "self_link": M.web_to_api(binary_url),
                    "buildstate": "Successfully built",
                    "arch_tag": "amd64",
                    "source_package_version": version,
                    "distro_series_link": "https://api.launchpad.net/devel/ubuntu/stonking",
                    "pocket": "Release",
                },
            }
        )
        run = M.process_native_run(client, "174", reports, "cron", data["sha"])
        self.assertEqual(len(run["binary_builds"]), 1)
        self.assertEqual(len(run["autopkgtests"]), 1)
        self.assertEqual(run["autopkgtests"][0]["arch"], "amd64")
        self.assertEqual(run["autopkgtests"][0]["labels"], ["not_reported"])
        self.assertNotIn("pending", run["labels"])
        self.assertNotIn("passed", run["labels"])
        self.assertIn("source_build_succeeded", run["labels"])
        self.assertIn("binary_build_succeeded", run["labels"])


class ManualEvidenceTests(unittest.TestCase):
    def test_xwayland_unresolved_manual_ppa_stays_unverified(self) -> None:
        data = fixture("xwayland.json")
        pending_spec = {"arch": "amd64", "result": "Waiting", "exitcode": None}
        pending_report = test_report("xwayland", data["sha"], data["ppa_version"], pending_spec)
        pending = M.make_autopkgtest(
            report=pending_report,
            log_url=None,
            log_text=None,
            artifacts=None,
            artifact_url=None,
            artifact_attempted=False,
            source_package="xwayland",
            expected_versions=[data["ppa_version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertEqual(pending["labels"], ["pending"])
        log_url = "https://autopkgtest.ubuntu.com/results/autopkgtest-resolute/resolute/amd64/x/xwayland/run%40/log.gz"
        text = log(data["log"])
        client = FakeClient(
            byte_routes={log_url: text, M.urllib.parse.urljoin(log_url, "artifacts.tar.gz"): make_artifacts(text, 8)}
        )
        mp = {"web_link": "https://code.launchpad.net/mp/516808", "description": f"Log: {log_url}"}
        manual = M.process_manual(
            client, mp, [], "xwayland", [data["sha"]], candidate_versions=[data["ppa_version"]]
        )
        entry = manual["autopkgtests"][0]
        self.assertEqual(entry["labels"], ["no_tests_defined"])
        self.assertIsNone(entry["ppa_matched"])
        self.assertIsNone(entry["actual_version_matched"])
        self.assertFalse(entry["version_ppa_matched"])
        self.assertEqual(entry["commit_binding"]["status"], "unbound")
        self.assertEqual(entry["provenance"][0]["kind"], "description")

    def test_pending_listing_marker_discovers_external_wrong_version(self) -> None:
        data = fixture("xwayland.json")
        spec = {"arch": "amd64", "result": "Waiting", "exitcode": None}
        report = test_report("xwayland", data["sha"], data["ppa_version"], spec)
        metadata = report["properties"]["autopkgtest"]["service_metadata"]
        metadata["listing_marker"] = "noble/amd64/x/xwayland/run@/"
        requested, matched, _ = M.request_details(report)
        log_url, marker = M.native_autopkgtest_log_url(report, requested, matched)
        self.assertEqual(
            log_url,
            "https://autopkgtest.ubuntu.com/results/autopkgtest-noble-tester-mp/noble/amd64/x/xwayland/run@/log.gz",
        )
        self.assertEqual(marker, "noble/amd64/x/xwayland/run@/")
        text = log(data["log"])
        entry = M.make_autopkgtest(
            report=report,
            log_url=log_url,
            log_text=text,
            artifacts=M.parse_artifacts(make_artifacts(text, 8)),
            artifact_url=M.urllib.parse.urljoin(log_url, "artifacts.tar.gz"),
            artifact_attempted=True,
            source_package="xwayland",
            expected_versions=[data["ppa_version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertEqual(entry["labels"], ["no_tests_defined", "wrong_or_mixed_version"])
        self.assertNotIn("pending", entry["labels"])
        self.assertEqual(entry["actual_testpkg"]["version"], data["archive_version"])

    def test_incomplete_log_does_not_clear_pending(self) -> None:
        data = fixture("xwayland.json")
        spec = {"arch": "amd64", "result": "Waiting", "exitcode": None}
        report = test_report("xwayland", data["sha"], data["ppa_version"], spec)
        entry = M.make_autopkgtest(
            report=report,
            log_url="https://autopkgtest.ubuntu.com/results/example/log.gz",
            log_text="autopkgtest: testing package xwayland version still-running\n  1s smoke PASS\n",
            artifacts=None,
            artifact_url=None,
            artifact_attempted=True,
            source_package="xwayland",
            expected_versions=[data["ppa_version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertEqual(entry["labels"], ["pending"])

    def test_uncorrelated_matched_results_remain_pending(self) -> None:
        data = fixture("xwayland.json")
        spec = {"arch": "amd64", "result": "Waiting", "exitcode": None}
        report = test_report("xwayland", data["sha"], data["ppa_version"], spec)
        report["properties"]["autopkgtest"]["service_metadata"]["matched_results"] = {
            "failed": {"url": "https://autopkgtest.ubuntu.com/results/old-failure/log.gz", "exitcode": 4},
            "passed": {"url": "https://autopkgtest.ubuntu.com/results/old-pass/log.gz", "exitcode": 0},
        }
        requested, matched, exitcode = M.request_details(report)
        self.assertIsNone(exitcode)
        log_url, _ = M.native_autopkgtest_log_url(report, requested, matched)
        self.assertIsNone(log_url)
        entry = M.make_autopkgtest(
            report=report,
            log_url=log_url,
            log_text=None,
            artifacts=None,
            artifact_url=None,
            artifact_attempted=False,
            source_package="xwayland",
            expected_versions=[data["ppa_version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertEqual(entry["labels"], ["pending"])

    def test_terminal_report_does_not_borrow_history(self) -> None:
        data = fixture("xwayland.json")
        spec = {"arch": "amd64", "result": "Failed", "exitcode": 4}
        report = test_report("xwayland", data["sha"], data["ppa_version"], spec)
        report["properties"]["autopkgtest"]["service_metadata"]["matched_results"] = {
            "passed": {"url": "https://autopkgtest.ubuntu.com/results/old-pass/log.gz", "exitcode": 0}
        }
        requested, matched, exitcode = M.request_details(report)
        self.assertIsNone(exitcode)
        entry = M.make_autopkgtest(
            report=report,
            log_url=report["url"],
            log_text=None,
            artifacts=None,
            artifact_url=None,
            artifact_attempted=True,
            source_package="xwayland",
            expected_versions=[data["ppa_version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertNotIn("passed", entry["labels"])
        self.assertNotIn("pending", entry["labels"])
        self.assertIn("artifact_unavailable", entry["labels"])

    def test_lp_setup_exit_survives_artifact_success(self) -> None:
        data = fixture("cron_matrix.json")
        spec = next(item for item in data["tests"] if item["arch"] == "arm64")
        report = test_report("cron", data["sha"], data["version"], spec)
        text = log(spec["log"])
        entry = M.make_autopkgtest(
            report=report,
            log_url=report["url"],
            log_text=text,
            artifacts=M.parse_artifacts(make_artifacts(text, 0)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="cron",
            expected_versions=[data["version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertIn("setup_or_network_error", entry["labels"])
        self.assertIn("evidence_conflict", entry["labels"])
        self.assertNotIn("passed", entry["labels"])

        passing_text = log("cron_s390x.log")
        consistent = M.make_autopkgtest(
            report=report,
            log_url=report["url"],
            log_text=passing_text,
            artifacts=M.parse_artifacts(make_artifacts(passing_text, 20)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="cron",
            expected_versions=[data["version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertIn("setup_or_network_error", consistent["labels"])
        self.assertNotIn("evidence_conflict", consistent["labels"])

    def test_final_summary_can_complete_pending(self) -> None:
        data = fixture("xwayland.json")
        spec = {"arch": "amd64", "result": "Waiting", "exitcode": None}
        report = test_report("xwayland", data["sha"], data["ppa_version"], spec)
        report["properties"]["autopkgtest"]["service_metadata"]["matched_results"] = {}
        completed = M.make_autopkgtest(
            report=report,
            log_url=report["url"],
            log_text=f"  1s testing package xwayland version {data['ppa_version']}\n  2s smoke PASS\n  3s @@@@ summary\n  3s smoke PASS\n",
            artifacts={},
            artifact_url=None,
            artifact_attempted=False,
            source_package="xwayland",
            expected_versions=[data["ppa_version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertNotIn("pending", completed["labels"])
        self.assertIn("passed", completed["labels"])

    def test_incomplete_manual_log_is_pending_not_passed(self) -> None:
        entry = M.make_autopkgtest(
            report=None,
            log_url="https://autopkgtest.ubuntu.com/results/example/log",
            log_text="  1s smoke PASS\n",
            artifacts=None,
            artifact_url=None,
            artifact_attempted=False,
            source_package="rust-coreutils",
            expected_versions=[],
            commit_shas=["f" * 40],
            native=False,
        )
        self.assertIn("pending", entry["labels"])
        self.assertNotIn("passed", entry["labels"])

    def test_header_only_and_fake_summary_do_not_complete(self) -> None:
        data = fixture("xwayland.json")
        spec = {"arch": "amd64", "result": "Waiting", "exitcode": None}
        for text in ("  1s @@@@ summary\n", "  1s not @@@@ summary\n  2s smoke PASS\n"):
            with self.subTest(text=text):
                report = test_report("xwayland", data["sha"], data["ppa_version"], spec)
                report["properties"]["autopkgtest"]["service_metadata"]["matched_results"] = {}
                entry = M.make_autopkgtest(
                    report=report,
                    log_url=report["url"],
                    log_text=text,
                    artifacts={},
                    artifact_url=None,
                    artifact_attempted=False,
                    source_package="xwayland",
                    expected_versions=[data["ppa_version"]],
                    commit_shas=[data["sha"]],
                    native=True,
                )
                self.assertIn("pending", entry["labels"])
                self.assertNotIn("passed", entry["labels"])
                self.assertNotIn("no_tests_defined", entry["labels"])

    def test_pre_summary_failure_cannot_be_hidden_by_partial_summary(self) -> None:
        data = fixture("xwayland.json")
        text = "  1s smoke PASS\n  2s other FAIL\n  3s @@@@ summary\n  3s smoke PASS\n"
        for report in (None, test_report("xwayland", data["sha"], data["ppa_version"], {"arch": "amd64", "result": "Waiting", "exitcode": None})):
            with self.subTest(report=bool(report)):
                entry = M.make_autopkgtest(
                    report=report,
                    log_url="https://autopkgtest.ubuntu.com/results/example/log",
                    log_text=text,
                    artifacts={},
                    artifact_url=None,
                    artifact_attempted=False,
                    source_package="xwayland",
                    expected_versions=[data["ppa_version"]],
                    commit_shas=[data["sha"]],
                    native=bool(report),
                )
                self.assertNotIn("pending", entry["labels"])
                self.assertIn("test_failed", entry["labels"])
                self.assertNotIn("passed", entry["labels"])

    def test_prefixed_summary_enables_no_tests_marker(self) -> None:
        text = "autopkgtest [12:00:00]: @@@@ summary\n  1s * SKIP no tests in this package\n"
        parsed = M.parse_log(text)
        self.assertTrue(parsed["summary_present"])
        self.assertTrue(parsed["no_tests_hint"])
        self.assertEqual(parsed["no_tests_results"], ["SKIP"])
        data = fixture("xwayland.json")
        entry = M.make_autopkgtest(
            report=None,
            log_url="https://autopkgtest.ubuntu.com/results/example/log",
            log_text=text,
            artifacts=None,
            artifact_url=None,
            artifact_attempted=False,
            source_package="xwayland",
            expected_versions=[],
            commit_shas=[data["sha"]],
            native=False,
        )
        self.assertIn("no_tests_defined", entry["labels"])

    def test_pending_preserves_correlated_conflicts(self) -> None:
        data = fixture("xwayland.json")
        spec = {"arch": "amd64", "result": "Waiting", "exitcode": None}
        report = test_report("xwayland", data["sha"], data["ppa_version"], spec)
        report["url"] = "https://autopkgtest.ubuntu.com/results/current/log.gz"
        report["properties"]["autopkgtest"]["service_metadata"]["matched_results"] = {
            "failed": {"url": report["url"], "exitcode": 4},
            "passed": {"url": report["url"], "exitcode": 0},
        }
        entry = M.make_autopkgtest(
            report=report,
            log_url=None,
            log_text=None,
            artifacts=None,
            artifact_url=None,
            artifact_attempted=False,
            source_package="xwayland",
            expected_versions=[data["ppa_version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertIn("pending", entry["labels"])
        self.assertIn("evidence_conflict", entry["labels"])
        self.assertTrue(entry["lp_results_conflict"])

        report["properties"]["autopkgtest"]["status"] = "passed"
        report["properties"]["autopkgtest"]["service_metadata"]["matched_results"] = {
            "failed": {"url": report["url"], "exitcode": None}
        }
        raw_conflict = M.make_autopkgtest(
            report=report,
            log_url=None,
            log_text=None,
            artifacts=None,
            artifact_url=None,
            artifact_attempted=False,
            source_package="xwayland",
            expected_versions=[data["ppa_version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertIn("pending", raw_conflict["labels"])
        self.assertIn("evidence_conflict", raw_conflict["labels"])

        report["properties"]["autopkgtest"]["service_metadata"]["matched_results"] = {
            "passed": {"url": report["url"], "exitcode": 4}
        }
        green_failure = M.make_autopkgtest(
            report=report,
            log_url=None,
            log_text=None,
            artifacts=None,
            artifact_url=None,
            artifact_attempted=False,
            source_package="xwayland",
            expected_versions=[data["ppa_version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertIn("test_failed", green_failure["labels"])
        self.assertIn("evidence_conflict", green_failure["labels"])

    def test_marker_mismatch_and_unknown_state_do_not_use_history(self) -> None:
        data = fixture("xwayland.json")
        report = test_report(
            "xwayland",
            data["sha"],
            data["ppa_version"],
            {"arch": "amd64", "result": "Failed", "exitcode": 0},
        )
        report["url"] = None
        metadata = report["properties"]["autopkgtest"]["service_metadata"]
        metadata["listing_marker"] = "resolute/amd64/x/xwayland/current@/"
        metadata["matched_results"] = {
            "passed": {"url": "https://autopkgtest.ubuntu.com/results/old/log.gz", "exitcode": 0}
        }
        requested, matched, exitcode = M.request_details(report)
        self.assertIsNone(exitcode)
        log_url, _ = M.native_autopkgtest_log_url(report, requested, matched)
        self.assertIn("current@/log.gz", log_url)

        report["properties"]["autopkgtest"]["status"] = "unknown"
        report["result"] = None
        metadata["listing_marker"] = None
        requested, matched, exitcode = M.request_details(report)
        self.assertIsNone(exitcode)
        self.assertIsNone(M.matched_result_for_report(report, matched))

    def test_general_comment_provenance_is_preserved(self) -> None:
        mp = {"web_link": "https://code.launchpad.net/mp/1", "description": None}
        comment = {
            "id": 99,
            "web_link": "https://code.launchpad.net/mp/1/comments/99",
            "owner_link": "https://api.launchpad.net/devel/~reviewer",
            "date_created": "2026-01-01T00:00:00Z",
            "content": "PPA https://launchpad.net/~tester/+archive/ubuntu/check and log https://autopkgtest.ubuntu.com/results/example/log.gz",
        }
        ppas, logs = M.manual_urls(mp, [comment])
        ppa_prov = next(iter(ppas.values()))["provenance"][0]
        log_prov = next(iter(logs.values()))["provenance"][0]
        self.assertEqual(ppa_prov["id"], "comment:99")
        self.assertEqual(log_prov["author"], "reviewer")
        self.assertEqual(log_prov["url"], comment["web_link"])

    def test_rust_manual_ppa_six_passes_skip_and_riscv_build_failure(self) -> None:
        data = fixture("rust.json")
        publication = {
            "self_link": data["ppa_api"] + "/+sourcepub/1",
            "source_package_name": "rust-coreutils",
            "source_package_version": data["version"],
            "status": "Published",
            "pocket": "Release",
            "distro_series_link": "https://api.launchpad.net/devel/ubuntu/tenacious",
        }
        builds = []
        for index, build in enumerate(data["builds"]):
            builds.append(
                {
                    **build,
                    "self_link": f"{data['ppa_api']}/+build/{index}",
                    "web_link": f"{data['ppa_web']}/+build/{index}",
                    "source_package_name": "rust-coreutils",
                    "source_package_version": data["version"],
                    "pocket": "Release",
                    "distro_series_link": "https://api.launchpad.net/devel/ubuntu/tenacious",
                }
            )
        byte_routes = {}
        links = []
        for arch in [*data["pass_arches"], *data["skip_arches"]]:
            url = f"https://autopkgtest.ubuntu.com/results/autopkgtest-tenacious-tester-2175617/tenacious/{arch}/r/rust-coreutils/run%40/log.gz"
            text = log(data["skip_log"] if arch == "i386" else data["pass_log"])
            exitcode = 8 if arch == "i386" else 0
            byte_routes[url] = text
            byte_routes[M.urllib.parse.urljoin(url, "artifacts.tar.gz")] = make_artifacts(
                text, exitcode, f"rust-coreutils\t{data['version']}\n"
            )
            links.append(f"{arch}: {url}")
        client = FakeClient(
            {
                data["ppa_api"]: {"web_link": data["ppa_web"]},
                data["ppa_api"] + "?" + urllib.parse.urlencode({"ws.op": "getPublishedSources", "source_name": "rust-coreutils"}): {"entries": [publication]},
                data["ppa_api"] + "?" + urllib.parse.urlencode({"ws.op": "getBuildRecords", "source_name": "rust-coreutils"}): {"entries": builds},
            },
            byte_routes,
        )
        mp = {"web_link": "https://code.launchpad.net/mp/515986", "description": data["ppa_web"] + "\n" + "\n".join(links)}
        manual = M.process_manual(client, mp, [], "rust-coreutils", ["f" * 40])
        tests = {entry["arch"]: entry for entry in manual["autopkgtests"]}
        self.assertEqual(sum("passed" in entry["labels"] for entry in tests.values()), 6)
        self.assertEqual(tests["i386"]["labels"], ["all_tests_skipped"])
        self.assertNotIn("passed", tests["i386"]["labels"])
        self.assertNotIn("test_failed", tests["i386"]["labels"])
        for entry in tests.values():
            self.assertTrue(entry["ppa_matched"])
            self.assertTrue(entry["actual_version_matched"])
            self.assertTrue(entry["version_ppa_matched"])
            self.assertEqual(entry["commit_binding"]["status"], "unbound")
        ppa = manual["ppas"][0]
        self.assertEqual(ppa["commit_binding"]["status"], "unbound")
        riscv = next(build for build in ppa["binary_builds"] if build["arch"] == "riscv64")
        self.assertEqual(riscv["labels"], ["binary_build_failed"])
        self.assertEqual(riscv["commit_binding"]["status"], "unbound")
        self.assertTrue(riscv["ppa_version_matched"])
        self.assertIsNone(riscv["build_log_url"])
    def test_same_version_different_source_is_not_candidate_evidence(self) -> None:
        data = fixture("rust.json")
        publication = {
            "self_link": data["ppa_api"] + "/+sourcepub/1",
            "source_package_name": "rust-coreutils",
            "source_package_version": data["version"],
            "status": "Published",
            "pocket": "Release",
            "distro_series_link": "https://api.launchpad.net/devel/ubuntu/tenacious",
        }
        log_url = "https://autopkgtest.ubuntu.com/results/autopkgtest-tenacious-tester-2175617/tenacious/amd64/o/other-source/run%40/log.gz"
        text = log(data["pass_log"]).replace("rust-coreutils", "other-source")
        client = FakeClient(
            {
                data["ppa_api"]: {"web_link": data["ppa_web"]},
                data["ppa_api"] + "?" + urllib.parse.urlencode({"ws.op": "getPublishedSources", "source_name": "rust-coreutils"}): {"entries": [publication]},
                data["ppa_api"] + "?" + urllib.parse.urlencode({"ws.op": "getBuildRecords", "source_name": "rust-coreutils"}): {"entries": []},
            },
            {
                log_url: text,
                M.urllib.parse.urljoin(log_url, "artifacts.tar.gz"): make_artifacts(
                    text,
                    0,
                    f"other-source\t{data['version']}\n",
                    actual={"source_package": "other-source", "version": data["version"]},
                ),
            },
        )
        mp = {"web_link": "https://code.launchpad.net/mp/1", "description": data["ppa_web"] + "\n" + log_url}
        entry = M.process_manual(client, mp, [], "rust-coreutils", ["f" * 40])["autopkgtests"][0]
        self.assertTrue(entry["ppa_matched"])
        self.assertTrue(entry["actual_version_matched"])
        self.assertFalse(entry["actual_source_package_matched"])
        self.assertFalse(entry["version_ppa_matched"])
        self.assertIn("passed", entry["labels"], "the unrelated test itself did pass")
        self.assertIn("wrong_source_package", entry["labels"])
        self.assertIn("wrong_or_mixed_version", entry["labels"])
    def test_trigger_and_actual_versions_must_be_coherent(self) -> None:
        data = fixture("rust.json")
        other_version = data["version"] + "1"
        publications = []
        for index, version in enumerate((data["version"], other_version), start=1):
            publications.append(
                {
                    "self_link": data["ppa_api"] + f"/+sourcepub/{index}",
                    "source_package_name": "rust-coreutils",
                    "source_package_version": version,
                    "status": "Published",
                    "pocket": "Release",
                    "distro_series_link": "https://api.launchpad.net/devel/ubuntu/tenacious",
                }
            )
        log_url = "https://autopkgtest.ubuntu.com/results/autopkgtest-tenacious-tester-2175617/tenacious/amd64/r/rust-coreutils/run%40/log.gz"
        text = log(data["pass_log"]).replace(
            "ADT_TEST_TRIGGERS=rust-coreutils/" + data["version"],
            "ADT_TEST_TRIGGERS=rust-coreutils/" + other_version,
        )
        client = FakeClient(
            {
                data["ppa_api"]: {"web_link": data["ppa_web"]},
                data["ppa_api"] + "?" + urllib.parse.urlencode({"ws.op": "getPublishedSources", "source_name": "rust-coreutils"}): {"entries": publications},
                data["ppa_api"] + "?" + urllib.parse.urlencode({"ws.op": "getBuildRecords", "source_name": "rust-coreutils"}): {"entries": []},
            },
            {
                log_url: text,
                M.urllib.parse.urljoin(log_url, "artifacts.tar.gz"): make_artifacts(
                    text, 0, f"rust-coreutils\t{data['version']}\n"
                ),
            },
        )
        mp = {"web_link": "https://code.launchpad.net/mp/1", "description": data["ppa_web"] + "\n" + log_url}
        entry = M.process_manual(client, mp, [], "rust-coreutils", ["f" * 40])["autopkgtests"][0]
        self.assertTrue(entry["actual_version_matched"])
        self.assertTrue(entry["coherent_version_conflict"])
        self.assertFalse(entry["version_ppa_matched"])
        self.assertIn("wrong_or_mixed_version", entry["labels"])

        multi_text = text + f"\nADT_TEST_TRIGGERS=rust-coreutils/{data['version']}\n"
        conflicting = M.make_autopkgtest(
            report=None,
            log_url=log_url,
            log_text=multi_text,
            artifacts=M.parse_artifacts(make_artifacts(multi_text, 0)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="rust-coreutils",
            expected_versions=[data["version"], other_version],
            commit_shas=["f" * 40],
            native=False,
        )
        self.assertTrue(conflicting["coherent_version_conflict"])
        self.assertIn("wrong_or_mixed_version", conflicting["labels"])

    def test_log_and_artifact_identity_conflict_is_preserved(self) -> None:
        data = fixture("rust.json")
        other_version = data["version"] + "1"
        text = log(data["pass_log"]).replace(
            "ADT_TEST_TRIGGERS=rust-coreutils/" + data["version"],
            "ADT_TEST_TRIGGERS=other-source/" + other_version,
        )
        artifact_actual = {"source_package": "other-source", "version": other_version}
        entry = M.make_autopkgtest(
            report=None,
            log_url="https://autopkgtest.ubuntu.com/results/example/log.gz",
            log_text=text,
            artifacts=M.parse_artifacts(make_artifacts(text, 0, actual=artifact_actual)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="other-source",
            expected_versions=[other_version],
            commit_shas=["f" * 40],
            native=False,
        )
        self.assertEqual(entry["actual_testpkg"], artifact_actual)
        self.assertEqual(entry["log_testpkg"]["source_package"], "rust-coreutils")
        self.assertEqual(entry["artifact_testpkg"], artifact_actual)
        self.assertTrue(entry["actual_identity_conflict"])
        self.assertTrue(entry["coherent_version_conflict"])
        self.assertIn("wrong_source_package", entry["labels"])
        self.assertIn("wrong_or_mixed_version", entry["labels"])

    def test_conflicting_log_artifact_and_lp_outcomes_do_not_pass(self) -> None:
        data = fixture("cron_matrix.json")
        spec = next(item for item in data["tests"] if item["arch"] == "amd64")
        report = test_report("cron", data["sha"], data["version"], spec)
        log_text = log("cron_amd64.log")
        artifact_text = log("cron_s390x.log")
        entry = M.make_autopkgtest(
            report=report,
            log_url=report["url"],
            log_text=log_text,
            artifacts=M.parse_artifacts(make_artifacts(artifact_text, 0)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="cron",
            expected_versions=[data["version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertTrue(entry["evidence_result_conflict"])
        self.assertIn("evidence_conflict", entry["labels"])
        self.assertIn("test_failed", entry["labels"])
        self.assertNotIn("passed", entry["labels"])
        self.assertEqual(entry["lp_exitcode"], 4)
        self.assertEqual(entry["artifact_exitcode"], 0)
        self.assertTrue(entry["log_test_outcomes"])
        self.assertTrue(entry["artifact_test_outcomes"])

    def test_raw_lp_failure_cannot_pass_with_zero_exit(self) -> None:
        data = fixture("cron_matrix.json")
        spec = next(item for item in data["tests"] if item["arch"] == "s390x")
        spec = {**spec, "result": "Failed", "exitcode": 0}
        report = test_report("cron", data["sha"], data["version"], spec)
        text = log(spec["log"])
        entry = M.make_autopkgtest(
            report=report,
            log_url=report["url"],
            log_text=text,
            artifacts=M.parse_artifacts(make_artifacts(text, 0)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="cron",
            expected_versions=[data["version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertTrue(entry["evidence_result_conflict"])
        self.assertIn("evidence_conflict", entry["labels"])
        self.assertNotIn("passed", entry["labels"])

        report["result"] = "Succeeded"
        report["properties"]["autopkgtest"]["status"] = "failed"
        report["properties"]["autopkgtest"]["service_metadata"]["matched_results"] = {
            "failed": {"url": report["url"], "exitcode": 0}
        }
        contradictory = M.make_autopkgtest(
            report=report,
            log_url=report["url"],
            log_text=text,
            artifacts=M.parse_artifacts(make_artifacts(text, 0)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="cron",
            expected_versions=[data["version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertTrue(contradictory["evidence_result_conflict"])
        self.assertNotIn("passed", contradictory["labels"])

        report["properties"]["autopkgtest"]["status"] = "passed"
        report["properties"]["autopkgtest"]["service_metadata"]["matched_results"] = {
            "failed": {"url": report["url"], "exitcode": 0},
            "passed": {"url": report["url"], "exitcode": 0},
        }
        conflicting = M.make_autopkgtest(
            report=report,
            log_url=report["url"],
            log_text=text,
            artifacts=M.parse_artifacts(make_artifacts(text, 0)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="cron",
            expected_versions=[data["version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertTrue(conflicting["lp_results_conflict"])
        self.assertTrue(conflicting["evidence_result_conflict"])
        self.assertNotIn("passed", conflicting["labels"])

    def test_green_lp_status_conflicts_with_setup_exit(self) -> None:
        data = fixture("cron_matrix.json")
        spec = next(item for item in data["tests"] if item["arch"] == "s390x")
        spec = {**spec, "result": "Succeeded", "exitcode": 12}
        report = test_report("cron", data["sha"], data["version"], spec)
        entry = M.make_autopkgtest(
            report=report,
            log_url=report["url"],
            log_text=None,
            artifacts={"exitcode": 12},
            artifact_url=None,
            artifact_attempted=True,
            source_package="cron",
            expected_versions=[data["version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertIn("setup_or_network_error", entry["labels"])
        self.assertIn("evidence_conflict", entry["labels"])
        self.assertNotIn("passed", entry["labels"])

    def test_raw_green_and_pending_contradictions_are_conflicts(self) -> None:
        data = fixture("xwayland.json")
        report = test_report(
            "xwayland",
            data["sha"],
            data["ppa_version"],
            {"arch": "amd64", "result": "Succeeded", "exitcode": 8},
        )
        entry = M.make_autopkgtest(
            report=report,
            log_url=None,
            log_text=None,
            artifacts=None,
            artifact_url=None,
            artifact_attempted=False,
            source_package="xwayland",
            expected_versions=[data["ppa_version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertIn("evidence_conflict", entry["labels"])

        report["properties"]["autopkgtest"]["status"] = "pending"
        report["properties"]["autopkgtest"]["service_metadata"]["matched_results"] = {}
        pending_green = M.make_autopkgtest(
            report=report,
            log_url=None,
            log_text=None,
            artifacts=None,
            artifact_url=None,
            artifact_attempted=False,
            source_package="xwayland",
            expected_versions=[data["ppa_version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertIn("pending", pending_green["labels"])
        self.assertIn("evidence_conflict", pending_green["labels"])
        self.assertNotIn("passed", pending_green["labels"])

        report["result"] = "Waiting"
        report["properties"]["autopkgtest"]["status"] = "passed"
        pending_passed = M.make_autopkgtest(
            report=report,
            log_url=None,
            log_text=None,
            artifacts=None,
            artifact_url=None,
            artifact_attempted=False,
            source_package="xwayland",
            expected_versions=[data["ppa_version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertIn("pending", pending_passed["labels"])
        self.assertIn("evidence_conflict", pending_passed["labels"])

        report["properties"]["autopkgtest"]["status"] = "pending"
        report["properties"]["autopkgtest"]["service_metadata"]["matched_results"] = {
            "passed": {"url": report["url"], "exitcode": 0}
        }
        recovered = M.make_autopkgtest(
            report=report,
            log_url=report["url"],
            log_text="  1s smoke PASS\n  2s @@@@ summary\n  2s smoke PASS\n",
            artifacts={"exitcode": 0, "test_outcomes": [{"test": "smoke", "result": "PASS", "detail": ""}]},
            artifact_url=None,
            artifact_attempted=True,
            source_package="xwayland",
            expected_versions=[data["ppa_version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertIn("passed", recovered["labels"])
        self.assertNotIn("evidence_conflict", recovered["labels"])
        self.assertNotIn("pending", recovered["labels"])

    def test_exit8_superficial_pass_is_not_conflict(self) -> None:
        data = fixture("cron_matrix.json")
        spec = next(item for item in data["tests"] if item["arch"] == "s390x")
        spec = {**spec, "result": "Failed", "exitcode": 8}
        report = test_report("cron", data["sha"], data["version"], spec)
        text = "  1s superficial PASS (superficial)\n  2s real-test SKIP unavailable\n  3s @@@@ summary\n  3s superficial PASS (superficial)\n  3s real-test SKIP unavailable\n"
        entry = M.make_autopkgtest(
            report=report,
            log_url=report["url"],
            log_text=text,
            artifacts=M.parse_artifacts(make_artifacts(text, 8)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="cron",
            expected_versions=[data["version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertIn("all_tests_skipped", entry["labels"])
        self.assertNotIn("evidence_conflict", entry["labels"])
        self.assertNotIn("passed", entry["labels"])

    def test_zero_with_skip_is_conflict(self) -> None:
        text = "  1s smoke PASS\n  2s other SKIP unavailable\n  3s @@@@ summary\n  3s smoke PASS\n  3s other SKIP unavailable\n"
        entry = M.make_autopkgtest(
            report=None,
            log_url="https://autopkgtest.ubuntu.com/results/example/log.gz",
            log_text=text,
            artifacts=M.parse_artifacts(make_artifacts(text, 0)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="rust-coreutils",
            expected_versions=[],
            commit_shas=["f" * 40],
            native=False,
        )
        self.assertIn("evidence_conflict", entry["labels"])
        self.assertNotIn("passed", entry["labels"])

    def test_zero_with_no_tests_hint_is_conflict(self) -> None:
        text = "  1s testing package xwayland version 1.0\n  2s * SKIP no tests in this package\n"
        entry = M.make_autopkgtest(
            report=None,
            log_url="https://autopkgtest.ubuntu.com/results/example/log",
            log_text=text,
            artifacts=M.parse_artifacts(make_artifacts(text, 0)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="xwayland",
            expected_versions=[],
            commit_shas=["f" * 40],
            native=False,
        )
        self.assertIn("no_tests_defined", entry["labels"])
        self.assertIn("evidence_conflict", entry["labels"])
        self.assertNotIn("passed", entry["labels"])

    def test_exit_outcome_matrix_conflicts(self) -> None:
        cases = (
            (2, "smoke SKIP unavailable", True),
            (4, "smoke FAIL\nother SKIP unavailable", True),
            (6, "smoke FAIL", True),
            (6, "smoke FAIL\nother SKIP unavailable", False),
            (2, "smoke PASS\nother SKIP unavailable", False),
            (8, "toy PASS (superficial)\nreal-test SKIP unavailable", False),
            (8, "smoke PASS", True),
            (2, "smoke PASS", True),
            (2, "smoke FLAKY", True),
            (2, "smoke PASS\nother FLAKY", False),
            (4, "smoke FLAKY", True),
            (4, "smoke FAIL\nother FLAKY", True),
            (6, "smoke FAIL\nother FLAKY", False),
            (6, "smoke FLAKY\nother SKIP unavailable", True),
            (12, "smoke SKIP unavailable", True),
            (12, "smoke FLAKY", True),
            (14, "smoke PASS", True),
            (14, "smoke PASS\nother FLAKY", False),
            (14, "smoke SKIP unavailable", False),
        )
        for exitcode, outcomes, conflict in cases:
            with self.subTest(exitcode=exitcode, outcomes=outcomes, conflict=conflict):
                text = f"  1s {outcomes}\n  2s @@@@ summary\n  2s {outcomes}\n"
                entry = M.make_autopkgtest(
                    report=None,
                    log_url="https://autopkgtest.ubuntu.com/results/example/log",
                    log_text=text,
                    artifacts=M.parse_artifacts(make_artifacts(text, exitcode)),
                    artifact_url=None,
                    artifact_attempted=False,
                    source_package="rust-coreutils",
                    expected_versions=[],
                    commit_shas=["f" * 40],
                    native=False,
                )
                self.assertEqual("evidence_conflict" in entry["labels"], conflict)

    def test_no_tests_failed_is_not_no_tests_evidence(self) -> None:
        text = "  1s no tests failed\n  2s smoke PASS\n  3s @@@@ summary\n  3s smoke PASS\n"
        entry = M.make_autopkgtest(
            report=None,
            log_url="https://autopkgtest.ubuntu.com/results/example/log",
            log_text=text,
            artifacts=M.parse_artifacts(make_artifacts(text, 0)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="rust-coreutils",
            expected_versions=[],
            commit_shas=["f" * 40],
            native=False,
        )
        self.assertIn("passed", entry["labels"])
        self.assertNotIn("no_tests_defined", entry["labels"])
        self.assertNotIn("evidence_conflict", entry["labels"])

    def test_superficial_pass_is_neutral_not_positive(self) -> None:
        text = "  1s toy PASS (superficial)\n  2s @@@@ summary\n  2s toy PASS (superficial)\n"
        entry = M.make_autopkgtest(
            report=None,
            log_url="https://autopkgtest.ubuntu.com/results/example/log",
            log_text=text,
            artifacts=M.parse_artifacts(make_artifacts(text, 0)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="rust-coreutils",
            expected_versions=[],
            commit_shas=["f" * 40],
            native=False,
        )
        self.assertIn("evidence_conflict", entry["labels"])
        self.assertNotIn("passed", entry["labels"])

    def test_no_tests_phrase_in_test_output_is_not_marker(self) -> None:
        text = "  1s print('no tests defined')\n  2s smoke PASS\n  3s @@@@ summary\n  3s smoke PASS\n"
        entry = M.make_autopkgtest(
            report=None,
            log_url="https://autopkgtest.ubuntu.com/results/example/log",
            log_text=text,
            artifacts=M.parse_artifacts(make_artifacts(text, 0)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="rust-coreutils",
            expected_versions=[],
            commit_shas=["f" * 40],
            native=False,
        )
        self.assertIn("passed", entry["labels"])
        self.assertNotIn("no_tests_defined", entry["labels"])
        self.assertNotIn("evidence_conflict", entry["labels"])

    def test_superficial_outcome_conflict_prevents_pass(self) -> None:
        log_text = "  1s toy PASS\n  2s @@@@ summary\n  2s toy PASS\n"
        artifact_text = "  1s toy PASS (superficial)\n  2s @@@@ summary\n  2s toy PASS (superficial)\n"
        entry = M.make_autopkgtest(
            report=None,
            log_url="https://autopkgtest.ubuntu.com/results/example/log",
            log_text=log_text,
            artifacts=M.parse_artifacts(make_artifacts(artifact_text, 0)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="rust-coreutils",
            expected_versions=[],
            commit_shas=["f" * 40],
            native=False,
        )
        self.assertIn("evidence_conflict", entry["labels"])
        self.assertNotIn("passed", entry["labels"])

    def test_named_skip_phrase_is_not_package_no_tests(self) -> None:
        text = "  1s smoke SKIP no tests in this package\n  2s other PASS\n  3s @@@@ summary\n  3s smoke SKIP no tests in this package\n  3s other PASS\n"
        entry = M.make_autopkgtest(
            report=None,
            log_url="https://autopkgtest.ubuntu.com/results/example/log",
            log_text=text,
            artifacts=M.parse_artifacts(make_artifacts(text, 2)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="rust-coreutils",
            expected_versions=[],
            commit_shas=["f" * 40],
            native=False,
        )
        self.assertIn("passed", entry["labels"])
        self.assertNotIn("no_tests_defined", entry["labels"])
        self.assertNotIn("evidence_conflict", entry["labels"])

    def test_pre_summary_fake_no_tests_marker_is_ignored(self) -> None:
        text = "  1s * SKIP no tests in this package\n  2s real PASS\n  3s @@@@ summary\n  3s real PASS\n"
        entry = M.make_autopkgtest(
            report=None,
            log_url="https://autopkgtest.ubuntu.com/results/example/log",
            log_text=text,
            artifacts={
                "test_outcomes": [{"test": "real", "result": "PASS", "detail": ""}]
            },
            artifact_url=None,
            artifact_attempted=False,
            source_package="rust-coreutils",
            expected_versions=[],
            commit_shas=["f" * 40],
            native=False,
        )
        self.assertIn("passed", entry["labels"])
        self.assertNotIn("no_tests_defined", entry["labels"])
        self.assertNotIn("evidence_conflict", entry["labels"])

    def test_exit8_with_failure_outcome_is_conflict(self) -> None:
        data = fixture("cron_matrix.json")
        text = log("cron_amd64.log")
        entry = M.make_autopkgtest(
            report=None,
            log_url="https://autopkgtest.ubuntu.com/results/example/log.gz",
            log_text=text,
            artifacts=M.parse_artifacts(make_artifacts(text, 8)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="cron",
            expected_versions=[data["version"]],
            commit_shas=[data["sha"]],
            native=False,
        )
        self.assertIn("test_failed", entry["labels"])
        self.assertIn("evidence_conflict", entry["labels"])

    def test_raw_green_without_exit_code_conflicts_with_no_tests(self) -> None:
        data = fixture("xwayland.json")
        report = test_report(
            "xwayland",
            data["sha"],
            data["ppa_version"],
            {"arch": "amd64", "result": "Succeeded", "exitcode": None},
        )
        report["properties"]["autopkgtest"]["service_metadata"]["matched_results"] = {}
        entry = M.make_autopkgtest(
            report=report,
            log_url=report["url"],
            log_text="  1s * SKIP no tests in this package\n",
            artifacts={"test_outcomes": [{"test": "*", "result": "SKIP", "detail": "no tests in this package"}]},
            artifact_url=None,
            artifact_attempted=False,
            source_package="xwayland",
            expected_versions=[data["ppa_version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertIn("no_tests_defined", entry["labels"])
        self.assertIn("evidence_conflict", entry["labels"])
        self.assertNotIn("passed", entry["labels"])

    def test_no_tests_marker_requires_skip(self) -> None:
        text = "  1s * PASS no tests in this package\n  2s @@@@ summary\n  2s * PASS no tests in this package\n"
        entry = M.make_autopkgtest(
            report=None,
            log_url="https://autopkgtest.ubuntu.com/results/example/log",
            log_text=text,
            artifacts=M.parse_artifacts(make_artifacts(text, 8)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="xwayland",
            expected_versions=[],
            commit_shas=["f" * 40],
            native=False,
        )
        self.assertIn("no_tests_defined", entry["labels"])
        self.assertIn("no_tests_defined", entry["labels"])
        self.assertIn("evidence_conflict", entry["labels"])

        log_only = "  1s * PASS no tests in this package\n"
        outside_summary = M.make_autopkgtest(
            report=None,
            log_url="https://autopkgtest.ubuntu.com/results/example/log",
            log_text=log_only,
            artifacts=M.parse_artifacts(make_artifacts(log_only, 8)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="xwayland",
            expected_versions=[],
            commit_shas=["f" * 40],
            native=False,
        )
        self.assertIn("no_tests_defined", outside_summary["labels"])
        self.assertIn("evidence_conflict", outside_summary["labels"])

    def test_raw_green_without_positive_outcome_is_conflict(self) -> None:
        data = fixture("xwayland.json")
        report = test_report(
            "xwayland",
            data["sha"],
            data["ppa_version"],
            {"arch": "amd64", "result": "Succeeded", "exitcode": None},
        )
        report["properties"]["autopkgtest"]["service_metadata"]["matched_results"] = {}
        entry = M.make_autopkgtest(
            report=report,
            log_url=report["url"],
            log_text="  1s one SKIP unavailable\n  2s other FLAKY\n",
            artifacts={
                "test_outcomes": [
                    {"test": "one", "result": "SKIP", "detail": "unavailable"},
                    {"test": "other", "result": "FLAKY", "detail": ""},
                ]
            },
            artifact_url=None,
            artifact_attempted=False,
            source_package="xwayland",
            expected_versions=[data["ppa_version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertIn("evidence_conflict", entry["labels"])
        self.assertNotIn("passed", entry["labels"])

        superficial = M.make_autopkgtest(
            report=report,
            log_url=report["url"],
            log_text="  1s toy PASS (superficial)\n",
            artifacts={"test_outcomes": [{"test": "toy", "result": "PASS", "detail": "(superficial)"}]},
            artifact_url=None,
            artifact_attempted=False,
            source_package="xwayland",
            expected_versions=[data["ppa_version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertIn("evidence_conflict", superficial["labels"])
        self.assertNotIn("passed", superficial["labels"])

    def test_artifact_no_tests_conflicts_with_log_pass(self) -> None:
        text = "  1s smoke PASS\n  2s @@@@ summary\n  2s smoke PASS\n"
        entry = M.make_autopkgtest(
            report=None,
            log_url="https://autopkgtest.ubuntu.com/results/example/log",
            log_text=text,
            artifacts={
                "test_outcomes": [
                    {"test": "*", "result": "SKIP", "detail": "no tests in this package"}
                ]
            },
            artifact_url=None,
            artifact_attempted=True,
            source_package="rust-coreutils",
            expected_versions=[],
            commit_shas=["f" * 40],
            native=False,
        )
        self.assertIn("no_tests_defined", entry["labels"])
        self.assertIn("evidence_conflict", entry["labels"])
        self.assertNotIn("passed", entry["labels"])

    def test_no_tests_conflicts_with_named_skip_or_fail(self) -> None:
        for outcome in ("smoke SKIP unavailable", "smoke FAIL"):
            with self.subTest(outcome=outcome):
                text = f"  1s {outcome}\n  2s @@@@ summary\n  2s {outcome}\n"
                entry = M.make_autopkgtest(
                    report=None,
                    log_url="https://autopkgtest.ubuntu.com/results/example/log",
                    log_text=text,
                    artifacts={
                        "test_outcomes": [
                            {"test": "*", "result": "SKIP", "detail": "no tests in this package"}
                        ]
                    },
                    artifact_url=None,
                    artifact_attempted=True,
                    source_package="rust-coreutils",
                    expected_versions=[],
                    commit_shas=["f" * 40],
                    native=False,
                )
                self.assertIn("no_tests_defined", entry["labels"])
                self.assertIn("evidence_conflict", entry["labels"])
                self.assertNotIn("all_tests_skipped", entry["labels"])

    def test_marker_only_artifact_completes_without_pending(self) -> None:
        data = fixture("xwayland.json")
        report = test_report("xwayland", data["sha"], data["ppa_version"], {"arch": "amd64", "result": "Waiting", "exitcode": None})
        entry = M.make_autopkgtest(
            report=report,
            log_url=None,
            log_text=None,
            artifacts={
                "test_outcomes": [
                    {"test": "*", "result": "SKIP", "detail": "no tests in this package"}
                ]
            },
            artifact_url="https://autopkgtest.ubuntu.com/results/example/artifacts.tar.gz",
            artifact_attempted=True,
            source_package="xwayland",
            expected_versions=[data["ppa_version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertIn("no_tests_defined", entry["labels"])
        self.assertNotIn("pending", entry["labels"])
        self.assertNotIn("passed", entry["labels"])

    def test_failure_exit_with_green_summary_is_conflict(self) -> None:
        data = fixture("cron_matrix.json")
        spec = next(item for item in data["tests"] if item["arch"] == "s390x")
        spec = {**spec, "result": "Failed", "exitcode": 4}
        report = test_report("cron", data["sha"], data["version"], spec)
        text = log(spec["log"])
        entry = M.make_autopkgtest(
            report=report,
            log_url=report["url"],
            log_text=text,
            artifacts=M.parse_artifacts(make_artifacts(text, 4)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="cron",
            expected_versions=[data["version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertTrue(entry["evidence_result_conflict"])
        self.assertIn("evidence_conflict", entry["labels"])
        self.assertIn("test_failed", entry["labels"])
        self.assertNotIn("passed", entry["labels"])

        text = log("cron_amd64.log")
        manual = M.make_autopkgtest(
            report=None,
            log_url="https://autopkgtest.ubuntu.com/results/example/log.gz",
            log_text=text,
            artifacts=M.parse_artifacts(make_artifacts(text, 0)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="cron",
            expected_versions=[data["version"]],
            commit_shas=[data["sha"]],
            native=False,
        )
        self.assertTrue(manual["evidence_result_conflict"])
        self.assertIn("evidence_conflict", manual["labels"])

        skip_text = log("rust_i386_skip.log")
        report = test_report(
            "rust-coreutils",
            "f" * 40,
            "0",
            {"arch": "i386", "result": "Failed", "exitcode": 4},
        )
        skips = M.make_autopkgtest(
            report=report,
            log_url=report["url"],
            log_text=skip_text,
            artifacts=M.parse_artifacts(make_artifacts(skip_text, 0)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="rust-coreutils",
            expected_versions=[],
            commit_shas=["f" * 40],
            native=False,
        )
        self.assertIn("all_tests_skipped", skips["labels"])
        self.assertIn("test_failed", skips["labels"])
        self.assertIn("evidence_conflict", skips["labels"])

        zero_skips = M.make_autopkgtest(
            report=None,
            log_url="https://autopkgtest.ubuntu.com/results/example/log.gz",
            log_text=skip_text,
            artifacts=M.parse_artifacts(make_artifacts(skip_text, 0)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="rust-coreutils",
            expected_versions=[],
            commit_shas=["f" * 40],
            native=False,
        )
        self.assertIn("all_tests_skipped", zero_skips["labels"])
        self.assertIn("evidence_conflict", zero_skips["labels"])
        self.assertNotIn("passed", zero_skips["labels"])

    def test_raw_build_failure_overrides_api_success(self) -> None:
        record = M.build_record(
            {"result": "Failed", "result_summary": "post-build failure"},
            {"buildstate": "Successfully built"},
            "source",
        )
        self.assertIn("source_build_failed", record["labels"])
        self.assertIn("evidence_conflict", record["labels"])
        self.assertNotIn("source_build_succeeded", record["labels"])

        reverse = M.build_record(
            {"result": "Succeeded", "result_summary": None},
            {"buildstate": "Failed"},
            "source",
        )
        self.assertIn("source_build_failed", reverse["labels"])
        self.assertIn("evidence_conflict", reverse["labels"])
        self.assertNotIn("source_build_succeeded", reverse["labels"])

        upload = M.build_record(
            {"result": "Succeeded", "result_summary": None},
            {"buildstate": "Failed to upload"},
            "source",
        )
        self.assertIn("source_upload_failed", upload["labels"])
        self.assertIn("evidence_conflict", upload["labels"])
        self.assertNotIn("source_build_succeeded", upload["labels"])

        active = M.build_record(
            {"result": "Succeeded", "result_summary": None},
            {"buildstate": "Currently building"},
            "source",
        )
        self.assertIn("pending", active["labels"])
        self.assertIn("evidence_conflict", active["labels"])
        self.assertNotIn("source_build_succeeded", active["labels"])

        raw_waiting = M.build_record(
            {"result": "Waiting", "result_summary": None},
            {"buildstate": "Successfully built"},
            "source",
        )
        self.assertIn("pending", raw_waiting["labels"])
        self.assertIn("evidence_conflict", raw_waiting["labels"])
        self.assertNotIn("source_build_succeeded", raw_waiting["labels"])

        active_failure = M.build_record(
            {"result": "Failed", "result_summary": None},
            {"buildstate": "Currently building"},
            "source",
        )
        self.assertIn("pending", active_failure["labels"])
        self.assertIn("evidence_conflict", active_failure["labels"])
        self.assertIn("source_build_failed", active_failure["labels"])

        cancelling = M.build_record(
            {"result": "Succeeded", "result_summary": None},
            {"buildstate": "Cancelling build"},
            "source",
        )
        self.assertIn("pending", cancelling["labels"])
        self.assertIn("evidence_conflict", cancelling["labels"])
        self.assertNotIn("source_build_succeeded", cancelling["labels"])

        waiting_cancelled = M.build_record(
            {"result": "Waiting", "result_summary": None},
            {"buildstate": "Cancelled build"},
            "source",
        )
        self.assertIn("pending", waiting_cancelled["labels"])
        self.assertIn("evidence_conflict", waiting_cancelled["labels"])
        self.assertIn("build_cancelled", waiting_cancelled["labels"])

        transition = M.build_record(
            {"result": "Waiting", "result_summary": "Cancelling build"},
            {"buildstate": "Cancelled build"},
            "source",
        )
        self.assertIn("pending", transition["labels"])
        self.assertIn("build_cancelled", transition["labels"])
        self.assertIn("evidence_conflict", transition["labels"])

        blocked = M.build_record(
            {"result": "Failed", "result_summary": None},
            {"buildstate": "Dependency wait"},
            "binary",
        )
        self.assertEqual(blocked["labels"], ["build_blocked"])

    def test_unverified_ppa_does_not_borrow_native_version_match(self) -> None:
        data = fixture("rust.json")
        log_url = "https://autopkgtest.ubuntu.com/results/autopkgtest-tenacious-tester-2175617/tenacious/amd64/r/rust-coreutils/run%40/log.gz"
        text = log(data["pass_log"])
        client = FakeClient(
            {
                data["ppa_api"]: {"web_link": data["ppa_web"]},
                data["ppa_api"] + "?" + urllib.parse.urlencode({"ws.op": "getPublishedSources", "source_name": "rust-coreutils"}): M.FetchError("publications unavailable"),
                data["ppa_api"] + "?" + urllib.parse.urlencode({"ws.op": "getBuildRecords", "source_name": "rust-coreutils"}): {"entries": []},
            },
            {
                log_url: text,
                M.urllib.parse.urljoin(log_url, "artifacts.tar.gz"): make_artifacts(
                    text, 0, f"rust-coreutils\t{data['version']}\n"
                ),
            },
        )
        mp = {"web_link": "https://code.launchpad.net/mp/1", "description": data["ppa_web"] + "\n" + log_url}
        entry = M.process_manual(
            client, mp, [], "rust-coreutils", ["f" * 40], candidate_versions=[data["version"]]
        )["autopkgtests"][0]
        self.assertTrue(entry["ppa_matched"])
        self.assertIsNone(entry["actual_version_matched"])
        self.assertFalse(entry["version_ppa_matched"])
        self.assertEqual(entry["expected_source_versions"], [])
        self.assertIn("passed", entry["labels"])

        del client.byte_routes[log_url]
        unreadable = M.process_manual(
            client, mp, [], "rust-coreutils", ["f" * 40], candidate_versions=[data["version"]]
        )["autopkgtests"][0]
        self.assertIsNone(unreadable["ppa"])
        self.assertIsNone(unreadable["ppa_matched"])
        self.assertIsNone(unreadable["actual_version_matched"])
        self.assertFalse(unreadable["version_ppa_matched"])
        client.byte_routes[log_url] = text

        incomplete = M.process_manual(
            client,
            mp,
            [],
            "rust-coreutils",
            ["f" * 40],
            candidate_versions=[data["version"]],
            comments_complete=False,
        )
        self.assertFalse(incomplete["complete"])
        unresolved = incomplete["autopkgtests"][0]
        self.assertFalse(unresolved["discovery_complete"])
        self.assertFalse(unresolved["expected_source_versions_complete"])
        self.assertIsNone(unresolved["ppa"])
        self.assertIsNone(unresolved["ppa_matched"])
        self.assertIsNone(unresolved["actual_version_matched"])
        self.assertNotIn("wrong_or_mixed_version", unresolved["labels"])

    def test_partial_ppa_publications_leave_version_match_unknown(self) -> None:
        data = fixture("rust.json")
        publication = {
            "self_link": data["ppa_api"] + "/+sourcepub/1",
            "source_package_name": "rust-coreutils",
            "source_package_version": data["version"],
            "status": "Published",
            "pocket": "Release",
            "distro_series_link": "https://api.launchpad.net/devel/ubuntu/tenacious",
        }
        first_page = data["ppa_api"] + "?" + urllib.parse.urlencode({"ws.op": "getPublishedSources", "source_name": "rust-coreutils"})
        second_page = data["ppa_api"] + "?page=2"
        log_url = "https://autopkgtest.ubuntu.com/results/autopkgtest-tenacious-tester-2175617/tenacious/amd64/r/rust-coreutils/run%40/log.gz"
        tested_version = data["version"] + "1"
        text = log(data["pass_log"]).replace(data["version"], tested_version)
        client = FakeClient(
            {
                data["ppa_api"]: {"web_link": data["ppa_web"]},
                first_page: {"entries": [publication], "next_collection_link": second_page},
                second_page: M.FetchError("second publication page unavailable"),
                data["ppa_api"] + "?" + urllib.parse.urlencode({"ws.op": "getBuildRecords", "source_name": "rust-coreutils"}): {
                    "entries": [
                        {
                            "self_link": data["ppa_api"] + "/+build/2",
                            "arch_tag": "amd64",
                            "buildstate": "Successfully built",
                            "source_package_version": tested_version,
                            "distro_series_link": "https://api.launchpad.net/devel/ubuntu/tenacious",
                            "pocket": "Release",
                        }
                    ]
                },
            },
            {
                log_url: text,
                M.urllib.parse.urljoin(log_url, "artifacts.tar.gz"): make_artifacts(
                    text,
                    0,
                    f"rust-coreutils\t{tested_version}\n",
                    actual={"source_package": "rust-coreutils", "version": tested_version},
                ),
            },
        )
        mp = {"web_link": "https://code.launchpad.net/mp/1", "description": data["ppa_web"] + "\n" + log_url}
        manual = M.process_manual(client, mp, [], "rust-coreutils", ["f" * 40])
        entry = manual["autopkgtests"][0]
        self.assertIsNone(entry["actual_version_matched"])
        self.assertFalse(entry["expected_source_versions_complete"])
        self.assertFalse(entry["version_ppa_matched"])
        self.assertNotIn("wrong_or_mixed_version", entry["labels"])
        self.assertIsNone(manual["ppas"][0]["binary_builds"][0]["ppa_version_matched"])
        self.assertTrue(any(error["stage"] == "source_publications" for error in client.errors))
    def test_multiple_matching_ppas_leave_association_unknown(self) -> None:
        data = fixture("rust.json")
        other_api = data["ppa_api"].replace("2175617", "second")
        other_web = data["ppa_web"].replace("2175617", "second")
        tested_version = data["version"] + "1"
        publications = []
        for api, version in ((data["ppa_api"], data["version"]), (other_api, tested_version)):
            publications.append(
                {
                    "self_link": api + "/+sourcepub/1",
                    "source_package_name": "rust-coreutils",
                    "source_package_version": version,
                    "status": "Published",
                    "pocket": "Release",
                    "distro_series_link": "https://api.launchpad.net/devel/ubuntu/tenacious",
                }
            )
        log_url = "https://autopkgtest.ubuntu.com/results/autopkgtest-tenacious-tester-2175617/tenacious/amd64/r/rust-coreutils/run%40/log.gz"
        text = log(data["pass_log"]).replace(data["version"], tested_version)
        text += "\n--add-apt-source=ppa:tester/second\n"
        routes = {}
        for api, web, pub in (
            (data["ppa_api"], data["ppa_web"], publications[0]),
            (other_api, other_web, publications[1]),
        ):
            routes[api] = {"web_link": web}
            routes[api + "?" + urllib.parse.urlencode({"ws.op": "getPublishedSources", "source_name": "rust-coreutils"})] = {"entries": [pub]}
            routes[api + "?" + urllib.parse.urlencode({"ws.op": "getBuildRecords", "source_name": "rust-coreutils"})] = {"entries": []}
        client = FakeClient(
            routes,
            {
                log_url: text,
                M.urllib.parse.urljoin(log_url, "artifacts.tar.gz"): make_artifacts(
                    text,
                    0,
                    f"rust-coreutils\t{tested_version}\n",
                    actual={"source_package": "rust-coreutils", "version": tested_version},
                ),
            },
        )
        mp = {"web_link": "https://code.launchpad.net/mp/1", "description": data["ppa_web"] + "\n" + other_web + "\n" + log_url}
        entry = M.process_manual(client, mp, [], "rust-coreutils", ["f" * 40])["autopkgtests"][0]
        self.assertTrue(entry["association_ambiguous"])
        self.assertIsNone(entry["ppa"])
        self.assertIsNone(entry["ppa_matched"])
        self.assertIsNone(entry["actual_version_matched"])
        self.assertFalse(entry["version_ppa_matched"])
        self.assertNotIn("wrong_or_mixed_version", entry["labels"])

        one_discovered = {
            "web_link": "https://code.launchpad.net/mp/1",
            "description": data["ppa_web"] + "\n" + log_url,
        }
        ambiguous = M.process_manual(client, one_discovered, [], "rust-coreutils", ["f" * 40])["autopkgtests"][0]
        self.assertTrue(ambiguous["association_ambiguous"])
        self.assertIsNone(ambiguous["ppa"])
        self.assertIsNone(ambiguous["ppa_matched"])
        self.assertFalse(ambiguous["version_ppa_matched"])

        unresolved_url = "https://autopkgtest.ubuntu.com/results/autopkgtest-tenacious-tester-2175617/tenacious/amd64/r/rust-coreutils/unresolved%40/log.gz"
        unresolved_text = log(data["pass_log"]).replace(data["version"], tested_version)
        unresolved_text = unresolved_text.replace("ppa:tester/2175617", "ppa:tester/second")
        client.byte_routes[unresolved_url] = unresolved_text
        client.byte_routes[M.urllib.parse.urljoin(unresolved_url, "artifacts.tar.gz")] = make_artifacts(
            unresolved_text,
            0,
            f"rust-coreutils\t{tested_version}\n",
            actual={"source_package": "rust-coreutils", "version": tested_version},
        )
        unresolved_mp = {
            "web_link": "https://code.launchpad.net/mp/1",
            "description": data["ppa_web"] + "\n" + unresolved_url,
        }
        unresolved = M.process_manual(client, unresolved_mp, [], "rust-coreutils", ["f" * 40])["autopkgtests"][0]
        self.assertIsNone(unresolved["ppa"])
        self.assertIsNone(unresolved["ppa_matched"])
        self.assertIsNone(unresolved["actual_version_matched"])
        self.assertFalse(unresolved["version_ppa_matched"])
        self.assertNotIn("wrong_or_mixed_version", unresolved["labels"])


class CollectionTests(unittest.TestCase):
    def test_open_vm_tools_source_current_target_stale_and_recheck(self) -> None:
        data = fixture("open_vm_tools.json")
        source_repo = "https://api.launchpad.net/devel/~tester/ubuntu/+source/open-vm-tools/+git/open-vm-tools"
        target_repo = "https://api.launchpad.net/devel/~git-ubuntu-import/ubuntu/+source/open-vm-tools/+git/open-vm-tools"
        mp_api = source_repo + "/+merge/515987"
        preview_api = mp_api + "/+preview-diff/1"
        source_ref = source_repo + "?" + urllib.parse.urlencode({"ws.op": "getRefByPath", "path": "refs/heads/fix"})
        target_ref = target_repo + "?" + urllib.parse.urlencode({"ws.op": "getRefByPath", "path": "refs/heads/ubuntu/devel"})
        reports_url = source_repo + "?" + urllib.parse.urlencode({"ws.op": "getStatusReports", "commit_sha1": data["source_sha"]})
        client = FakeClient(
            {
                mp_api: {
                    "self_link": mp_api,
                    "web_link": "https://code.launchpad.net/~tester/ubuntu/+source/open-vm-tools/+git/open-vm-tools/+merge/515987",
                    "queue_status": "Needs review",
                    "source_git_repository_link": source_repo,
                    "source_git_path": "refs/heads/fix",
                    "target_git_repository_link": target_repo,
                    "target_git_path": "refs/heads/ubuntu/devel",
                    "preview_diff_link": preview_api,
                    "all_comments_collection_link": mp_api + "/all_comments",
                    "description": None,
                },
                preview_api: {
                    "self_link": preview_api,
                    "source_revision_id": data["source_sha"],
                    "target_revision_id": data["old_target_sha"],
                    "stale": True,
                },
                source_ref: {"commit_sha1": data["source_sha"]},
                target_ref: {"commit_sha1": data["target_sha"]},
                mp_api + "/all_comments": {"entries": []},
                reports_url: {"entries": []},
            }
        )
        report = M.collect(mp_api, client, observed_at="2026-12-21T00:00:00Z")
        self.assertEqual(report["observed_at"], "2026-12-21T00:00:00Z")
        self.assertEqual(report["native_labels"], ["not_reported"])
        self.assertEqual(report["revisions"]["source"]["preview_current_initial"], True)
        self.assertEqual(report["revisions"]["source"]["labels"], [])
        self.assertEqual(report["revisions"]["target"]["preview_current_initial"], False)
        self.assertEqual(report["revisions"]["target"]["labels"], ["stale"])
        self.assertEqual(client.calls.count(source_ref), 2, "source head must be re-resolved")
        self.assertEqual(client.calls.count(target_ref), 2, "target head must be re-resolved")
        self.assertEqual(report["collection_errors"], [])

        client.json_routes[reports_url] = {
            "entries": [
                {
                    "group_name": "package-validation",
                    "commit_sha1": data["source_sha"],
                    "properties": {},
                }
            ]
        }
        unusable = M.collect(mp_api, client, observed_at="2026-12-21T00:00:00Z")
        self.assertEqual(unusable["native_labels"], ["validation_unavailable"])
        self.assertNotIn("not_reported", unusable["native_labels"])

        second_status_page = reports_url + "&page=2"
        client.json_routes[reports_url] = {
            "entries": [],
            "next_collection_link": second_status_page,
        }
        client.json_routes[second_status_page] = M.FetchError("status page unavailable")
        incomplete = M.collect(mp_api, client, observed_at="2026-12-21T00:00:00Z")
        self.assertEqual(incomplete["native_labels"], ["validation_unavailable"])
        self.assertFalse(incomplete["native_reports_complete"])
        incomplete_text = io.StringIO()
        with redirect_stdout(incomplete_text):
            M.print_text(incomplete)
        self.assertIn("native status collection incomplete", incomplete_text.getvalue())
        self.assertNotIn("no current-head package-validation reports", incomplete_text.getvalue())
        client.json_routes[reports_url] = {"entries": []}

        json.dumps(report)
        rendered = io.StringIO()
        with redirect_stdout(rendered):
            M.print_text(report)
        self.assertIn("Candidate:", rendered.getvalue())
        self.assertIn("no current-head package-validation reports", rendered.getvalue())
        self.assertIn("Collection errors", rendered.getvalue())

        client.json_routes[preview_api] = M.FetchError("preview unavailable")
        client.errors.clear()
        unavailable = M.collect(mp_api, client, observed_at="2026-12-21T00:00:00Z")
        self.assertEqual(unavailable["revisions"]["preview_labels"], ["preview_unavailable"])
        unavailable_rendered = io.StringIO()
        with redirect_stdout(unavailable_rendered):
            M.print_text(unavailable)
        preview_line = next(line for line in unavailable_rendered.getvalue().splitlines() if line.startswith("Preview:"))
        self.assertIn("preview_unavailable", preview_line)
        self.assertNotIn("[current]", preview_line)

        client.json_routes[preview_api] = {
            "self_link": preview_api,
            "source_revision_id": data["source_sha"],
            "target_revision_id": data["old_target_sha"],
            "stale": False,
        }
        client.json_routes[target_ref] = {"commit_sha1": data["old_target_sha"]}
        client.json_routes[source_ref] = M.FetchError("source ref unavailable")
        unknown = M.collect(mp_api, client, observed_at="2026-12-21T00:00:00Z")
        self.assertEqual(unknown["revisions"]["preview_labels"], ["preview_unavailable"])
        self.assertEqual(unknown["revisions"]["source"]["labels"], ["preview_unavailable"])

        final_results = iter([{"commit_sha1": data["source_sha"]}, M.FetchError("final source ref unavailable")])
        client.json_routes[source_ref] = lambda: next(final_results)
        client.json_routes[preview_api]["source_revision_id"] = "c" * 40
        final_unknown = M.collect(mp_api, client, observed_at="2026-12-21T00:00:00Z")
        self.assertEqual(final_unknown["revisions"]["preview_labels"], ["stale", "preview_unavailable"])
        self.assertEqual(final_unknown["revisions"]["source"]["labels"], ["stale", "preview_unavailable"])

        client.json_routes[preview_api]["source_revision_id"] = data["source_sha"]
        final_only_results = iter([M.FetchError("initial source ref unavailable"), {"commit_sha1": "d" * 40}])
        client.json_routes[source_ref] = lambda: next(final_only_results)
        final_only = M.collect(mp_api, client, observed_at="2026-12-21T00:00:00Z")
        self.assertEqual(final_only["revisions"]["preview_labels"], ["stale", "preview_unavailable"])
        self.assertEqual(final_only["revisions"]["source"]["labels"], ["stale", "preview_unavailable"])

        moved_results = iter([{"commit_sha1": data["source_sha"]}, {"commit_sha1": "b" * 40}])
        client.json_routes[source_ref] = lambda: next(moved_results)
        moved = M.collect(mp_api, client, observed_at="2026-12-21T00:00:00Z")
        self.assertEqual(moved["revisions"]["preview_labels"], ["stale"])
        self.assertEqual(moved["revisions"]["source"]["labels"], ["stale"])
        self.assertEqual(moved["native_labels"], ["stale", "validation_unavailable"])
        moved_text = io.StringIO()
        with redirect_stdout(moved_text):
            M.print_text(moved)
        self.assertIn("source head changed", moved_text.getvalue())
        self.assertNotIn("no current-head package-validation reports", moved_text.getvalue())

    def test_http_429_retries_once(self) -> None:
        calls = []

        class Response:
            def __init__(self, data):
                self.data = data

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return None

            def read(self, _limit):
                return self.data

        def opener(request, timeout):
            calls.append(request.full_url)
            if len(calls) == 1:
                raise urllib.error.HTTPError(
                    request.full_url, 429, "rate limited", {"Retry-After": "0"}, None
                )
            return Response(b"ok")

        client = M.Client(opener=opener)
        client.sleep = lambda _: None
        self.assertEqual(client.get_bytes("https://api.launchpad.net/devel/test"), b"ok")
        self.assertEqual(len(calls), 2)

    def test_pagination(self) -> None:
        client = FakeClient(
            {
                "https://api.launchpad.net/devel/page/1": {"entries": [{"id": 1}], "next_collection_link": "https://api.launchpad.net/devel/page/2"},
                "https://api.launchpad.net/devel/page/2": {"entries": [{"id": 2}], "next_collection_link": None},
            }
        )
        self.assertEqual(client.collection("https://api.launchpad.net/devel/page/1", "test"), [{"id": 1}, {"id": 2}])

    def test_exact_page_limit_is_complete(self) -> None:
        routes = {}
        for page in range(1, M.MAX_PAGES + 1):
            url = f"https://api.launchpad.net/devel/page/{page}"
            routes[url] = {
                "entries": [{"id": page}],
                "next_collection_link": (
                    f"https://api.launchpad.net/devel/page/{page + 1}"
                    if page < M.MAX_PAGES
                    else None
                ),
            }
        client = FakeClient(routes)
        result = client.collection("https://api.launchpad.net/devel/page/1", "test")
        self.assertTrue(result.complete)
        self.assertEqual(len(result), M.MAX_PAGES)
        self.assertEqual(client.errors, [])

    def test_helper_errors_are_not_candidate_test_failures(self) -> None:
        client = FakeClient()
        url = "https://autopkgtest.ubuntu.com/results/example/log.gz"
        text = client.optional_text(url, "helper_log")
        raw = client.optional_bytes("https://autopkgtest.ubuntu.com/results/example/artifacts.tar.gz", "helper_artifacts")
        self.assertIsNone(text)
        self.assertIsNone(raw)
        self.assertEqual([e["kind"] for e in client.errors], ["helper_fetch", "helper_fetch"])
        data = fixture("cron_matrix.json")
        spec = {"arch": "amd64", "result": "Failed", "exitcode": 4}
        entry = M.make_autopkgtest(
            report=test_report("cron", data["sha"], data["version"], spec),
            log_url=url,
            log_text=text,
            artifacts=None,
            artifact_url="https://autopkgtest.ubuntu.com/results/example/artifacts.tar.gz",
            artifact_attempted=True,
            source_package="cron",
            expected_versions=[data["version"]],
            commit_shas=[data["sha"]],
            native=True,
        )
        self.assertIn("test_failed", entry["labels"], "raw exit 4 remains evidence")
        self.assertIn("artifact_unavailable", entry["labels"])
        self.assertIn("version_unknown", entry["labels"])
        self.assertNotIn("setup_or_network_error", entry["labels"])


class DefensiveParsingTests(unittest.TestCase):
    def test_malformed_artifact_exitcode_is_visible_and_not_a_pass(self) -> None:
        data = fixture("rust.json")
        text = log(data["pass_log"])
        entry = M.make_autopkgtest(
            report=None,
            log_url="https://autopkgtest.ubuntu.com/results/example/log.gz",
            log_text=text,
            artifacts=M.parse_artifacts(make_artifacts(text, "not-an-integer")),
            artifact_url=None,
            artifact_attempted=True,
            source_package="rust-coreutils",
            expected_versions=[data["version"]],
            commit_shas=["f" * 40],
            native=False,
        )
        self.assertEqual(entry["exitcode_error"], "non-integer artifact exitcode")
        self.assertIn("artifact_unavailable", entry["labels"])
        self.assertNotIn("passed", entry["labels"])
        rendered = io.StringIO()
        with redirect_stdout(rendered):
            M.print_test(entry)
        self.assertIn("artifact exitcode error", rendered.getvalue())

    def test_corrupt_deflate_is_a_fetch_error(self) -> None:
        raw = bytearray(gzip.compress(b"hello"))
        raw[10] ^= 0xFF
        with self.assertRaises(M.FetchError):
            M.decode_download(bytes(raw))

    def test_corrupt_gzip_magic_is_rejected_but_plaintext_is_allowed(self) -> None:
        url = "https://autopkgtest.ubuntu.com/results/example/log.gz"
        client = FakeClient(byte_routes={url: b"\x00\x8b\x00corrupt\x00"})
        self.assertIsNone(client.optional_text(url, "corrupt_magic"))
        self.assertEqual(client.errors[0]["kind"], "helper_fetch")

        plain = FakeClient(byte_routes={url: b"autopkgtest smoke PASS\n"})
        self.assertEqual(plain.optional_text(url, "plain"), "autopkgtest smoke PASS\n")
        self.assertEqual(plain.errors, [])

    def test_corrupt_plain_log_is_rejected(self) -> None:
        url = "https://autopkgtest.ubuntu.com/results/example/log"
        client = FakeClient(byte_routes={url: b"\x00corrupt\x00"})
        self.assertIsNone(client.optional_text(url, "corrupt_log"))
        self.assertEqual(client.errors[0]["kind"], "helper_fetch")

    def test_nested_gzip_returns_text(self) -> None:
        url = "https://autopkgtest.ubuntu.com/results/example/log.gz"
        raw = gzip.compress(gzip.compress(b"autopkgtest smoke PASS\n"))
        client = FakeClient(byte_routes={url: raw})
        self.assertEqual(client.optional_text(url, "nested"), "autopkgtest smoke PASS\n")
        self.assertEqual(client.errors, [])

    def test_gzip_and_tar_are_bounded_and_defensive(self) -> None:
        with self.assertRaises(M.FetchError):
            M.bounded_gzip(gzip.compress(b"x" * 100), limit=10)
        with self.assertRaises(M.FetchError):
            M.decode_download(b"\x1f\x8bnot-gzip")
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w:gz") as archive:
            link = tarfile.TarInfo("summary")
            link.type = tarfile.SYMTYPE
            link.linkname = "../../outside"
            archive.addfile(link)
        with self.assertRaises(M.FetchError):
            M.parse_artifacts(raw.getvalue())

    def test_artifact_decompression_is_bounded_before_tar_parsing(self) -> None:
        original = M.MAX_TEXT
        M.MAX_TEXT = 16
        try:
            with self.assertRaises(M.FetchError):
                M.parse_artifacts(gzip.compress(b"x" * 128))
        finally:
            M.MAX_TEXT = original

    def test_url_validation_and_native_suffix(self) -> None:
        api = "https://api.launchpad.net/devel/~u/ubuntu/+source/p/+git/p/+merge/1"
        self.assertEqual(M.to_api_url(api), api)
        self.assertEqual(M.to_api_url(api.replace("api.launchpad.net/devel", "code.launchpad.net") + "/+diff"), api)
        with self.assertRaises(ValueError):
            M.to_api_url("https://example.com/+merge/1")
        with self.assertRaises(M.FetchError):
            M.Client().get_bytes("https://example.com/private")
        with self.assertRaises(M.FetchError):
            M.Client().get_bytes("http://api.launchpad.net/devel/")
        self.assertTrue(M.native_suffix_valid("1.0~ppa1+gitabcdef0", "abcdef012345"))
        self.assertFalse(M.native_suffix_valid("1.0~ppa1", "abcdef012345"))

    def test_manual_git_version_fragment_does_not_bind_a_commit(self) -> None:
        data = fixture("open_vm_tools.json")
        text = log(data["log"])
        entry = M.make_autopkgtest(
            report=None,
            log_url="https://autopkgtest.ubuntu.com/results/example/log.gz",
            log_text=text,
            artifacts=M.parse_artifacts(make_artifacts(text, 8)),
            artifact_url=None,
            artifact_attempted=False,
            source_package="open-vm-tools",
            expected_versions=[data["version"]],
            commit_shas=[data["source_sha"]],
            native=False,
        )
        self.assertEqual(entry["commit_binding"], {"status": "unbound", "matched_sha": None})


if __name__ == "__main__":
    unittest.main()
