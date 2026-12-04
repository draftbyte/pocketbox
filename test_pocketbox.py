#!/usr/bin/env python3
# Assisted-by: AI-drafted (Hermes agent) per the repo AI policy;
# content is self-reported and pending human review.
"""Tests for pocketbox.

Runs with the stdlib unittest runner:
    python3 -m unittest test_pocketbox -v
or via run_tests.sh.

Covers: --json payload schema, all sections render without crashing on this
machine, and graceful degradation when /proc paths are missing (simulated by
pointing collectors at fake filesystem content and by disabling the Linux
branch), plus CLI exit-code contract.
"""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pocketbox  # noqa: E402

SECTION_NAMES = pocketbox.SECTION_NAMES


def run_cli(argv):
    """Run pocketbox.main(argv), capture stdout, return (exit_code, stdout)."""
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = pocketbox.main(argv)
    return code, buf.getvalue()


class JsonSchemaTest(unittest.TestCase):
    """--json output must be a valid, well-formed machine-readable payload."""

    def run_json(self, argv=None):
        code, out = run_cli(list(argv or []) + ["--json"])
        self.assertEqual(code, 0, "full snapshot on a healthy box should be 0")
        return json.loads(out)

    def test_json_parses_and_top_level_schema(self):
        payload = self.run_json()
        for key in ("tool", "version", "generated_at", "os_family",
                    "sections", "unavailable", "honest_limits"):
            self.assertIn(key, payload)
        self.assertEqual(payload["tool"], "pocketbox")
        self.assertIsInstance(payload["sections"], dict)
        self.assertIsInstance(payload["unavailable"], list)
        self.assertIn("snapshot at this instant", payload["honest_limits"])

    def test_json_contains_all_sections(self):
        payload = self.run_json()
        self.assertEqual(set(payload["sections"]), set(SECTION_NAMES))

    def test_section_payload_shapes(self):
        s = self.run_json()["sections"]
        self.assertIn("hostname", s["system"])
        self.assertIn("uptime_seconds", s["system"])
        self.assertIn("load_15", s["load"])
        self.assertIn("total_bytes", s["memory"])
        self.assertIn("filesystems", s["disks"])
        self.assertIn("top_cpu", s["procs"])
        self.assertIn("top_rss", s["procs"])
        self.assertIn("listeners", s["ports"])
        self.assertIn("in_repo", s["git"])

    def test_json_selected_sections_only(self):
        payload = self.run_json(["--section", "memory"])
        self.assertEqual(set(payload["sections"]), {"memory"})

    def test_json_bytes_fields_are_ints_or_none(self):
        s = self.run_json()["sections"]
        for field in ("total_bytes", "used_bytes", "free_bytes"):
            self.assertTrue(s["memory"][field] is None
                            or isinstance(s["memory"][field], int))


class RenderTest(unittest.TestCase):
    """Every section renders without crashing, plain and compact."""

    def test_full_render_no_crash(self):
        code, out = run_cli([])
        self.assertEqual(code, 0)
        for name in SECTION_NAMES:
            self.assertIn("== %s ==" % name, out)
        self.assertIn("snapshot at this instant", out)

    def test_compact_render_no_crash(self):
        code, out = run_cli(["--compact"])
        self.assertEqual(code, 0)
        self.assertIn("== git ==", out)

    def test_single_sections_render(self):
        for name in SECTION_NAMES:
            code, out = run_cli(["--section", name])
            self.assertEqual(code, 0, "section %s failed" % name)
            self.assertIn("== %s ==" % name, out)

    def test_align_helper(self):
        self.assertEqual(pocketbox._align([["a", "b"], ["cc", "d"]]),
                         "a   b\ncc  d")
        self.assertEqual(pocketbox._align([]), "")


class DegradedProcTest(unittest.TestCase):
    """Missing /proc paths must degrade gracefully, never crash."""

    def test_uptime_missing(self):
        with mock.patch.object(pocketbox, "_read_first_line",
                               return_value=None):
            res = pocketbox.collect_system()
            self.assertIn("uptime", res["missing"])
            self.assertIsNone(res["data"]["uptime_human"])

    def test_loadavg_missing(self):
        with mock.patch.object(pocketbox.os, "getloadavg",
                               side_effect=AttributeError), \
                mock.patch.object(pocketbox, "_read_first_line",
                                  return_value=None):
            res = pocketbox.collect_load()
            self.assertIn("load_average", res["missing"])
            self.assertIsNone(res["data"]["load_1"])

    def test_meminfo_missing(self):
        real_open = open

        def fake_open(path, *a, **kw):
            if "meminfo" in str(path):
                raise FileNotFoundError(path)
            return real_open(path, *a, **kw)

        with mock.patch("builtins.open", side_effect=fake_open):
            res = pocketbox.collect_memory()
            self.assertTrue(res["missing"])
            self.assertIsNone(res["data"]["total_bytes"])

    def test_mounts_missing_degrades(self):
        real_open = open

        def fake_open(path, *a, **kw):
            if "mtab" in str(path) or str(path) == "/proc/mounts":
                raise FileNotFoundError(path)
            return real_open(path, *a, **kw)

        with mock.patch("builtins.open", side_effect=fake_open), \
                mock.patch.object(pocketbox.sys, "platform", "linux-test"):
            res = pocketbox.collect_disks()
            self.assertIn("mount_table", res["missing"])
            self.assertEqual(res["data"]["filesystems"], [])
            self.assertIn("disks", res["missing"])

    def test_proc_net_missing_ports_empty(self):
        real_open = open

        def fake_open(path, *a, **kw):
            if "/proc/net/" in str(path):
                raise FileNotFoundError(path)
            return real_open(path, *a, **kw)

        with mock.patch("builtins.open", side_effect=fake_open), \
                mock.patch.object(pocketbox.shutil, "which", return_value=None):
            res = pocketbox.collect_ports()
            self.assertIn("listening_ports", res["missing"])
            self.assertEqual(res["data"]["listeners"], [])

    def test_non_linux_memory_reports_unavailable(self):
        with mock.patch.object(pocketbox.sys, "platform", "darwin"):
            res = pocketbox.collect_memory()
            self.assertIn("memory (needs /proc; unavailable on this OS)",
                          res["missing"])
            self.assertIsNone(res["data"]["total_bytes"])

    def test_main_exits_4_when_sections_missing(self):
        real_open = open

        def fake_open(path, *a, **kw):
            if "/proc/net/" in str(path):
                raise FileNotFoundError(path)
            return real_open(path, *a, **kw)

        buf = io.StringIO()
        errbuf = io.StringIO()
        with mock.patch("builtins.open", side_effect=fake_open), \
                mock.patch.object(pocketbox.shutil, "which",
                                  return_value=None), \
                mock.patch.object(pocketbox.sys, "platform", "linux-test"), \
                redirect_stdout(buf), \
                mock.patch.object(pocketbox.sys, "stderr", errbuf):
            code = pocketbox.main(["--section", "ports"])
        self.assertEqual(code, 4)
        self.assertIn("unavailable", errbuf.getvalue())

    def test_main_exits_5_on_unknown_section(self):
        self.assertEqual(pocketbox.main(["--section", "bogus"]), 5)

    def test_main_exits_5_on_bad_flag(self):
        # argparse errors are routed through _Parser.error -> exit 5
        with self.assertRaises(SystemExit) as ctx:
            pocketbox.main(["--definitely-not-a-flag"])
        self.assertEqual(ctx.exception.code, 5)


class GitContextTest(unittest.TestCase):
    """Git section: inside a repo vs outside, with and without git binary."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_outside_repo_is_not_missing_data(self):
        res = pocketbox.collect_git(cwd=self.tmp)
        self.assertFalse(res["data"]["in_repo"])
        self.assertEqual(res["missing"], [])

    def test_inside_repo_without_git_binary(self):
        gitdir = os.path.join(self.tmp, ".git")
        os.makedirs(gitdir)
        with open(os.path.join(gitdir, "HEAD"), "w") as fh:
            fh.write("ref: refs/heads/feature-x\n")
        os.makedirs(os.path.join(gitdir, "refs", "heads"))
        with open(os.path.join(gitdir, "refs", "heads", "feature-x"),
                  "w") as fh:
            fh.write("0123456789abcdef0123456789abcdef01234567\n")
        with mock.patch.object(pocketbox.shutil, "which", return_value=None):
            res = pocketbox.collect_git(cwd=self.tmp)
        self.assertTrue(res["data"]["in_repo"])
        self.assertEqual(res["data"]["branch"], "feature-x")
        self.assertEqual(res["data"]["commit"], "0123456789ab")
        self.assertIsNone(res["data"]["dirty_files"])
        self.assertIn("git_dirty_count", res["missing"])

    def test_inside_repo_with_detached_head(self):
        gitdir = os.path.join(self.tmp, ".git")
        os.makedirs(gitdir)
        with open(os.path.join(gitdir, "HEAD"), "w") as fh:
            fh.write("0123456789abcdef0123456789abcdef01234567\n")
        with mock.patch.object(pocketbox.shutil, "which", return_value=None):
            res = pocketbox.collect_git(cwd=self.tmp)
        self.assertEqual(res["data"]["commit"], "0123456789ab")
        self.assertIsNone(res["data"]["branch"])
        self.assertIn("git_branch", res["missing"])


class ProcNetParsingTest(unittest.TestCase):
    """Unit tests for the /proc/net address parser."""

    def test_parse_ipv4(self):
        self.assertEqual(pocketbox._parse_proc_net_addr("0100007F:1F90"),
                         ("127.0.0.1", 8080))

    def test_parse_ipv4_wildcard(self):
        self.assertEqual(pocketbox._parse_proc_net_addr("00000000:0016"),
                         ("0.0.0.0", 22))

    def test_parse_ipv6(self):
        # :: means all-zero IPv6
        self.assertEqual(pocketbox._parse_proc_net_addr(
            "00000000000000000000000000000000:0016")[1], 22)

    def test_parse_garbage(self):
        self.assertIsNone(pocketbox._parse_proc_net_addr("nope"))


class ExitCodeTest(unittest.TestCase):
    """Documented exit-code contract."""

    def test_success_is_zero(self):
        code, _ = run_cli(["--section", "system"])
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
