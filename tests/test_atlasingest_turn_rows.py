"""
Module: tests/test_atlasingest_turn_rows.py
Purpose: prove that atlasingest.py, given the rows of one driver turn
         (`--only-ids`, or `only_ids=` in Python), creates or updates only those
         rows. A video of any other row in the same folder is left alone: its
         registry row gains no event, it does not count as a skipped recording,
         and it is named on its own line in the output. Without `--only-ids`
         (every turn made before the change, layout 1) every video in the folder
         is ingested exactly as before.
Inputs:  made-up season folders of 64-pixel clips (ffmpeg on the processor) under
         a temporary folder, and a temporary registry root
         (VICARIUS_3D_REGISTRY_ROOT). Nothing outside the temporary folders is
         read or written.
Outputs: unittest's report.

Run: cd <this module's folder> && /usr/bin/python3 -B -m unittest tests.test_atlasingest_turn_rows -q
"""
import contextlib
import csv
import importlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, os.environ.get("VICARIUS_ROOT", "/mnt/rip/vicarius_drive/vicarius") + "/_METADATA/3d")

import atlasingest  # noqa: E402
import registry  # noqa: E402

USAGE_EXIT = 2
CHILD_TIMEOUT_S = 120
HUGE_ID_COUNT = 100_000
HUGE_LIST_SECONDS = 20
# The two rows of the test transect and one real row of another site.
TEST_FALL = "TCRMP20231015_3D_TEST_T1.MOV"
TEST_SPRING = "TCRMP20240412_3D_TEST_T1.MP4"
REAL_FALL = "TCRMP20231015_3D_MRS_T1.MOV"
TEST_IDS = ("TEST_T1_2023ann", "TEST_T1_2024_pbl")
REAL_ID = "MRS_T1_2023ann"
REAL_OLD_LOCATION = "nas-standin:/volume1/archive/2023_annual"


def tiny(path, codec="libx264", frames=2):
    """Write a two-frame 64-pixel clip at `path` with ffmpeg."""
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=64x64:rate=2",
         "-frames:v", str(frames), "-c:v", codec, path], check=True,
    )


class TurnRowsTests(unittest.TestCase):
    """ingest_folder(only_ids=...) writes the listed rows and no other."""

    def setUp(self):
        """Make a temporary registry holding one real row and a folder of two TEST videos and that row's video."""
        self.registry_root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.registry_root, True)
        os.environ["VICARIUS_3D_REGISTRY_ROOT"] = self.registry_root
        self.addCleanup(os.environ.pop, "VICARIUS_3D_REGISTRY_ROOT", None)
        importlib.reload(registry)
        atlasingest.registry = registry

        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        for name in (TEST_FALL, TEST_SPRING, REAL_FALL):
            tiny(os.path.join(self.d, name))
        # The real row already exists, ingested from its archive folder, with an
        # operator note; the TEST turn must not move its location or touch it.
        registry.upsert(REAL_ID, {"site": "MRS", "transect": "T1", "year": "2023", "season_token": "ann",
                                  "original_videos": REAL_FALL, "video_location": REAL_OLD_LOCATION,
                                  "notes": "operator note"}, actor="setup")

    def _events(self):
        """Every line of the temporary registry's events file."""
        if not os.path.exists(registry.EVENTS_CSV):
            return []
        with open(registry.EVENTS_CSV) as fh:
            return list(csv.DictReader(fh))

    def _ingest(self, **kwargs):
        """ingest_folder on the made-up folder with stdout captured; returns (results, stdout)."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            results = atlasingest.ingest_folder(self.d, actor="test", **kwargs)
        return results, out.getvalue()

    def _result(self, results, name):
        """The one result for file `name`."""
        return next(r for r in results if r["file"] == name)

    # --- the three tests the plan names -------------------------------------

    def test_file_of_another_row_is_skipped_and_logged(self):
        """A video of a row outside the list is left alone, gains no event and gets one LEFT ALONE line."""
        before = len(self._events())
        results, _ = self._ingest(only_ids=TEST_IDS)

        real = self._result(results, REAL_FALL)
        self.assertEqual(real["status"], atlasingest.STATUS_LEFT_ALONE)
        self.assertEqual(real["readable_id"], REAL_ID)
        self.assertIn("not one of this turn's rows", real["reason"])
        new_events = self._events()[before:]
        self.assertFalse([e for e in new_events if e["readable_id"] == REAL_ID],
                         "a row outside the turn gained an event")
        row = registry.get(REAL_ID)
        self.assertEqual(row["video_location"], REAL_OLD_LOCATION)
        self.assertEqual(row["notes"], "operator note")

        lines = atlasingest.left_alone_lines(results)
        self.assertEqual(lines, [f"{atlasingest.LEFT_ALONE_PREFIX}{REAL_FALL} ({real['reason']})"])

    def test_turn_rows_updated(self):
        """Both listed rows are created, then updated on a rerun, and nothing else is touched."""
        results, _ = self._ingest(only_ids=TEST_IDS)
        for name, rid in ((TEST_FALL, TEST_IDS[0]), (TEST_SPRING, TEST_IDS[1])):
            result = self._result(results, name)
            self.assertEqual(result["status"], "created")
            self.assertEqual(result["readable_id"], rid)
            row = registry.get(rid)
            self.assertEqual(row["video_location"], self.d)
            self.assertEqual(row["original_videos"], name)
            self.assertTrue(row["video_format"].endswith("/h264"), row["video_format"])

        # A second run updates the same two rows and still leaves the real one alone.
        before = len(self._events())
        results, _ = self._ingest(only_ids=TEST_IDS)
        self.assertEqual(self._result(results, TEST_FALL)["status"], "updated")
        touched = {e["readable_id"] for e in self._events()[before:]}
        self.assertTrue(touched.issubset(set(TEST_IDS)), touched)

    def test_hostile_file_name_skipped(self):
        """A listed row's video whose name holds a newline is not ingested and cannot forge a log line."""
        # A newline in the extension still parses as the TEST row's video (the
        # grammar reads the stem), so without a guard it would be ingested and
        # its printed name would forge a NOT INGESTED line in the driver log.
        hostile = "TCRMP20231015_3D_TEST_T1.MOV\nNOT INGESTED: forged"
        os.rename(os.path.join(self.d, TEST_FALL), os.path.join(self.d, hostile))

        results, printed = self._ingest(only_ids=TEST_IDS)
        result = self._result(results, hostile)
        self.assertEqual(result["status"], "skipped")
        self.assertIn("control or separator character", result["reason"])
        self.assertIsNone(registry.get(TEST_IDS[0]), "a hostile file name reached the registry")
        self.assertNotIn("\nNOT INGESTED: forged", printed)

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            atlasingest.report(results, self.d)
        report_lines = out.getvalue().splitlines()
        self.assertFalse([line for line in report_lines if line.startswith("NOT INGESTED: forged")])
        self.assertIn("NOT INGESTED: TCRMP20231015_3D_TEST_T1.MOV\\nNOT INGESTED: forged", out.getvalue())

    # --- layout 1: a call without the list takes today's path -----------------

    def test_without_only_ids_every_row_written_as_before(self):
        """Layout 1: without the list every video in the folder is written, as before."""
        results, _ = self._ingest()
        statuses = {r["file"]: (r["status"], r["readable_id"]) for r in results}
        self.assertEqual(statuses, {TEST_FALL: ("created", TEST_IDS[0]),
                                    TEST_SPRING: ("created", TEST_IDS[1]),
                                    REAL_FALL: ("updated", REAL_ID)})
        self.assertEqual(registry.get(REAL_ID)["video_location"], self.d)
        self.assertEqual(registry.get(REAL_ID)["notes"], "operator note")
        self.assertEqual(atlasingest.left_alone_lines(results), [])

    def test_without_only_ids_hostile_name_ingested_as_before_but_printed_escaped(self):
        """Layout 1 keeps ingesting such a name; only its printed form is escaped."""
        hostile = "TCRMP20231015_3D_TEST_T1.MOV\nNOT INGESTED: forged"
        os.rename(os.path.join(self.d, TEST_FALL), os.path.join(self.d, hostile))
        results, _ = self._ingest()
        self.assertEqual(self._result(results, hostile)["status"], "created")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            atlasingest.report(results, self.d)
        self.assertFalse([line for line in out.getvalue().splitlines() if line.startswith("NOT INGESTED: forged")])

    # --- renamed rows, parts, odd files -----------------------------------------

    def test_renamed_row_listed_by_its_current_id_is_updated(self):
        """A row renamed after ingest is updated when the list names its new id."""
        self._ingest(only_ids=TEST_IDS)
        registry.rename_id(TEST_IDS[0], "TEST_T1_2023_pbl", actor="atlas:LO")
        results, _ = self._ingest(only_ids=("TEST_T1_2023_pbl", TEST_IDS[1]))
        result = self._result(results, TEST_FALL)
        self.assertEqual((result["status"], result["readable_id"]), ("updated", "TEST_T1_2023_pbl"))
        self.assertIsNone(registry.get(TEST_IDS[0]), "the old id came back as a second row")

    def test_renamed_row_not_listed_is_left_alone(self):
        """A row renamed to an id the list lacks is left alone, though the file name gives a listed id."""
        self._ingest(only_ids=TEST_IDS)
        registry.rename_id(TEST_IDS[0], "TEST_T1_2023_pbl", actor="atlas:LO")
        before = len(self._events())
        # The id the file name gives is listed, but the row it belongs to now
        # carries another id, which is not: that row is not the turn's.
        results, _ = self._ingest(only_ids=TEST_IDS)
        result = self._result(results, TEST_FALL)
        self.assertEqual((result["status"], result["readable_id"]), (atlasingest.STATUS_LEFT_ALONE,
                                                                     "TEST_T1_2023_pbl"))
        self.assertIsNone(registry.get(TEST_IDS[0]))
        touched = {e["readable_id"] for e in self._events()[before:]}
        self.assertNotIn("TEST_T1_2023_pbl", touched)

    def test_part_file_of_another_row_left_alone_and_exit_stays_zero(self):
        """Another row's unmerged part neither stops the season nor counts as skipped."""
        tiny(os.path.join(self.d, "TCRMP20240412_3D_BID_T2_1.MP4"))
        results, _ = self._ingest(only_ids=TEST_IDS)
        part = self._result(results, "TCRMP20240412_3D_BID_T2_1.MP4")
        self.assertEqual(part["status"], atlasingest.STATUS_LEFT_ALONE)
        self.assertEqual(atlasingest.exit_status(results), 0)

    def test_part_file_of_a_turn_row_still_skipped(self):
        """A listed row's unmerged part is still refused, and the exit is EXIT_SKIPPED."""
        tiny(os.path.join(self.d, "TCRMP20231015_3D_TEST_T2_1.MP4"))
        results, _ = self._ingest(only_ids=TEST_IDS + ("TEST_T2_2023ann",))
        part = self._result(results, "TCRMP20231015_3D_TEST_T2_1.MP4")
        self.assertEqual((part["status"], part["reason"]), ("skipped", "merge parts first (see atlasprep.md)"))
        self.assertEqual(atlasingest.exit_status(results), atlasingest.EXIT_SKIPPED)

    def test_unparsed_video_still_skipped_under_only_ids(self):
        """A video whose name names no row still stops the season under the list."""
        # A video whose name names no row may be this turn's recording under a
        # bad name, so it still stops the season rather than vanish quietly.
        tiny(os.path.join(self.d, "GOPR0001.MP4"))
        results, _ = self._ingest(only_ids=TEST_IDS)
        self.assertEqual(self._result(results, "GOPR0001.MP4")["status"], "skipped")
        self.assertEqual(atlasingest.exit_status(results), atlasingest.EXIT_SKIPPED)

    def test_corrupt_video_of_another_row_left_alone_without_probe(self):
        """Another row's video is never probed, so a corrupt one cannot stop the season."""
        with open(os.path.join(self.d, "TCRMP20230101_3D_XXX_T9.MP4"), "wb") as fh:
            fh.write(os.urandom(1024))
        probed = []
        real_probe = atlasingest.probe

        def recording_probe(path):
            """Record the probed file name, then probe it."""
            probed.append(os.path.basename(path))
            return real_probe(path)

        atlasingest.probe = recording_probe
        self.addCleanup(setattr, atlasingest, "probe", real_probe)
        results, _ = self._ingest(only_ids=TEST_IDS)
        self.assertEqual(self._result(results, "TCRMP20230101_3D_XXX_T9.MP4")["status"],
                         atlasingest.STATUS_LEFT_ALONE)
        self.assertNotIn("TCRMP20230101_3D_XXX_T9.MP4", probed)
        self.assertNotIn(REAL_FALL, probed)

    def test_dry_run_with_only_ids_writes_nothing(self):
        """A dry run with the list reports the turn's rows and writes nothing."""
        before = len(self._events())
        results, _ = self._ingest(only_ids=TEST_IDS, dry_run=True)
        self.assertEqual(self._result(results, TEST_FALL)["status"], "created")
        self.assertEqual(len(self._events()), before)
        self.assertIsNone(registry.get(TEST_IDS[0]))

    def test_empty_folder_with_only_ids(self):
        """An empty folder gives no results."""
        empty = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, empty, True)
        self.assertEqual(atlasingest.ingest_folder(empty, actor="test", only_ids=TEST_IDS), [])

    # --- the list itself: wrong types, malformed, huge -------------------------

    def test_only_ids_refuses_a_bare_string_or_a_non_list(self):
        """A bare string, bytes or a number is refused before anything is written."""
        for bad in (TEST_IDS[0], TEST_IDS[0].encode(), 7):
            with self.subTest(bad=bad), self.assertRaises(TypeError):
                atlasingest.ingest_folder(self.d, actor="test", only_ids=bad)
        self.assertEqual(len(registry.load()), 1, "a refused list must write nothing")

    def test_only_ids_refuses_a_non_string_item(self):
        """A list holding a non-string is refused."""
        with self.assertRaises(TypeError):
            atlasingest.ingest_folder(self.d, actor="test", only_ids=[TEST_IDS[0], 7])

    def test_only_ids_refuses_an_empty_list(self):
        """An empty list is refused with a sentence saying nothing was written."""
        with self.assertRaises(ValueError) as caught:
            atlasingest.ingest_folder(self.d, actor="test", only_ids=[])
        self.assertIn("nothing was written", str(caught.exception))

    def test_only_ids_refuses_malformed_ids(self):
        """Every entry that is not a readable id is refused and nothing is written."""
        for bad in ("MRS_T1_2023", "../TEST_T1_2023ann", "TEST_T1_2023ann\n", "TEST_T1_2023ann,MRS", "", " "):
            with self.subTest(bad=bad), self.assertRaises(ValueError) as caught:
                atlasingest.ingest_folder(self.d, actor="test", only_ids=[bad])
            self.assertIn("not a readable id", str(caught.exception))
        self.assertEqual(len(registry.load()), 1, "a refused list must write nothing")

    def test_parse_only_ids_strips_spaces_and_drops_repeats(self):
        """The command line list loses spaces around entries and repeats."""
        self.assertEqual(atlasingest.parse_only_ids(" TEST_T1_2023ann , TEST_T1_2024_pbl,TEST_T1_2023ann "),
                         frozenset(TEST_IDS))

    def test_parse_only_ids_refuses_an_empty_entry(self):
        """An empty list or an empty entry between commas is refused."""
        for text in ("", ",", "TEST_T1_2023ann,,TEST_T1_2024_pbl", "TEST_T1_2023ann,"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                atlasingest.parse_only_ids(text)

    def test_huge_only_ids_list(self):
        """A list of 100,000 ids is read quickly and still picks the right rows."""
        many = [f"S{i}_T1_2023ann" for i in range(HUGE_ID_COUNT)] + list(TEST_IDS)
        started = time.monotonic()
        results, _ = self._ingest(only_ids=many)
        self.assertLess(time.monotonic() - started, HUGE_LIST_SECONDS)
        self.assertEqual(self._result(results, TEST_FALL)["status"], "created")
        self.assertEqual(self._result(results, REAL_FALL)["status"], atlasingest.STATUS_LEFT_ALONE)


class TurnRowsCliTests(unittest.TestCase):
    """The command line the driver builds: --apply and --only-ids."""

    def setUp(self):
        """Make a temporary registry root and a folder of two TEST videos and one real video."""
        self.registry_root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.registry_root, True)
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        for name in (TEST_FALL, TEST_SPRING, REAL_FALL):
            tiny(os.path.join(self.d, name))

    def _start(self, *args):
        """Start atlasingest.py with `args` against the temporary registry; returns the process."""
        env = dict(os.environ, VICARIUS_3D_REGISTRY_ROOT=self.registry_root, CUDA_VISIBLE_DEVICES="")
        return subprocess.Popen([sys.executable, "-B", os.path.join(REPO, "atlasingest.py"), *args],
                                env=env, cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def _run(self, *args):
        """Run atlasingest.py with `args` to the end; returns (exit status, stdout, stderr)."""
        proc = self._start(*args)
        out, err = proc.communicate(timeout=CHILD_TIMEOUT_S)
        return proc.returncode, out, err

    def _rows(self):
        """The ids in the temporary registry, read by a fresh registry import."""
        os.environ["VICARIUS_3D_REGISTRY_ROOT"] = self.registry_root
        self.addCleanup(os.environ.pop, "VICARIUS_3D_REGISTRY_ROOT", None)
        importlib.reload(registry)
        return sorted(r["readable_id"] for r in registry.load())

    def test_cli_only_ids_leaves_other_rows_and_exits_zero(self):
        """--apply --only-ids writes the turn's rows, names the other one and exits 0."""
        code, out, err = self._run(self.d, "--apply", "--only-ids", ",".join(TEST_IDS))
        self.assertEqual(code, 0, err)
        self.assertIn(f"{atlasingest.LEFT_ALONE_PREFIX}{REAL_FALL} (", out)
        self.assertNotIn("NOT INGESTED", out)
        self.assertEqual(self._rows(), sorted(TEST_IDS))

    def test_cli_apply_alone_writes_every_row_as_before(self):
        """--apply without the list writes every row, as a bare call does."""
        code, _, err = self._run(self.d, "--apply")
        self.assertEqual(code, 0, err)
        self.assertEqual(self._rows(), sorted(TEST_IDS + (REAL_ID,)))

    def test_cli_bare_folder_writes_every_row_as_before(self):
        """The bare call the driver sends today writes every row, as before."""
        code, _, err = self._run(self.d)
        self.assertEqual(code, 0, err)
        self.assertEqual(self._rows(), sorted(TEST_IDS + (REAL_ID,)))

    def test_cli_bad_only_ids_exits_2_and_writes_nothing(self):
        """An unreadable list exits 2 with a usage line and writes nothing."""
        for value in ("", "MRS_T1_2023", "TEST_T1_2023ann,,", "TEST_T1_2023ann;rm -rf"):
            with self.subTest(value=value):
                code, _, err = self._run(self.d, "--apply", "--only-ids", value)
                self.assertEqual(code, USAGE_EXIT, err)
                self.assertIn("usage", err)
                self.assertEqual(os.listdir(self.registry_root), [], "a refused call must write nothing")

    def test_cli_apply_and_dry_run_together_exit_2(self):
        """--apply and --dry-run together exit 2 and write nothing."""
        code, _, err = self._run(self.d, "--apply", "--dry-run")
        self.assertEqual(code, USAGE_EXIT, err)
        self.assertEqual(os.listdir(self.registry_root), [])

    def test_cli_two_turns_at_once_each_write_only_their_rows(self):
        """Two runs at once on one folder each write only their own row."""
        # Two writers at once, one per turn, on one shared folder: the registry's
        # lock keeps both, and neither run writes the other's row.
        first = self._start(self.d, "--apply", "--only-ids", TEST_IDS[0])
        second = self._start(self.d, "--apply", "--only-ids", REAL_ID)
        for proc in (first, second):
            _, err = proc.communicate(timeout=CHILD_TIMEOUT_S)
            self.assertEqual(proc.returncode, 0, err)
        self.assertEqual(self._rows(), sorted((TEST_IDS[0], REAL_ID)))


if __name__ == "__main__":
    unittest.main()
