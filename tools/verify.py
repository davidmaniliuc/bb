#!/usr/bin/env python3
"""Run every check bb has, in the order that fails fastest.

BB_TARGET builds bb for another target than this machine's usual one, such as x86_64-unknown-linux-musl.
"""
import os
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
BB = "bb.exe" if os.name == "nt" else "bb"


def run(*command):
    if (code := subprocess.run(command, cwd=ROOT).returncode) != 0:
        sys.exit(code)


run("blood", "pkg", "fetch")
run(sys.executable, "tools/gen_texts.py", "--check")
run("blood", "check", "src")
run("blood", "test")
target = os.environ.get("BB_TARGET")
run("blood", "build", "bb.main", "-o", BB, *(["--target", target] if target else []))
run(sys.executable, "tests/e2e.py", *sys.argv[1:])
try:
    version = subprocess.run(["gh", "--version"], capture_output=True, text=True).stdout.split()[2]
except (OSError, IndexError):
    version = "none"
if version == "2.108.0":
    run(sys.executable, "tools/gen_commands.py", "--check")
else:
    print(f"skipped: checking the command table needs gh 2.108.0, found {version}")
