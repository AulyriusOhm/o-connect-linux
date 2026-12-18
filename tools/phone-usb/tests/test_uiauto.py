#!/usr/bin/env python3
"""Test unitaire du parse uiautomator (lib/uiauto.py) sur XML factices."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
UIAUTO = HERE.parent / "lib" / "uiauto.py"
FIXTURES = HERE / "fixtures"
DEVICES = FIXTURES / "ui_devices.xml"
DETAIL = FIXTURES / "ui_detail.xml"
INSTRUCTIONS = FIXTURES / "ui_instructions.xml"


def run(*args):
    return subprocess.run(
        [sys.executable, str(UIAUTO), *map(str, args)],
        capture_output=True,
        text=True,
    )


class UiautoTest(unittest.TestCase):
    def test_devices_near_picks_card(self):
        got = run("center", DEVICES, "DeepPurple", "--near", "980,795")
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(got.stdout.strip(), "980 795")

    def test_devices_without_near_takes_first_match(self):
        got = run("center", DEVICES, "DeepPurple")
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(got.stdout.strip(), "200 230")

    def test_content_desc_matching(self):
        got = run("center", DEVICES, "PC, Non connecté")
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(got.stdout.strip(), "980 795")

    def test_detail_anchored_pattern(self):
        got = run("center", DETAIL, "^(Connecter|Connect|连接)$", "--near", "1046,1992")
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(got.stdout.strip(), "1046 1992")

    def test_detail_unanchored_matches_hint_first(self):
        got = run("center", DETAIL, "Connecter")
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(got.stdout.strip(), "300 530")

    def test_detail_clickable_only(self):
        got = run(
            "center", DETAIL, "Connecter", "--clickable-only", "--near", "1046,1992"
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(got.stdout.strip(), "1046 1992")

    def test_detail_exact(self):
        got = run(
            "center", DETAIL, "Connecter", "--exact", "--near", "1046,1992"
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(got.stdout.strip(), "1046 1992")

    def test_detail_chinese_label(self):
        got = run("center", DETAIL, "^连接$")
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(got.stdout.strip(), "180 740")

    def test_missing_pattern(self):
        got = run("center", DETAIL, "Introuvable")
        self.assertEqual(got.returncode, 1)
        self.assertEqual(got.stdout.strip(), "")
        self.assertIn("aucun", got.stderr)

    def test_instructions_has_no_connecter(self):
        got = run("center", INSTRUCTIONS, "^(Connecter|Connect|连接)$")
        self.assertEqual(got.returncode, 1)
        self.assertEqual(got.stdout.strip(), "")

    def test_instructions_button(self):
        got = run("center", INSTRUCTIONS, "^Instructions$", "--near", "1046,1992")
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(got.stdout.strip(), "1046 1992")

    def test_malformed_xml(self):
        with tempfile.NamedTemporaryFile("w", suffix=".xml", delete=False) as tmp:
            tmp.write("<hierarchy><node bounds='[0,0][1,1]'></hierarchy>")
            path = tmp.name
        got = run("center", path, "x")
        self.assertEqual(got.returncode, 2)
        self.assertIn("XML illisible", got.stderr)

    def test_missing_file(self):
        got = run("center", FIXTURES / "absent.xml", "x")
        self.assertEqual(got.returncode, 2)
        self.assertIn("illisible", got.stderr)

    def test_bad_near(self):
        got = run("center", DETAIL, "Connecter", "--near", "12")
        self.assertEqual(got.returncode, 2)
        self.assertIn("--near", got.stderr)

    def test_list(self):
        got = run("list", DETAIL, "Connecter")
        self.assertEqual(got.returncode, 0, got.stderr)
        lines = got.stdout.strip().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertIn("clickable=true", "\n".join(lines))

    def test_texts(self):
        got = run("texts", DEVICES)
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("DeepPurple", got.stdout)
        self.assertIn("Ajouter un appareil", got.stdout)
        self.assertIn("[desc] DeepPurple, PC, Non connecté", got.stdout)
        self.assertIn("[820,700][1140,890]", got.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
