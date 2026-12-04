# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-04

### Added

- `pocketbox.py`: read-only system snapshot CLI for small machines (VPS,
  Termux, containers) — memory, disks, top processes, listening ports, git
  context. Stdlib-only, offline; JSON output for scripting, `--compact` for
  one-line summaries.
- Documented flags, exit codes and known limits (CPU time is cumulative
  seconds, not instantaneous percent; the tool is a snapshot, not a
  monitoring tool).
- Test suite (26 tests, stdlib `unittest`) and CI workflow.

[0.1.0]: https://github.com/draftbyte/pocketbox/releases/tag/v0.1.0
