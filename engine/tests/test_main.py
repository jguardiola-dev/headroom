"""Closing on purpose must leave nothing behind, even when a step of it fails."""

import argparse
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))

import courtesy  # noqa: E402
import limiter  # noqa: E402
import main  # noqa: E402
import panel  # noqa: E402


class CloseTest(unittest.TestCase):
    def run_and_close(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        runtime = Path(folder.name)
        sim = runtime / "sim.json"
        sim.write_text('{"cpu": 10, "ram": 20}', "utf-8")
        with mock.patch.object(panel, "Panel") as fake:
            fake.return_value.run = lambda: self.assertTrue((runtime / "endpoint.json").exists())
            main.run(argparse.Namespace(sim=sim, float=True), runtime)
        return runtime

    def test_a_clean_close(self):
        runtime = self.run_and_close()
        self.assertFalse((runtime / "endpoint.json").exists())
        self.assertTrue((runtime / "history.json").exists())
        self.assertFalse((runtime / "error.log").exists())

    def test_one_step_that_fails_does_not_stop_the_rest(self):
        with mock.patch.object(limiter.Limiter, "restore_all", side_effect=PermissionError), \
                mock.patch.object(courtesy.Courtesy, "lift") as lift:
            runtime = self.run_and_close()
        lift.assert_called()
        self.assertFalse((runtime / "endpoint.json").exists())
        self.assertTrue((runtime / "history.json").exists())


if __name__ == "__main__":
    unittest.main()
