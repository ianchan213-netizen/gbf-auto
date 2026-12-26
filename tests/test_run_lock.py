"""Exercise the same lease from independent processes without browser access."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from run_lock import InputBusy, InputLease


class InputLeaseTests(unittest.TestCase):
    def test_other_process_cannot_take_lease_until_released(self):
        code = """
import sys
from run_lock import InputLease, InputBusy
try:
    with InputLease(sys.argv[1]):
        pass
except InputBusy:
    sys.exit(23)
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.lock"

            def child():
                return subprocess.run(
                    [sys.executable, "-c", code, str(path)],
                    cwd=Path(__file__).resolve().parents[1],
                    capture_output=True, timeout=10,
                ).returncode

            with InputLease(path):
                self.assertEqual(child(), 23)
                with self.assertRaises(InputBusy):
                    with InputLease(path):
                        pass
            self.assertEqual(child(), 0)
            self.assertTrue(path.exists())

    def test_exception_releases_lease(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.lock"
            with self.assertRaises(ValueError):
                with InputLease(path):
                    raise ValueError()
            with InputLease(path):
                pass
