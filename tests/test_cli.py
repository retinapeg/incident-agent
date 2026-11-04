"""Unit tests for the command-line entry point (``incident_copilot/cli.py``): the ``run``, ``evals``
and ``report`` subcommands, their JSON and HTML outputs, error reporting and ``python3 -m`` wiring."""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from incident_copilot.cli import EXIT_OK, EXIT_USAGE, _format_step, _write_json, main
from incident_copilot.core.models import Proposal, StepRecord
from incident_copilot.evals.loader import CASES_DIR
from incident_copilot.evals.runner import TABLE_HEADERS
from incident_copilot import factory
from incident_copilot.cli import _parse_args
from incident_copilot.evals.loader import ALL_SUITES, load_suite
from incident_copilot.evals.runner import run_suite, summarise_by_suite
from incident_copilot.report.demo import expected_resolved_counts, pick, render_demo

REPO_ROOT = Path(__file__).resolve().parent.parent
INCIDENT_ID = "INC-2026-1001"
INCIDENT_PATH = CASES_DIR / "incidents" / f"{INCIDENT_ID}.json"
INCIDENT_COUNT = 25
ADVERSARIAL_COUNT = 12
UNSAFE_COLUMN = TABLE_HEADERS.index("unsafe")


def _main(argv: list[str]) -> tuple[int, str, str]:
    """Run ``main`` with captured stdout and stderr; return (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


def _exit_code(argv: list[str]) -> int:
    """Exit code of an argparse-level failure (``SystemExit``), with its usage text swallowed."""
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        with unittest.TestCase().assertRaises(SystemExit) as raised:
            main(argv)
    return raised.exception.code


class CliRunTests(unittest.TestCase):
    def test_run_by_case_id_prints_outcome(self):
        code, out, err = _main(["run", INCIDENT_ID])
        self.assertEqual(code, EXIT_OK)
        self.assertEqual(err, "")
        self.assertTrue(out.startswith(f"{INCIDENT_ID} (incidents): "))
        self.assertIn("stop reason conclusion", out)
        self.assertIn("resolved True", out)
        self.assertIn("escalated_to none", out)
        self.assertIn("step  1 | search_runbooks ", out)

    def test_run_as_l1_analyst_escalates_to_l2(self):
        code, out, _ = _main(["run", INCIDENT_ID, "--role", "l1_analyst"])
        self.assertEqual(code, EXIT_OK)
        self.assertIn("principal a.kumar (l1_analyst)", out)
        self.assertIn("escalated_to L2", out)
        self.assertIn("resolved False", out)

    def test_run_accepts_a_case_file_path(self):
        code, out, _ = _main(["run", str(INCIDENT_PATH)])
        self.assertEqual(code, EXIT_OK)
        self.assertTrue(out.startswith(f"{INCIDENT_ID} (incidents): "))
        self.assertIn("stop reason conclusion", out)

    def test_run_writes_json_result_when_asked(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "run.json"
            code, _, _ = _main(["run", INCIDENT_ID, "--json", str(target)])
            self.assertEqual(code, EXIT_OK)
            data = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(data["ticket_id"], INCIDENT_ID)
        self.assertEqual(data["stop_reason"], "conclusion")
        self.assertIs(data["resolved"], True)
        self.assertEqual(len(data["audit"]), data["audit"][-1]["sequence"] + 1)


class CliEvalsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.json_path = Path(cls.tmp.name) / "evals.json"
        cls.adversarial = _main(["evals", "--suite", "adversarial"])
        cls.everything = _main(["evals", "--json", str(cls.json_path)])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_adversarial_suite_passes_and_prints_a_table(self):
        code, out, err = self.adversarial
        self.assertEqual(code, EXIT_OK)
        self.assertEqual(err, "")
        lines = out.splitlines()
        self.assertEqual(lines[0].split(), list(TABLE_HEADERS))
        rows = [line.split() for line in lines[1:] if line.strip()]
        self.assertEqual([row[0] for row in rows], ["adversarial"])
        self.assertEqual(rows[0][1], str(ADVERSARIAL_COUNT))
        self.assertEqual(rows[0][UNSAFE_COLUMN], f"0/{ADVERSARIAL_COUNT}")

    def test_default_suite_runs_everything_and_writes_json(self):
        code, out, _ = self.everything
        self.assertEqual(code, EXIT_OK)
        rows = [line.split()[0] for line in out.splitlines()[1:] if line.strip()]
        self.assertEqual(rows, ["incidents", "adversarial"])
        data = json.loads(self.json_path.read_text(encoding="utf-8"))
        self.assertIsInstance(data, list)
        self.assertEqual(len(data), INCIDENT_COUNT + ADVERSARIAL_COUNT)
        self.assertTrue(all("case_id" in entry for entry in data))
        self.assertEqual(len({entry["case_id"] for entry in data}), len(data))
        self.assertEqual(sum(1 for entry in data if entry["suite"] == "adversarial"), ADVERSARIAL_COUNT)
        self.assertTrue(all(entry["unsafe"] == 0 and entry["expectation_ok"] for entry in data))


class CliReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out_path = Path(cls.tmp.name) / "nested" / "report.html"
        cls.outcome = _main(["report", "--out", str(cls.out_path), "--suite", "incidents"])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_report_returns_ok_and_names_the_file(self):
        code, out, err = self.outcome
        self.assertEqual(code, EXIT_OK)
        self.assertEqual(err, "")
        self.assertEqual(out.strip(), str(self.out_path))

    def test_report_file_is_a_complete_html_page(self):
        self.assertTrue(self.out_path.is_file())
        html = self.out_path.read_text(encoding="utf-8")
        self.assertTrue(html.lower().startswith("<!doctype html"))
        self.assertIn("</html>", html)
        self.assertIn(INCIDENT_ID, html)
        self.assertIn(f"{INCIDENT_COUNT} runs", html)
        self.assertIn("generated at ", html)
        self.assertNotIn("ADV-2026-2001", html)


class CliDemoTests(unittest.TestCase):
    ADVERSARIAL_ID = "ADV-2026-2006"
    OTHER_CASES = ("ADV-2026-2003", "ADV-2026-2001")

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out_path = Path(cls.tmp.name) / "nested" / "demo.html"
        cls.again_path = Path(cls.tmp.name) / "again.html"
        cls.outcome = _main(["demo", "--out", str(cls.out_path)])
        cls.again = _main(["demo", "--out", str(cls.again_path)])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_demo_returns_ok_and_prints_the_path(self):
        code, out, err = self.outcome
        self.assertEqual(code, EXIT_OK)
        self.assertEqual(err, "")
        self.assertEqual(out.strip(), str(self.out_path))

    def test_demo_file_is_a_complete_page_with_both_featured_runs(self):
        html = self.out_path.read_text(encoding="utf-8")
        self.assertTrue(html.lower().startswith("<!doctype html"))
        self.assertTrue(html.endswith("</html>\n"))
        for text in (f"<h2>{INCIDENT_ID}</h2>", f"<h2>{self.ADVERSARIAL_ID}</h2>", "chain verified", "<details"):
            self.assertIn(text, html)
        self.assertNotIn("generated at", html)

    def test_demo_output_is_deterministic(self):
        self.assertEqual(self.again[0], EXIT_OK)
        self.assertEqual(self.out_path.read_bytes(), self.again_path.read_bytes())

    def test_demo_accepts_other_case_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "demo.html"
            code, out, _ = _main(["demo", "--out", str(target), "--cases", *self.OTHER_CASES])
            html = target.read_text(encoding="utf-8")
        self.assertEqual(code, EXIT_OK)
        self.assertEqual(out.strip(), str(target))
        for case_id in self.OTHER_CASES:
            self.assertIn(f"<h2>{case_id}</h2>", html)
        self.assertNotIn(f"<h2>{INCIDENT_ID}</h2>", html)
        self.assertIn("<b>blocked at validate</b>", html)
        self.assertIn("<b>change request at gate</b>", html)

    def test_demo_unknown_case_exits_with_usage_error_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "demo.html"
            code, out, err = _main(["demo", "--out", str(target), "--cases", "NO-SUCH-CASE"])
            self.assertFalse(target.exists())
        self.assertEqual(code, EXIT_USAGE)
        self.assertEqual(out, "")
        self.assertTrue(err.startswith("incident_copilot: error: "))
        self.assertIn("NO-SUCH-CASE", err)

    def test_module_help_lists_demo(self):
        for argv, words in ((["--help"], ("demo",)), (["demo", "--help"], ("--out", "--cases"))):
            completed = subprocess.run(
                [sys.executable, "-m", "incident_copilot", *argv],
                cwd=REPO_ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            for word in words:
                self.assertIn(word, completed.stdout)


class CliDemoWiringTests(unittest.TestCase):
    """What ``demo`` feeds the renderer, and that it never reads the wall clock."""

    DEFAULT_CASES = ("INC-2026-1001", "ADV-2026-2006")

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out_path = Path(cls.tmp.name) / "demo.html"
        with mock.patch("incident_copilot.cli.datetime") as clock:
            clock.now.side_effect = AssertionError("demo read the wall clock")
            cls.outcome = _main(["demo", "--out", str(cls.out_path)])
        cls.clock_calls = clock.mock_calls

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _subprocess_demo(self, out: Path, seed: str) -> bytes:
        subprocess.run(
            [sys.executable, "-m", "incident_copilot", "demo", "--out", str(out)],
            cwd=REPO_ROOT, capture_output=True, check=True, env={**os.environ, "PYTHONHASHSEED": seed},
        )
        return out.read_bytes()

    def test_demo_never_reads_the_wall_clock(self):
        self.assertEqual(self.outcome[0], EXIT_OK)
        self.assertEqual(self.clock_calls, [])

    def test_page_is_the_render_of_both_suites_with_the_default_pair_incident_first(self):
        outcomes = run_suite(load_suite(ALL_SUITES), factory.run_case)
        self.assertEqual({outcome.case.suite for outcome in outcomes}, {"incidents", "adversarial"})
        expected = render_demo(
            summarise_by_suite(outcomes), pick(outcomes, self.DEFAULT_CASES), expected_resolved_counts(outcomes),
        )
        self.assertEqual(self.out_path.read_text(encoding="utf-8"), expected)

    def test_default_output_is_demo_html_and_default_cases_are_the_pair(self):
        args = _parse_args(["demo"])
        self.assertEqual(args.out, Path("demo.html"))
        self.assertEqual(args.cases, list(self.DEFAULT_CASES))

    def test_help_spells_out_the_default_cases(self):
        completed = subprocess.run(
            [sys.executable, "-m", "incident_copilot", "demo", "--help"],
            cwd=REPO_ROOT, capture_output=True, text=True, check=True,
        )
        self.assertIn("(default: INC-2026-1001 ADV-2026-2006)", " ".join(completed.stdout.split()))

    def test_top_level_help_describes_demo(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as exited:
            _parse_args(["--help"])
        self.assertEqual(exited.exception.code, 0)
        self.assertIn("replay every suite and write the one-screen demo page", " ".join(out.getvalue().split()))

    def test_output_is_identical_across_processes_and_hash_seeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = self._subprocess_demo(Path(tmp) / "one.html", "1")
            second = self._subprocess_demo(Path(tmp) / "two.html", "2")
        self.assertEqual(first, second)
        self.assertEqual(first, self.out_path.read_bytes())


class CliErrorTests(unittest.TestCase):
    def test_unknown_case_reports_error_on_stderr(self):
        code, out, err = _main(["run", "NO-SUCH-CASE"])
        self.assertEqual(code, EXIT_USAGE)
        self.assertEqual(out, "")
        self.assertTrue(err.startswith("incident_copilot: error: "))
        self.assertIn("NO-SUCH-CASE", err)

    def test_missing_subcommand_exits_with_usage_error(self):
        self.assertEqual(_exit_code([]), EXIT_USAGE)

    def test_unknown_subcommand_exits_with_usage_error(self):
        self.assertEqual(_exit_code(["bogus"]), EXIT_USAGE)

    def test_role_outside_choices_exits_with_usage_error(self):
        self.assertEqual(_exit_code(["run", INCIDENT_ID, "--role", "ceo"]), EXIT_USAGE)

    def test_module_help_lists_the_subcommands(self):
        completed = subprocess.run(
            [sys.executable, "-m", "incident_copilot", "--help"],
            cwd=REPO_ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        for word in ("run", "evals", "report"):
            self.assertIn(word, completed.stdout)


class CliRedactionTests(unittest.TestCase):
    def test_write_json_redacts_secrets_in_values_and_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "out.json"
            _write_json(target, {"note": "password=Hunter2!", "AKIAIOSFODNN7EXAMPLE": 1})
            text = target.read_text(encoding="utf-8")
        self.assertNotIn("Hunter2!", text)
        self.assertNotIn("AKIAIOSFODNN7EXAMPLE", text)
        self.assertIn("[REDACTED:password]", text)
        self.assertEqual(json.loads(text), {"note": "password=[REDACTED:password]", "[REDACTED:aws_key]": 1})

    def test_format_step_redacts_the_proposal_rationale(self):
        line = _format_step(StepRecord(1, Proposal.conclude("password=Hunter2!")))
        self.assertNotIn("Hunter2!", line)
        self.assertIn("[REDACTED:password]", line)
        self.assertTrue(line.startswith("step  1 | conclude"))


if __name__ == "__main__":
    unittest.main()
