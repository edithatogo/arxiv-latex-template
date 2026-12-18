"""Rebuild line-only Cobertura coverage from exact committed Python source."""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import xml.etree.ElementTree as ET


MAX_BYTES = 10 * 1024 * 1024
MAX_COUNT = 2**53 - 1


def require(condition, message):
    if not condition:
        raise ValueError(message)


def count(value):
    require(isinstance(value, str) and re.fullmatch(r"0|[1-9][0-9]*", value), "invalid coverage count")
    number = int(value)
    require(number <= MAX_COUNT, "coverage count is too large")
    return number


def read_regular(path):
    try:
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and path.resolve() == path.absolute(), "expected an unlinked regular file")
        require(info.st_size <= MAX_BYTES, "file exceeds the coverage boundary")
        return path.read_bytes()
    except OSError as error:
        raise ValueError("cannot read coverage input") from error


def git(root, *arguments):
    try:
        return subprocess.check_output(
            ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(root), *arguments],
            stderr=subprocess.PIPE,
        )
    except subprocess.CalledProcessError as error:
        raise ValueError("cannot verify the measured commit") from error


def source_inventory(root, commit):
    require(isinstance(commit, str) and re.fullmatch(r"[a-f0-9]{40}", commit), "invalid measured commit")
    require(git(root, "rev-parse", "HEAD").decode().strip() == commit, "measured commit differs from checkout")
    require(Path(git(root, "rev-parse", "--show-toplevel").decode().strip()).resolve() == root, "wrong checkout root")
    inventory = {}
    for record in git(root, "ls-tree", "-rz", "--full-tree", commit, "--", "scripts").split(b"\0"):
        if not record:
            continue
        header, name = record.split(b"\t", 1)
        mode, kind, expected = header.decode().split()
        path = name.decode("utf-8")
        if not path.endswith(".py"):
            continue
        require(mode in {"100644", "100755"} and kind == "blob", "unsupported measured source mode")
        require(re.fullmatch(r"scripts/[A-Za-z0-9_./-]+\.py", path), "unsupported measured source path")
        require(all(part not in {"", ".", ".."} for part in path.split("/")), "invalid measured source path")
        data = read_regular(root / path)
        actual = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
        require(actual == expected, "measured source differs from its Git blob")
        inventory[path] = len(data.splitlines())
    require(inventory, "no tracked Python source")
    return inventory


def normalized_report(raw, root, inventory):
    require(len(raw) <= MAX_BYTES and b"<!DOCTYPE" not in raw and b"<!ENTITY" not in raw, "unsupported coverage XML")
    try:
        document = ET.fromstring(raw)
    except ET.ParseError as error:
        raise ValueError("invalid coverage XML") from error
    require(document.tag == "coverage" and sorted(item.tag for item in document) == ["packages", "sources"], "expected a Cobertura coverage document")
    require(count(document.get("branches-valid", "0")) == count(document.get("branches-covered", "0")) == 0, "this producer measures line coverage only")
    sources = document.find("sources")
    require(len(sources) == 1 and sources[0].tag == "source" and len(sources[0]) == 0, "expected one source root")
    source_root = Path(sources[0].text or "")
    if not source_root.is_absolute():
        source_root = root / source_root
    source_root = source_root.resolve()
    require(source_root in {root, root / "scripts"}, "unexpected measured source root")
    measured = {}
    for package in document.find("packages"):
        require(package.tag == "package" and [item.tag for item in package] == ["classes"], "unexpected package structure")
        for item in package[0]:
            require(item.tag == "class" and sorted(child.tag for child in item) == ["lines", "methods"], "unexpected class structure")
            require(len(item.find("methods")) == 0, "unexpected method payload")
            filename = item.get("filename", "")
            relative = PurePosixPath(filename)
            require(filename and str(relative) == filename and not relative.is_absolute() and ".." not in relative.parts and "\\" not in filename, "invalid measured source path")
            path = (source_root / relative).relative_to(root).as_posix()
            require(path in inventory and path not in measured, "duplicate or untracked measured source")
            lines = {}
            for line in item.find("lines"):
                require(line.tag == "line" and len(line) == 0, "unexpected line payload")
                require(line.get("branch", "false") == "false" and "condition-coverage" not in line.attrib, "unexpected branch measurements")
                number, hits = count(line.get("number")), count(line.get("hits"))
                require(0 < number <= inventory[path] and number not in lines, "invalid measured line")
                lines[number] = hits
            measured[path] = lines
    require(set(measured) == set(inventory), "report must retain every tracked Python source file")
    total = sum(len(lines) for lines in measured.values())
    covered = sum(hits > 0 for lines in measured.values() for hits in lines.values())
    require(total > 0 and covered > 0, "coverage must contain executed source")
    require(total == count(document.get("lines-valid")) and covered == count(document.get("lines-covered")), "coverage totals disagree with source records")
    rate = str(covered / total)
    clean = ET.Element("coverage", {"version": "arxiv-python-tools-1", "lines-valid": str(total), "lines-covered": str(covered), "line-rate": rate, "branches-valid": "0", "branches-covered": "0", "branch-rate": "0"})
    ET.SubElement(ET.SubElement(clean, "sources"), "source").text = "."
    package = ET.SubElement(ET.SubElement(clean, "packages"), "package", {"name": "scripts", "line-rate": rate, "branch-rate": "0"})
    classes = ET.SubElement(package, "classes")
    for path, lines in sorted(measured.items()):
        file_rate = str(sum(hits > 0 for hits in lines.values()) / len(lines)) if lines else "0"
        item = ET.SubElement(classes, "class", {"name": path, "filename": path, "line-rate": file_rate, "branch-rate": "0"})
        ET.SubElement(item, "methods")
        output_lines = ET.SubElement(item, "lines")
        for number, hits in sorted(lines.items()):
            ET.SubElement(output_lines, "line", {"number": str(number), "hits": str(hits)})
    return ET.tostring(clean, encoding="utf-8", xml_declaration=True) + b"\n", {"source_files": len(measured), "executable_lines": total, "covered_lines": covered}


def prepare_coverage(*, root, report, output, commit, run_id=None, run_attempt=None):
    root = Path(root).resolve()
    output = Path(output).absolute()
    require(not output.is_relative_to(root), "coverage output must be outside the checkout")
    require(output.resolve() == output and not output.exists(), "coverage output must be new and must not follow symlinks")
    require((run_id is None) == (run_attempt is None), "incomplete workflow identity")
    if run_id is not None:
        run_id, run_attempt = count(run_id), count(run_attempt)
        require(run_id > 0 and run_attempt > 0, "invalid workflow identity")
    inventory = source_inventory(root, commit)
    raw, totals = normalized_report(read_regular(Path(report).absolute()), root, inventory)
    receipt = {"schema_version": 1, "source_sha": commit, "workflow_run_id": run_id, "workflow_run_attempt": run_attempt, "report_sha256": hashlib.sha256(raw).hexdigest(), "report_bytes": len(raw), **totals}
    output.mkdir(mode=0o700, parents=True)
    (output / "coverage.xml").write_bytes(raw)
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    arguments = parser.parse_args()
    receipt = prepare_coverage(root=Path.cwd(), report=arguments.report, output=arguments.output, commit=arguments.commit, run_id=os.environ.get("GITHUB_RUN_ID"), run_attempt=os.environ.get("GITHUB_RUN_ATTEMPT"))
    print(json.dumps(receipt))


if __name__ == "__main__":
    main()
