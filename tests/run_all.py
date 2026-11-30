#!/usr/bin/env python3
"""Run every local requirement test, even when an earlier suite fails."""
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest
from support import ROOT, build_probe
import cli_test
import shell_test


class RecordedResult(unittest.TextTestResult):
    def __init__(self, *args):
        super().__init__(*args)
        self.records = []

    def addSuccess(self, test):
        super().addSuccess(test)
        self.records.append({"test": test.id(), "status": "passed"})

    def addFailure(self, test, error):
        super().addFailure(test, error)
        self.records.append({"test": test.id(), "status": "failed", "detail": self._exc_info_to_string(error, test)})

    def addError(self, test, error):
        super().addError(test, error)
        self.records.append({"test": test.id(), "status": "error", "detail": self._exc_info_to_string(error, test)})

    def addSubTest(self, test, subtest, error):
        super().addSubTest(test, subtest, error)
        if error:
            self.records.append({"test": test.id(), "subtest": str(subtest), "status": "failed",
                                 "detail": self._exc_info_to_string(error, test)})


def main():
    subprocess.run(["make", "-j4"], cwd=ROOT, check=True)
    build_probe()
    sources = sorted([*(ROOT / "lib").rglob("*.cc"), *(ROOT / "lib").rglob("*.h"),
                      *(ROOT / "src").glob("*"), *(ROOT / "tools").glob("*")])
    before = {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sources if p.is_file()}
    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromModule(m) for m in (cli_test, shell_test))
    stream = io.StringIO()
    result = unittest.TextTestRunner(stream=stream, verbosity=2, resultclass=RecordedResult).run(suite)
    # Keep and run the existing 25 Bonus 1 cases; do not duplicate or edit them.
    legacy = subprocess.run(["make", "-C", "Relasaurus", "test"], cwd=ROOT, capture_output=True, text=True)
    after = {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sources if p.is_file()}
    report = {"tests_run": result.testsRun, "failure_events": len(result.failures), "errors": len(result.errors),
              "records": result.records, "legacy_25_cases_exit_code": legacy.returncode,
              "production_sources_unchanged_during_tests": before == after,
              "external_requirements": ["Five supplied M1 traces", "Twenty supplied M4 queries and data",
                                         "Hidden 25 integration queries, data and OpenStack PostgreSQL"],
              "note": "Local suite results do not certify unavailable instructor workloads or total process memory."}
    (ROOT / "tests/results.json").write_text(json.dumps(report, indent=2) + "\n")
    (ROOT / "tests/results.txt").write_text(stream.getvalue() + "\n--- Existing Bonus 1 suite ---\n" + legacy.stdout + legacy.stderr)
    print(stream.getvalue())
    print(f"Existing 25-case Bonus 1 suite exit code: {legacy.returncode}")
    print("Full results: tests/results.json and tests/results.txt")
    return 0 if result.wasSuccessful() and legacy.returncode == 0 and before == after else 1


if __name__ == "__main__":
    raise SystemExit(main())
