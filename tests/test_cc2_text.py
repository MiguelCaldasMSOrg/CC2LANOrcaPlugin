"""What ships to the user: the names it shows and the way it writes units."""

import re
import tomllib
import unittest
from pathlib import Path

import support  # installs the strict stand-in for OrcaSlicer's orca module; must come first
from centauri_canvas import page

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "src" / "centauri_canvas"
SHIPPED = [*sorted(PACKAGE.glob("*.py")), PACKAGE / "panel.html", ROOT / "README.md"]
_UNIT = r"(?:mm|cm|ms|s|MiB|KiB|GiB|MB|GB|kB|fps|Hz|%|°C|\\u00b0C)"
# A unit symbol after its number or a formatted value, or as a formatter's own text, with a space before it.
_SPACED_UNIT = re.compile(r"[0-9}] " + _UNIT + r"(?![A-Za-z0-9])|[\"'`] " + _UNIT + r"[\"'`]")
_OLD_NAMES = ("CC2 LAN", "CC2LAN", "CC2_LAN", "cc2_lan", "cc2-lan")


class ShippedTextTests(unittest.TestCase):
    def test_a_unit_symbol_follows_its_number_without_a_space(self):
        for path in SHIPPED:
            with self.subTest(file=path.name):
                self.assertEqual([match.group(0) for match in _SPACED_UNIT.finditer(path.read_text("utf-8"))], [])

    def test_the_old_names_are_gone_from_what_the_user_sees(self):
        for path in SHIPPED:
            text = path.read_text("utf-8")
            for old in _OLD_NAMES:
                with self.subTest(file=path.name, name=old):
                    self.assertNotIn(old, text)

    def test_the_names_the_user_sees_are_these_and_say_neither_orca_nor_plugin(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
        self.assertEqual(project["name"], "ElegooCentauriCarbon2withCanvasLAN")
        self.assertEqual(page.TITLE, "Elegoo Centauri Carbon 2 with Canvas LAN")
        for shown in (project["name"], page.TITLE, project["description"]):
            self.assertNotRegex(shown, r"(?i)orca|plugin|cc2")
        panel = (PACKAGE / "panel.html").read_text("utf-8")
        self.assertIn(f"<title>{page.TITLE}</title>", panel)
        self.assertIn(f"<h2>{page.TITLE}</h2>", panel)


if __name__ == "__main__":
    unittest.main()
