import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
import xml.etree.ElementTree as ET

from tooling.prepare_coverage import prepare_coverage


class CoverageReportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="arxiv-coverage-fixture-")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.root = self.directory / "repository"
        (self.root / "scripts").mkdir(parents=True)
        self.source = self.root / "scripts/sample.py"
        self.source.write_text("def value(flag):\n    if flag:\n        return 1\n    return 0\n")
        self.git("init", "--quiet", "--initial-branch=main")
        self.commit = self.commit_source()
        self.report = self.directory / "raw.xml"
        self.output = self.directory / "publication"
        self.document = ET.Element(
            "coverage",
            {"lines-valid": "4", "lines-covered": "3", "branches-valid": "0", "branches-covered": "0"},
        )
        ET.SubElement(ET.SubElement(self.document, "sources"), "source").text = str(self.root / "scripts")
        package = ET.SubElement(ET.SubElement(self.document, "packages"), "package", {"name": "fixture"})
        self.classes = ET.SubElement(package, "classes")
        self.item = ET.SubElement(self.classes, "class", {"filename": "sample.py"})
        ET.SubElement(self.item, "methods")
        self.lines = ET.SubElement(self.item, "lines")
        for number, hits in [(1, 1), (2, 1), (3, 1), (4, 0)]:
            ET.SubElement(self.lines, "line", {"number": str(number), "hits": str(hits)})

    def git(self, *arguments):
        return subprocess.check_output(["git", *arguments], cwd=self.root, text=True, stderr=subprocess.PIPE).strip()

    def commit_source(self):
        self.git("add", "scripts")
        self.git("-c", "user.name=Coverage Fixture", "-c", "user.email=fixture@example.invalid", "commit", "--quiet", "--no-gpg-sign", "-m", "Authored source fixture")
        return self.git("rev-parse", "HEAD")

    def prepare(self, **options):
        self.report.write_bytes(ET.tostring(self.document))
        arguments = {"root": self.root, "report": self.report, "output": self.output, "commit": self.commit}
        arguments.update(options)
        return prepare_coverage(**arguments)

    def test_rebuilds_numeric_coverage_and_binds_receipt(self):
        self.document.set("unapproved", "synthetic-marker")
        self.item.set("name", "synthetic-marker")
        self.lines[0].text = "synthetic-marker"
        receipt = self.prepare()
        raw = (self.output / "coverage.xml").read_bytes()
        self.assertNotIn(b"synthetic-marker", raw)
        self.assertNotIn(str(self.root).encode(), raw)
        self.assertEqual(ET.fromstring(raw).find(".//class").get("filename"), "scripts/sample.py")
        self.assertEqual(receipt["source_sha"], self.commit)
        self.assertEqual(receipt["source_files"], 1)
        self.assertEqual(receipt["executable_lines"], 4)
        self.assertEqual(receipt["covered_lines"], 3)
        self.assertEqual(receipt["report_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(receipt["report_bytes"], len(raw))
        self.assertIsNone(receipt["workflow_run_id"])
        self.assertIsNone(receipt["workflow_run_attempt"])
        self.assertEqual(json.loads((self.output / "receipt.json").read_text()), receipt)

    def test_wrong_commit_and_modified_source_are_rejected(self):
        with self.assertRaises(ValueError):
            self.prepare(commit="0" * 40)
        self.source.write_text(self.source.read_text() + "# changed source\n")
        with self.assertRaises(ValueError):
            self.prepare()

    def test_untracked_and_missing_measured_sources_are_rejected(self):
        self.item.set("filename", "untracked.py")
        (self.root / "scripts/untracked.py").write_text(self.source.read_text())
        with self.assertRaises(ValueError):
            self.prepare()
        self.item.set("filename", "sample.py")
        self.commit = self.commit_source()
        with self.assertRaises(ValueError):
            self.prepare()

    def test_source_paths_and_source_root_are_checked(self):
        for name in ["../sample.py", "/tmp/sample.py", "sample\\other.py", "./sample.py"]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.item.set("filename", name)
                self.prepare()
        self.item.set("filename", "sample.py")
        self.document.find("sources/source").text = str(self.directory)
        with self.assertRaises(ValueError):
            self.prepare()

    def test_immediate_eof_and_invalid_counts_are_rejected(self):
        for attribute, value in [("number", "5"), ("number", "0"), ("hits", "-1"), ("hits", "nan"), ("hits", "9007199254740992")]:
            with self.subTest(attribute=attribute, value=value), self.assertRaises(ValueError):
                self.lines[0].set(attribute, value)
                self.prepare()
            self.lines[0].set(attribute, "1")

    def test_duplicate_lines_and_sources_are_rejected(self):
        self.lines.append(ET.Element("line", {"number": "1", "hits": "1"}))
        with self.assertRaises(ValueError):
            self.prepare()
        self.lines.remove(self.lines[-1])
        self.classes.append(self.item)
        with self.assertRaises(ValueError):
            self.prepare()

    def test_report_shape_and_nested_payload_are_rejected(self):
        ET.SubElement(self.lines[0], "payload")
        with self.assertRaises(ValueError):
            self.prepare()
        self.lines[0].remove(self.lines[0][0])
        document = self.document
        self.document = ET.Element("wrapper")
        self.document.append(document)
        with self.assertRaises(ValueError):
            self.prepare()

    def test_branch_data_cannot_be_silently_discarded(self):
        self.lines[0].set("branch", "true")
        self.lines[0].set("condition-coverage", "50% (1/2)")
        with self.assertRaises(ValueError):
            self.prepare()

    def test_inconsistent_totals_and_zero_execution_are_rejected(self):
        self.document.set("lines-covered", "4")
        with self.assertRaises(ValueError):
            self.prepare()
        self.document.set("lines-covered", "0")
        for line in self.lines:
            line.set("hits", "0")
        with self.assertRaises(ValueError):
            self.prepare()

    def test_committed_symlink_is_not_a_source_file(self):
        self.source.unlink()
        outside = self.directory / "outside.py"
        outside.write_text("print('synthetic fixture')\n")
        self.source.symlink_to(outside)
        self.commit = self.commit_source()
        with self.assertRaises(ValueError):
            self.prepare()

    def test_output_stays_outside_checkout_and_cannot_overwrite_files(self):
        with self.assertRaises(ValueError):
            self.prepare(output=self.root / "publication")
        self.output.mkdir()
        retained = self.output / "keep.txt"
        retained.write_text("existing fixture")
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(retained.read_text(), "existing fixture")

    def test_hosted_identity_is_explicit_and_paired(self):
        for values in [("11", None), (None, "2"), ("0", "2"), ("11", "0")]:
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.prepare(run_id=values[0], run_attempt=values[1])
        receipt = self.prepare(run_id="11", run_attempt="2")
        self.assertEqual(receipt["workflow_run_id"], 11)
        self.assertEqual(receipt["workflow_run_attempt"], 2)

    def uploader(self, **overrides):
        workflow = Path(__file__).resolve().parents[2] / ".github/workflows/required-gate.yml"
        block = workflow.read_text().split("      - name: Verify artifact and hosted identity\n", 1)[1]
        body = block.split("          python - <<'PY'\n", 1)[1].split("\n          PY", 1)[0]
        environment = {
            **os.environ,
            "COVERAGE_DIRECTORY": str(self.output),
            "EXPECTED_SHA": self.commit,
            "MEASURED_SHA": self.commit,
            "GITHUB_RUN_ID": "11",
            "GITHUB_RUN_ATTEMPT": "2",
            **overrides,
        }
        return subprocess.run([sys.executable, "-c", textwrap.dedent(body)], cwd=self.directory, env=environment, capture_output=True, text=True)

    def test_actual_uploader_accepts_artifact_without_checkout(self):
        self.prepare(run_id="11", run_attempt="2")
        result = self.uploader()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_actual_uploader_rejects_wrong_identity_and_changed_bytes(self):
        self.prepare(run_id="11", run_attempt="2")
        for overrides in [{"EXPECTED_SHA": "0" * 40}, {"GITHUB_RUN_ID": "12"}, {"GITHUB_RUN_ATTEMPT": "3"}]:
            with self.subTest(overrides=overrides):
                self.assertNotEqual(self.uploader(**overrides).returncode, 0)
        with (self.output / "coverage.xml").open("ab") as stream:
            stream.write(b"\n")
        self.assertNotEqual(self.uploader().returncode, 0)

    def test_actual_uploader_rejects_extra_files(self):
        self.prepare(run_id="11", run_attempt="2")
        (self.output / "unapproved.txt").write_text("synthetic fixture")
        self.assertNotEqual(self.uploader().returncode, 0)

    def test_actual_uploader_checks_measurements_even_with_matching_hash(self):
        receipt = self.prepare(run_id="11", run_attempt="2")
        path = self.output / "coverage.xml"
        raw = path.read_bytes().replace(b'hits="1"', b'hits="-1"', 1)
        path.write_bytes(raw)
        receipt["report_sha256"] = hashlib.sha256(raw).hexdigest()
        receipt["report_bytes"] = len(raw)
        (self.output / "receipt.json").write_text(json.dumps(receipt))
        self.assertNotEqual(self.uploader().returncode, 0)

    def test_actual_uploader_rejects_extra_xml_content_with_matching_hash(self):
        receipt = self.prepare(run_id="11", run_attempt="2")
        path = self.output / "coverage.xml"
        original = path.read_bytes()
        for old, new in [
            (b"<sources>", b'<sources extra="synthetic-marker">'),
            (b"<methods />", b"<methods>synthetic-marker</methods>"),
            (b"</classes>", b"</classes>synthetic-marker"),
            (b"?>", b"?><!--synthetic-marker-->"),
        ]:
            with self.subTest(payload=new):
                raw = original.replace(old, new, 1)
                self.assertNotEqual(raw, original)
                path.write_bytes(raw)
                receipt["report_sha256"] = hashlib.sha256(raw).hexdigest()
                receipt["report_bytes"] = len(raw)
                (self.output / "receipt.json").write_text(json.dumps(receipt))
                self.assertNotEqual(self.uploader().returncode, 0)


class WorkflowContextTests(unittest.TestCase):
    def setUp(self):
        workflow = Path(__file__).resolve().parents[2] / ".github/workflows/required-gate.yml"
        self.workflow = workflow.read_text()

    def test_job_environment_uses_available_contexts(self):
        # https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#context-availability
        allowed = {"github", "needs", "strategy", "matrix", "vars", "secrets", "inputs"}
        blocks = re.findall(r"^    env:\n((?:^      .*\n)+)", self.workflow, re.MULTILINE)
        self.assertTrue(blocks, "expected coverage job environments")
        for block in blocks:
            with self.subTest(environment=block):
                for expression in re.findall(r"\$\{\{(.*?)\}\}", block):
                    roots = set(re.findall(r"(?<![A-Za-z0-9_.-])([A-Za-z_][A-Za-z0-9_]*)\s*[.\[]", expression))
                    self.assertLessEqual(roots, allowed)

    def test_upload_network_root_is_empty_and_separate_from_report(self):
        # A nonempty Codecov network inventory filters source paths. Artifact
        # filenames must therefore never become the repository inventory.
        publisher = self.workflow.split("  coverage-upload:\n", 1)[1]
        action = publisher.split("      - name: Publish validated source coverage through OIDC\n", 1)[1]
        inputs = dict(re.findall(r"^          ([a-z_-]+): (.+)$", action, re.MULTILINE))
        setup = re.search(
            r"      - name: Prepare an empty Codecov network root\n        run: \|\n((?:          .*\n)+)",
            publisher,
        )
        with tempfile.TemporaryDirectory(prefix="arxiv-upload-network-") as directory:
            runner = Path(directory) / "runner temp"
            artifact = runner / "arxiv-codecov-upload"
            artifact.mkdir(parents=True)
            original = b"synthetic coverage fixture\n"
            (artifact / "coverage.xml").write_bytes(original)
            (artifact / "receipt.json").write_text("{}\n")
            environment = {**os.environ, "RUNNER_TEMP": str(runner)}
            if setup is not None:
                command = [
                    "bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c",
                    textwrap.dedent(setup[1]),
                ]
                result = subprocess.run(command, cwd=directory, env=environment, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
            working = Path(inputs["working-directory"].replace("${{ runner.temp }}", str(runner)))
            network = Path(inputs["root_dir"].replace("${{ runner.temp }}", str(runner)))
            report = Path(inputs["files"].replace("${{ runner.temp }}", str(runner)))
            if not report.is_absolute():
                report = working / report
            self.assertEqual(working, network)
            self.assertFalse(report.is_relative_to(network), "artifact files must not populate Codecov's source inventory")
            self.assertEqual(list(network.iterdir()), [])
            self.assertEqual(report, artifact / "coverage.xml")
            self.assertEqual(report.read_bytes(), original)
            self.assertIsNotNone(setup, "the isolated network root must be explicitly created")
            self.assertLess(publisher.index("      - name: Verify artifact and hosted identity\n"), setup.start())
            self.assertLess(setup.start(), publisher.index("      - name: Publish validated source coverage through OIDC\n"))
            (network / "unexpected.txt").write_text("existing fixture\n")
            repeated = subprocess.run(command, cwd=directory, env=environment, capture_output=True, text=True)
            self.assertNotEqual(repeated.returncode, 0, "pre-existing network content must fail closed")
            self.assertEqual((network / "unexpected.txt").read_text(), "existing fixture\n")
            self.assertEqual(report.read_bytes(), original)

    def test_runtime_path_steps_export_quoted_runner_paths(self):
        definitions = {
            "Define isolated coverage paths": {
                "COVERAGE_PYTHON": "arxiv-source-coverage/venv/bin/python",
                "ARXIV_COVERAGE_DATA": "arxiv-source-coverage/data/.coverage",
            },
            "Define isolated upload path": {"COVERAGE_DIRECTORY": "arxiv-codecov-upload"},
        }
        for name, suffixes in definitions.items():
            with self.subTest(step=name), tempfile.TemporaryDirectory(prefix="arxiv-path-export-") as directory:
                pattern = r"      - name: " + re.escape(name) + r"\n        run: \|\n((?:          .*\n)+)"
                match = re.search(pattern, self.workflow)
                self.assertIsNotNone(match, "missing runner-time path initialization")
                runner = Path(directory) / "runner temp"
                environment_file = Path(directory) / "step output.env"
                environment = {**os.environ, "RUNNER_TEMP": str(runner), "GITHUB_ENV": str(environment_file)}
                result = subprocess.run(
                    ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", textwrap.dedent(match[1])],
                    cwd=directory, env=environment, capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                exported = dict(line.split("=", 1) for line in environment_file.read_text().splitlines())
                self.assertEqual(exported, {key: str(runner / suffix) for key, suffix in suffixes.items()})


if __name__ == "__main__":
    unittest.main()
