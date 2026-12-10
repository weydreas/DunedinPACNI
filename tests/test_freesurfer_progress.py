"""Synthetic status logs only; never use patient scans in regression tests."""
import importlib.util
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

path = Path(__file__).resolve().parents[1] / "scripts" / "freesurfer_progress.py"
spec = importlib.util.spec_from_file_location("progress", path)
progress = importlib.util.module_from_spec(spec)
spec.loader.exec_module(progress)

BASE = datetime(2026, 1, 1, 23, 55, tzinfo=timezone.utc)
STAGES = [("MotionCor", 1), ("Talairach", 2), ("CA Normalize", 30),
          ("CA Reg", 60), ("SubCort Seg", 360), ("Fill", 600),
          ("Tessellate lh", 601), ("Tessellate rh", 601),
          ("Fix Topology lh", 610), ("Fix Topology rh", 610),
          ("Sphere lh", 720), ("Sphere rh", 720), ("ASeg Stats", 890)]


def stamp(seconds):
    return (BASE + timedelta(seconds=seconds)).strftime("%a %b %d %H:%M:%S UTC %Y")


class ProgressTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.subjects = self.root / "freesurfer"
        self.history = self.root / "progress-history"

    def log(self, name="pacni_reference", stages=STAGES, finish=True, done=True, extra=""):
        folder = self.subjects / name
        scripts = folder / "scripts"
        scripts.mkdir(parents=True, exist_ok=True)
        text = "status file for recon-all\n" + stamp(0) + "\n"
        text += "".join("#@# " + n + " " + stamp(t) + "\n" for n, t in stages)
        if finish:
            text += "recon-all -s SECRET_PATIENT finished without error at " + stamp(900) + "\n"
        (scripts / "recon-all-status.log").write_text(text + extra, encoding="utf-8")
        if done:
            (scripts / "recon-all.done").touch()
        (scripts / "build-stamp.txt").write_text("freesurfer-linux-test-7.4.1\n")
        return folder

    def test_import_persists_anonymous_deduplicated_sample_across_midnight(self):
        folder = self.log()
        first = progress.collect(self.subjects, self.history)
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0]["total"], 900)
        self.assertEqual(first[0]["stages"][7], ["Tessellate rh", 601])
        self.assertEqual(first, progress.collect(self.subjects, self.history))
        stored = next(self.history.glob("*.json")).read_text()
        for value in ("SECRET_PATIENT", "pacni_reference", "2026", "UTC"):
            self.assertNotIn(value, stored)
        # Reference survives loss/archiving of raw status log.
        (folder / "scripts" / "recon-all-status.log").unlink()
        self.assertEqual(first, progress.collect(self.subjects, self.history))

    def test_weights_follow_historical_time_not_number_of_stages(self):
        ref = progress.sample(progress.read_status(self.log()))
        current = progress.read_status(self.log("pacni_current", STAGES[:4], False, False))
        estimate = progress.estimate(current, [ref], BASE + timedelta(seconds=60))
        self.assertAlmostEqual(estimate["percent"], 100 * 60 / 900)
        self.assertEqual(estimate["remaining"], 840)
        self.assertEqual(estimate["groups"][0], 100)
        self.assertEqual(estimate["groups"][2], 0)
        later = progress.estimate(current, [ref], BASE + timedelta(seconds=160))
        self.assertGreater(later["percent"], estimate["percent"])
        self.assertEqual(later["remaining"], 740)

    def test_overrun_never_creates_false_completion(self):
        ref = progress.sample(progress.read_status(self.log()))
        current = progress.read_status(self.log("pacni_current", STAGES[:4], False, False))
        result = progress.estimate(current, [ref], BASE + timedelta(seconds=9000))
        self.assertTrue(result["overrun"])
        self.assertLess(result["percent"], 40)
        self.assertGreater(result["remaining"], 0)
        self.assertIn("ETA may slip", progress.render(current, [ref], BASE + timedelta(seconds=9000)))

    def test_no_history_no_percentage_or_eta(self):
        status = progress.read_status(self.log("pacni_current", STAGES[:4], False, False))
        self.assertIsNone(progress.estimate(status, []))
        self.assertIn("unavailable", progress.render(status, []))

    def test_incomplete_or_resumed_runs_never_enter_history(self):
        self.log("pacni_incomplete", STAGES[:4], False, False)
        self.log("pacni_no_done", done=False)
        self.log("pacni_repeat", STAGES[:3] + [STAGES[2]] + STAGES[3:])
        self.log("pacni_restarted", extra=stamp(901) + "\n#@# MotionCor " + stamp(902) + "\n")
        self.assertEqual(progress.collect(self.subjects, self.history), [])

    def test_success_requires_done_marker_and_finish_line(self):
        status = progress.read_status(self.log())
        self.assertEqual(progress.estimate(status, [])["percent"], 100)
        other = progress.read_status(self.log("pacni_pending", finish=False))
        self.assertFalse(other["success"])

    def test_failed_log_never_trains_or_reports_success(self):
        folder = self.log(finish=False, extra="recon-all exited with ERRORS at " + stamp(901) + "\n")
        status = progress.read_status(folder)
        self.assertTrue(status["failed"])
        self.assertIsNone(progress.sample(status))
        self.assertIsNone(progress.estimate(status, []))

    def test_unmatched_version_and_unknown_stage_fail_closed(self):
        ref = progress.sample(progress.read_status(self.log()))
        current = progress.read_status(self.log("pacni_current", STAGES[:4], False, False))
        current["version"] = "freesurfer-other"
        self.assertIsNone(progress.estimate(current, [ref]))
        folder = self.log("pacni_unknown", STAGES[:4] + [("secret name", 61)], False, False)
        status = progress.read_status(folder)
        self.assertIsNone(progress.estimate(status, [ref]))
        self.assertNotIn("secret name", progress.render(status, [ref]))

    def test_windows_inaccessible_fsaverage_is_filtered_before_stat(self):
        folder = self.log()
        atlas = self.subjects / "fsaverage"
        atlas.mkdir()
        original = Path.is_dir

        def guarded(path):
            if path.name == "fsaverage":
                error = OSError(13, "Windows cannot access Linux atlas link")
                error.winerror = 1920
                raise error
            return original(path)

        with mock.patch.object(Path, "is_dir", guarded):
            self.assertEqual(progress.subjects_in(self.subjects), [folder])
            self.assertEqual(progress.select_subject(self.subjects, folder.name), folder)
            self.assertEqual(len(progress.collect(self.subjects, self.history)), 1)

    def test_auto_selection_rejects_multiple_and_traversal(self):
        folder = self.log("pacni_current", STAGES[:4], False, False)
        (folder / "scripts" / "IsRunning.lh+rh").touch()
        self.assertEqual(progress.select_subject(self.subjects), folder)
        other = self.log("pacni_other", STAGES[:4], False, False)
        (other / "scripts" / "IsRunning.lh").touch()
        with self.assertRaises(ValueError):
            progress.select_subject(self.subjects)
        with self.assertRaises(ValueError):
            progress.select_subject(self.subjects, "../pacni_other")
        self.assertEqual(progress.select_subject(self.subjects, folder.name), folder)

    def test_poll_retries_after_transient_read_and_history_error(self):
        folder = self.log()
        ref = progress.sample(progress.read_status(folder))
        current = progress.read_status(self.log("pacni_current", STAGES[:4], False, False))
        records, messages = [ref], []
        with mock.patch.object(progress, "collect", side_effect=[OSError(13, "Access denied"), []]), \
             mock.patch.object(progress, "read_status", side_effect=[OSError(13, "Access denied"), current]):
            self.assertIsNone(progress.poll(folder, self.subjects, self.history, records, output=messages.append))
            self.assertEqual(progress.poll(folder, self.subjects, self.history, records, output=messages.append), current)
        self.assertEqual(records, [ref])
        self.assertTrue(any("errno=13" in m and "will retry" in m for m in messages))
        self.assertTrue(any("FreeSurfer total" in m for m in messages))

    def test_cache_write_failure_keeps_reference_in_memory(self):
        self.log()
        with mock.patch.object(progress, "save_sample", side_effect=OSError(13, "Access denied")), \
             mock.patch.object(progress, "emit"):
            records = progress.collect(self.subjects, self.history)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["total"], 900)

    def test_observer_failure_never_blocks_or_hides_recon_exception(self):
        folder = self.log()
        with mock.patch.object(progress, "collect", side_effect=OSError("bad cache")), \
             mock.patch.object(progress, "emit"):
            with self.assertRaisesRegex(RuntimeError, "recon failed"):
                with progress.track(folder, self.subjects):
                    raise RuntimeError("recon failed")
            with progress.track(folder, self.subjects):
                pass
        self.assertTrue(list(self.history.glob("*.json")))


if __name__ == "__main__":
    unittest.main()
