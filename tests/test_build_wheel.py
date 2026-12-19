import base64
import csv
import hashlib
import importlib.util
import io
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "build_wheel.py"
_SPEC = importlib.util.spec_from_file_location("build_wheel", _SCRIPT)
build_wheel = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(build_wheel)


def _digest(data: bytes) -> str:
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")


def _wheel(directory: Path, eol: str) -> Path:
    """A small wheel whose dist-info text files use `eol`, the way setuptools writes them on Windows."""
    metadata = eol.join([
        "Metadata-Version: 2.4", "Name: Example", "Version: 1.0", "Summary: An example.",
        "Requires-Dist: paho-mqtt==2.1.0", "", "A line of the description.",
    ]) + eol
    wheel_file = eol.join(["Wheel-Version: 1.0", "Generator: test", "Root-Is-Purelib: true", "Tag: py3-none-any"]) + eol
    entries = {
        "pkg/__init__.py": b"VALUE = 1\n",
        "example-1.0.dist-info/METADATA": metadata.encode(),
        "example-1.0.dist-info/WHEEL": wheel_file.encode(),
        "example-1.0.dist-info/top_level.txt": b"pkg\n",
    }
    rows = [[name, _digest(data), str(len(data))] for name, data in entries.items()]
    record = io.StringIO(newline="")
    csv.writer(record, lineterminator="\n").writerows(rows + [["example-1.0.dist-info/RECORD", "", ""]])
    entries["example-1.0.dist-info/RECORD"] = record.getvalue().encode()
    path = directory / "example-1.0-py3-none-any.whl"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return path


class BuildWheelTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(tempfile.mkdtemp(prefix="cc2-wheel-test-"))
        self.addCleanup(shutil.rmtree, self.directory, ignore_errors=True)

    def test_a_wheel_with_crlf_metadata_is_rewritten_with_lf_and_still_verifies(self):
        source = _wheel(self.directory, "\r\n")
        self.assertGreater(build_wheel.cr_counts(source)["example-1.0.dist-info/METADATA"], 0)
        target = self.directory / "out.whl"
        build_wheel.normalise_wheel(source, target)
        self.assertEqual(build_wheel.verify_wheel(target, ["pkg"]), [])
        self.assertEqual(set(build_wheel.cr_counts(target).values()), {0})
        with zipfile.ZipFile(source) as before, zipfile.ZipFile(target) as after:
            self.assertEqual(after.namelist(), before.namelist())
            self.assertEqual(after.read("pkg/__init__.py"), before.read("pkg/__init__.py"))
            self.assertIn(b"Name: Example\nVersion: 1.0\n", after.read("example-1.0.dist-info/METADATA"))

    def test_a_carriage_return_in_the_metadata_is_reported(self):
        clean, dirty = self.directory / "clean", self.directory / "dirty"
        clean.mkdir()
        dirty.mkdir()
        self.assertEqual(build_wheel.verify_wheel(_wheel(clean, "\n"), ["pkg"]), [])
        problems = build_wheel.verify_wheel(_wheel(dirty, "\r\n"), ["pkg"])
        self.assertTrue(any("METADATA still has a carriage return" in problem for problem in problems), problems)


if __name__ == "__main__":
    unittest.main()
