#!/bin/sh
# run_tests.sh — run the pocketbox unittest suite.
# Exit 0 if all tests pass, nonzero otherwise.
set -e
cd "$(dirname "$0")"
exec python3 -m unittest test_pocketbox -v
