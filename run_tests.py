"""Common test runner executing all Web/Backend Python tests and Android Flutter tests.

Usage:
    .venv\\Scripts\\python.exe run_tests.py
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional


ROOT_DIR = Path(__file__).resolve().parent
BACKEND_DIR = ROOT_DIR / "backend"
FLUTTER_TEST_DIR = ROOT_DIR / "test"


@dataclass
class SuiteResult:
    platform: str
    name: str
    passed: bool
    duration_sec: float
    summary: str
    output: str = ""


def _resolve_flutter_executable() -> Optional[str]:
    """Locate the Flutter CLI executable across PATH and common Windows install locations."""
    for candidate in ("flutter.bat", "flutter"):
        found = shutil.which(candidate)
        if found:
            return found
    fallback_paths = [
        Path(r"C:\Users\DELL\develop\flutter\bin\flutter.bat"),
        Path(os.environ.get("LOCALAPPDATA", "")) / "flutter" / "bin" / "flutter.bat",
    ]
    for path in fallback_paths:
        if path and path.is_file():
            return str(path)
    return None


def _summarize_python_output(output: str, exit_code: int) -> str:
    """Extract a compact pass/fail summary from unittest or standalone Python test output."""
    ran_match = re.findall(r"Ran\s+(\d+)\s+tests?\s+in\s+([\d.]+)s", output)
    status_lines = [
        line.strip()
        for line in output.splitlines()
        if line.strip().startswith(("OK", "FAILED", "ALL ")) or "passed" in line.lower()
    ]
    if ran_match:
        count, secs = ran_match[-1]
        tail = status_lines[-1] if status_lines else ("OK" if exit_code == 0 else f"exit={exit_code}")
        return f"Ran {count} tests ({secs}s) -> {tail}"
    if status_lines:
        return status_lines[-1]
    return "PASSED" if exit_code == 0 else f"FAILED (exit code {exit_code})"


def run_python_suite(test_file: Path, verbose: bool = False) -> SuiteResult:
    """Run one backend/Web Python test file in an isolated interpreter."""
    bootstrap = (
        "import runpy, sys; "
        "sys.modules.setdefault('pymupdf.layout', None); "
        "sys.modules.setdefault('pymupdf4llm', None); "
        "sys.modules.setdefault('onnxruntime', None); "
        f"sys.argv = [{str(test_file)!r}]; "
        f"runpy.run_path({str(test_file)!r}, run_name='__main__')"
    )
    start = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-c", bootstrap],
        cwd=str(BACKEND_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    elapsed = time.monotonic() - start
    combined = "\n".join(part for part in (proc.stdout, proc.stderr) if part).strip()
    passed = proc.returncode == 0
    summary = _summarize_python_output(combined, proc.returncode)
    if verbose or not passed:
        print(f"\n--- [Web/Backend] {test_file.name} (exit={proc.returncode}) ---")
        if combined:
            print(combined)
    return SuiteResult(
        platform="Web/Backend",
        name=test_file.name,
        passed=passed,
        duration_sec=elapsed,
        summary=summary,
        output=combined,
    )


def run_flutter_suite(verbose: bool = False) -> SuiteResult:
    """Run all Android Flutter tests inside test/ using the Flutter test runner."""
    flutter_exe = _resolve_flutter_executable()
    if not flutter_exe:
        return SuiteResult(
            platform="Android",
            name="flutter test",
            passed=False,
            duration_sec=0.0,
            summary="Flutter executable not found on PATH",
        )

    start = time.monotonic()
    proc = subprocess.run(
        [flutter_exe, "test"],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    elapsed = time.monotonic() - start
    combined = "\n".join(part for part in (proc.stdout, proc.stderr) if part).strip()
    passed = proc.returncode == 0

    last_nonempty = [line.strip() for line in combined.splitlines() if line.strip()]
    counts = re.findall(r"\+(\d+)(?:\s+-(\d+))?(?:\s+~(\d+))?:", combined)
    if counts:
        p_cnt, f_cnt, s_cnt = counts[-1]
        fail_str = f", {f_cnt} failed" if f_cnt else ""
        skip_str = f", {s_cnt} skipped" if s_cnt else ""
        summary = f"{p_cnt} passed{fail_str}{skip_str} ({elapsed:.1f}s)"
    elif last_nonempty:
        summary = last_nonempty[-1]
    else:
        summary = "PASSED" if passed else f"FAILED (exit code {proc.returncode})"

    if verbose or not passed:
        print(f"\n--- [Android] flutter test (exit={proc.returncode}) ---")
        if combined:
            print(combined)

    return SuiteResult(
        platform="Android",
        name="flutter test (test/*_test.dart)",
        passed=passed,
        duration_sec=elapsed,
        summary=summary,
        output=combined,
    )


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Execute all Web/Backend Python tests and Android Flutter tests."
    )
    parser.add_argument("--python-only", action="store_true", help="Run only Web/Backend Python suites")
    parser.add_argument("--flutter-only", action="store_true", help="Run only Android Flutter tests")
    parser.add_argument("-v", "--verbose", action="store_true", help="Print full output for passing suites too")
    args = parser.parse_args(argv)

    run_py = not args.flutter_only
    run_fl = not args.python_only

    results: List[SuiteResult] = []

    if run_py:
        py_files = sorted(BACKEND_DIR.glob("test_*.py"))
        print(f"=== Running Web/Backend Python Tests ({len(py_files)} files) ===")
        for tf in py_files:
            res = run_python_suite(tf, verbose=args.verbose)
            results.append(res)
            tag = "PASS" if res.passed else "FAIL"
            print(f"[{tag}] {res.name:<36} ({res.duration_sec:5.2f}s) | {res.summary}")

    if run_fl:
        fl_files = sorted(FLUTTER_TEST_DIR.glob("*_test.dart"))
        print(f"\n=== Running Android Flutter Tests ({len(fl_files)} files) ===")
        res = run_flutter_suite(verbose=args.verbose)
        results.append(res)
        tag = "PASS" if res.passed else "FAIL"
        print(f"[{tag}] {res.name:<36} ({res.duration_sec:5.2f}s) | {res.summary}")

    py_results = [r for r in results if r.platform == "Web/Backend"]
    fl_results = [r for r in results if r.platform == "Android"]

    print("\n================ Unified Test Report ================")
    if py_results:
        py_pass = sum(1 for r in py_results if r.passed)
        py_status = "PASS" if py_pass == len(py_results) else "FAIL"
        print(f"Web/Backend Python Suite : {py_status} ({py_pass}/{len(py_results)} files passed)")
    if fl_results:
        fl_status = "PASS" if all(r.passed for r in fl_results) else "FAIL"
        print(f"Android Flutter Suite    : {fl_status} ({fl_results[0].summary})")

    overall_pass = bool(results) and all(r.passed for r in results)
    print(f"Overall Status           : {'PASS' if overall_pass else 'FAIL'}")
    print("=====================================================")
    return 0 if overall_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
