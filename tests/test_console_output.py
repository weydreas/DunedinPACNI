import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

path = Path(__file__).resolve().parents[1] / "scripts" / "console_output.py"
spec = importlib.util.spec_from_file_location("console_output", path)
console = importlib.util.module_from_spec(spec)
spec.loader.exec_module(console)


class ConsoleOutputTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = mock.patch.dict(os.environ, {"PACNI_VERBOSE": "0"})
        env.start()
        self.addCleanup(env.stop)

    def test_quiet_command_preserves_both_streams_and_unique_logs(self):
        args = [sys.executable, "-c", "import sys; print('RAWOUT'); print('RAWERR', file=sys.stderr)"]
        screen = io.StringIO()
        with mock.patch.object(sys, "stdout", screen):
            console.run_logged(args, self.root, "test")
            console.run_logged(args, self.root, "test")
        logs = list(self.root.glob("*.log"))
        self.assertEqual(len(logs), 2)
        for log in logs:
            data = log.read_text(encoding="utf-8")
            self.assertIn("RAWOUT\n", data)
            self.assertIn("RAWERR\n", data)
        self.assertNotIn("RAWOUT", screen.getvalue())
        self.assertNotIn("RAWERR", screen.getvalue())

    def test_failed_command_preserves_tail_and_does_not_repeat(self):
        args = [sys.executable, "-c", "import sys; print('last diagnostic'); sys.exit(7)"]
        with self.assertRaisesRegex(console.LoggedCommandError, "last diagnostic"):
            console.run_logged(args, self.root, "test")
        self.assertEqual(len(list(self.root.glob("*.log"))), 1)

    def test_verbose_mode_keeps_original_subprocess_behavior(self):
        with mock.patch.dict(os.environ, {"PACNI_VERBOSE": "1"}), \
             mock.patch.object(subprocess, "run") as run:
            console.run_logged(["dummy"], self.root, "test")
        run.assert_called_once_with(["dummy"], check=True)
        self.assertEqual(list(self.root.glob("*.log")), [])

    def test_log_open_failure_falls_back_once(self):
        with mock.patch.object(tempfile, "mkstemp", side_effect=OSError("disk full")), \
             mock.patch.object(subprocess, "run") as run:
            console.run_logged(["dummy"], self.root, "test")
        run.assert_called_once_with(["dummy"], check=True)

    def test_redirected_stream_never_gets_terminal_escape(self):
        stream = io.StringIO()
        frame = console.ConsoleFrame(stream)
        frame.show("Progress 25%")
        frame.close()
        self.assertEqual(stream.getvalue(), "Progress 25%\n")


if __name__ == "__main__":
    unittest.main()
