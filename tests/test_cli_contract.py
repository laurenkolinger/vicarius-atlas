"""
Module: tests/test_cli_contract.py
Purpose: pin the command lines of the three scripts the driver and a person run
         (prep_tools.py, atlasingest.py, atlascatalog.py): the flags each one
         lists, and the exit status 2 with a usage line for a call it cannot read.
         A flag that disappears breaks the driver's ingest stage, which builds
         these command lines itself.
Inputs:  none. Each script runs as a child process under this interpreter, with
         VICARIUS_3D_REGISTRY_ROOT at a temporary folder and no graphics card.
Outputs: unittest's report.

Run: cd <this module's folder> && /usr/bin/python3 -B -m unittest tests.test_cli_contract -q
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
USAGE_EXIT = 2
CHILD_TIMEOUT_S = 60
PREP_FLAGS = ("--apply", "--log", "--keep-parts", "--name-variant", "--rulings")
INGEST_FLAGS = ("folder", "--dry-run", "--apply", "--only-ids")
CATALOG_FLAGS = ("--nas-config", "--root", "--overrides", "--rulings", "--no-rulings", "--name-variant", "--dry-run")


class CliContractTests(unittest.TestCase):
    """Each script answers --help with its flags and refuses an unreadable call with status 2."""

    def setUp(self):
        self.registry_root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.registry_root)

    def _run(self, script, *args):
        """Run `script` from this folder with `args`; returns the finished process."""
        env = dict(os.environ, VICARIUS_3D_REGISTRY_ROOT=self.registry_root, CUDA_VISIBLE_DEVICES="")
        return subprocess.run([sys.executable, "-B", os.path.join(REPO, script), *args], env=env, cwd=REPO,
                              capture_output=True, text=True, timeout=CHILD_TIMEOUT_S)

    def _assert_help_lists(self, script, flags):
        """--help exits 0 and names every one of `flags`."""
        result = self._run(script, "--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        for flag in flags:
            self.assertIn(flag, result.stdout, f"{script} --help no longer lists {flag}")

    def _assert_usage_error(self, script, *args):
        """A call the parser cannot read exits 2, prints a usage line and writes nothing to the registry folder."""
        result = self._run(script, *args)
        self.assertEqual(result.returncode, USAGE_EXIT, result.stderr)
        self.assertIn("usage", result.stderr)
        self.assertEqual(os.listdir(self.registry_root), [], "a refused call must write nothing")

    def test_prep_tools_help_lists_its_flags(self):
        self._assert_help_lists("prep_tools.py", PREP_FLAGS)

    def test_atlasingest_help_lists_its_flags(self):
        self._assert_help_lists("atlasingest.py", INGEST_FLAGS)

    def test_atlascatalog_help_lists_its_flags(self):
        self._assert_help_lists("atlascatalog.py", CATALOG_FLAGS)

    def test_prep_tools_without_a_folder_exits_2(self):
        self._assert_usage_error("prep_tools.py")

    def test_atlasingest_without_a_folder_exits_2(self):
        self._assert_usage_error("atlasingest.py")

    def test_atlascatalog_unknown_flag_exits_2(self):
        self._assert_usage_error("atlascatalog.py", "--no-such-flag")


if __name__ == "__main__":
    unittest.main()
