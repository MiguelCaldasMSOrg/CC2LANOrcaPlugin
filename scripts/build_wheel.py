"""Build the wheel into dist/ with dist-info text files written with LF.

`pip wheel` on Windows writes METADATA (and WHEEL) with CRLF, and OrcaSlicer keeps the carriage return in the
plugin's name and version. This runs the usual `pip wheel` build, rewrites those files with LF, updates their
RECORD rows, writes the wheel with the same entries in the same order, and checks the result by reading it back.

    .\\.venv\\Scripts\\python.exe scripts\\build_wheel.py
"""

import base64
import csv
import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_TEXT_FILES = ("METADATA", "WHEEL", "top_level.txt", "entry_points.txt")


def _record_hash(data: bytes) -> str:
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")


def _dist_info_directories(names: list[str]) -> set[str]:
    return {name.split("/")[0] for name in names if name.split("/")[0].endswith(".dist-info")}


def _is_text_file(name: str) -> bool:
    parts = name.split("/")
    return len(parts) == 2 and parts[0].endswith(".dist-info") and parts[1] in _TEXT_FILES


def cr_counts(wheel: Path) -> dict[str, int]:
    """The number of carriage returns in each dist-info file, by name."""
    with zipfile.ZipFile(wheel) as archive:
        return {
            name: archive.read(name).count(b"\r") for name in archive.namelist()
            if name.split("/")[0].endswith(".dist-info") and not name.endswith("/") and "/licenses/" not in name
        }


def normalise_wheel(source: Path, target: Path) -> None:
    """Write `target` as `source` with LF in the dist-info text files and a RECORD that matches."""
    with zipfile.ZipFile(source) as archive:
        infos = archive.infolist()
        contents = {info.filename: archive.read(info.filename) for info in infos}
    rewritten = {
        name: data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        for name, data in contents.items() if _is_text_file(name) and b"\r" in data
    }
    record_names = [name for name in contents if name.endswith(".dist-info/RECORD")]
    if len(record_names) != 1:
        raise SystemExit("The wheel needs exactly one RECORD file.")
    record = contents[record_names[0]]
    terminator = "\r\n" if b"\r\n" in record else "\n"
    rows = list(csv.reader(io.StringIO(record.decode("utf-8"), newline="")))
    for row in rows:
        if row and row[0] in rewritten:
            row[1], row[2] = _record_hash(rewritten[row[0]]), str(len(rewritten[row[0]]))
    out = io.StringIO(newline="")
    csv.writer(out, lineterminator=terminator).writerows(rows)
    rewritten[record_names[0]] = out.getvalue().encode("utf-8")

    temporary = target.with_name(target.name + ".tmp")
    with zipfile.ZipFile(temporary, "w") as written:
        for info in infos:
            fresh = zipfile.ZipInfo(info.filename, info.date_time)
            fresh.compress_type, fresh.external_attr, fresh.create_system = info.compress_type, info.external_attr, info.create_system
            written.writestr(fresh, rewritten.get(info.filename, contents[info.filename]))
    os.replace(temporary, target)


def verify_wheel(wheel: Path, packages: list[str]) -> list[str]:
    """What is wrong with the wheel, as OrcaSlicer would meet it; an empty list means nothing."""
    problems: list[str] = []
    with zipfile.ZipFile(wheel) as archive:
        if archive.testzip() is not None:
            problems.append("The archive has a corrupt member.")
        names = archive.namelist()
        directories = _dist_info_directories(names)
        if len(directories) != 1:
            return problems + [f"Expected one .dist-info directory, found {sorted(directories)}."]
        [info_dir] = directories
        for text in _TEXT_FILES:
            if f"{info_dir}/{text}" in names and b"\r" in archive.read(f"{info_dir}/{text}"):
                problems.append(f"{text} still has a carriage return (CR).")
        metadata = archive.read(f"{info_dir}/METADATA").decode("utf-8")
        fields = {}
        for line in metadata.split("\n\n", 1)[0].split("\n"):
            key, _, value = line.partition(": ")
            fields.setdefault(key, []).append(value)
        for key in ("Name", "Version", "Summary"):
            if len(fields.get(key, [])) != 1 or fields[key][0] != fields[key][0].strip() or not fields[key][0]:
                problems.append(f"METADATA needs exactly one clean {key} line, found {fields.get(key)!r}.")
        if "paho-mqtt==2.1.0" not in fields.get("Requires-Dist", []):
            problems.append("METADATA does not require paho-mqtt==2.1.0.")
        if fields.get("Name") and fields.get("Version"):
            expected = re.sub(r"[-_.]+", "_", fields["Name"][0]).lower() + "-" + fields["Version"][0] + ".dist-info"
            if info_dir != expected:
                problems.append(f"The dist-info directory is {info_dir}, expected {expected}.")
        if archive.read(f"{info_dir}/top_level.txt").decode("utf-8").split() != sorted(packages):
            problems.append(f"top_level.txt does not list exactly {sorted(packages)}.")
        files = [name for name in names if not name.endswith("/")]
        for name in files:
            if name.split("/")[0] != info_dir and name.split("/")[0] not in packages:
                problems.append(f"{name} is outside the packages and the dist-info directory.")
        listed = {}
        for row in csv.reader(io.StringIO(archive.read(f"{info_dir}/RECORD").decode("utf-8"), newline="")):
            if row:
                listed[row[0]] = row
        for name in files:
            if name == f"{info_dir}/RECORD":
                continue
            row = listed.get(name)
            data = archive.read(name)
            if row is None or row[1:] != [_record_hash(data), str(len(data))]:
                problems.append(f"RECORD does not match {name}.")
        problems += [f"RECORD lists {name}, which is not in the wheel." for name in listed if name not in files]
    return problems


def main() -> None:
    packages = sorted(path.name for path in (ROOT / "src").iterdir() if (path / "__init__.py").exists())
    shutil.rmtree(ROOT / "build", ignore_errors=True)
    for stale in (ROOT / "src").glob("*.egg-info"):
        shutil.rmtree(stale, ignore_errors=True)
    with tempfile.TemporaryDirectory() as work:
        subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps", "--wheel-dir", work, str(ROOT)], check=True)
        [built] = Path(work).glob("*.whl")
        before = cr_counts(built)
        (ROOT / "dist").mkdir(exist_ok=True)
        target = ROOT / "dist" / built.name
        normalise_wheel(built, target)
    problems = verify_wheel(target, packages)
    if problems:
        raise SystemExit("\n".join(problems))
    after = cr_counts(target)
    metadata = next(name for name in after if name.endswith("/METADATA"))
    print(f"wheel:  {target}")
    print(f"size:   {target.stat().st_size} bytes")
    print(f"sha256: {hashlib.sha256(target.read_bytes()).hexdigest()}")
    print(f"CR bytes in {metadata}: {before[metadata]} before, {after[metadata]} after")
    for name in sorted(after):
        print(f"  CR bytes {before.get(name, 0)} -> {after[name]}  {name}")


if __name__ == "__main__":
    main()
