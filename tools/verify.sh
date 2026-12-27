#!/bin/sh
# Every check bb has, in the order that fails fastest.
set -e
cd "$(dirname "$0")/.."
blood check src
blood test
blood build bb.main -o ./bb
tests/e2e.py
if [ "$(gh --version 2>/dev/null | awk 'NR == 1 { print $3 }')" = 2.108.0 ]; then
    tools/gen_commands.py --check
else
    echo "skipped: the command table check needs gh 2.108.0"
fi
