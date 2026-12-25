"""
Module: tests/test_module_files.py
Purpose: pin the files that describe this module to each other: module.yaml
         declares every key of the module contract, the version the README
         gives is the one module.yaml declares, and CLAUDE.md (the pointer to
         the platform rules) is filled in for this module.
Inputs:  README.md, module.yaml and CLAUDE.md at the root of this clone.
Outputs: unittest's report.

Run: cd <this module's folder> && /usr/bin/python3 -B -m unittest tests.test_module_files -q
"""
import os
import re
import unittest

import yaml

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
README_VERSION = re.compile(r"\|\s*Version:\s*(\S+)\s*\|")
# The keys every module.yaml declares (the Modules section of the platform rules).
CONTRACT_KEYS = ("name", "display_name", "tags", "type", "inputs", "outputs", "parameters", "runtime", "cli")
REMOTE = "laurenkolinger/vicarius-atlas"
TEMPLATE_PLACEHOLDERS = ("{module_name}", "{remote}")
# The GitHub copy is public, so no home folder path of this machine is written in it.
PRIVATE_PATH_PREFIX = "/home/"


def _read(name):
    """Return the text of `name` at the root of this clone."""
    with open(os.path.join(REPO, name), encoding="utf-8") as handle:
        return handle.read()


def _manifest():
    """Return module.yaml parsed into a dict."""
    return yaml.safe_load(_read("module.yaml"))


class ModuleFilesTests(unittest.TestCase):
    """The README, module.yaml and the clone's other describing files agree."""

    def test_module_yaml_declares_every_contract_key(self):
        manifest = _manifest()
        missing = [key for key in CONTRACT_KEYS if key not in manifest]
        self.assertEqual(missing, [], f"module.yaml lacks {missing}")

    def test_cli_names_no_script_to_launch(self):
        cli = _manifest()["cli"]
        self.assertIsInstance(cli, dict)
        self.assertFalse(cli.get("main_script"), "the atlas is a page inside the desktop; nothing is launched")
        self.assertIs(cli.get("interactive"), False)

    def test_readme_version_is_the_module_yaml_version(self):
        found = README_VERSION.findall(_read("README.md"))
        self.assertEqual(len(found), 1, "README.md carries exactly one '| Version: X |' line")
        self.assertEqual(found[0], str(_manifest()["version"]))

    def test_claude_md_points_at_the_rules_for_this_module(self):
        self.assertTrue(os.path.isfile(os.path.join(REPO, "CLAUDE.md")), "CLAUDE.md is missing")
        text = _read("CLAUDE.md")
        for placeholder in TEMPLATE_PLACEHOLDERS:
            self.assertNotIn(placeholder, text, f"CLAUDE.md still carries the template placeholder {placeholder}")
        self.assertIn("/mnt/rip/vicarius_drive/CLAUDE.md", text)
        self.assertIn(REMOTE, text)
        self.assertIn(_manifest()["name"], text.splitlines()[0])
        self.assertNotIn(PRIVATE_PATH_PREFIX, text)


if __name__ == "__main__":
    unittest.main()
