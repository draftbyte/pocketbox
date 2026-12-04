#!/usr/bin/env python3
# Assisted-by: AI-drafted (Hermes agent) per the repo AI policy;
# content is self-reported and pending human review.
"""pocketbox — read-only system snapshot CLI for small machines.

A single-file, stdlib-only, offline CLI that prints a point-in-time snapshot
of a machine: system identity, load average, memory, local disks, top
processes, listening ports, and (if run inside a git repository) brief git
context. On Linux it reads /proc directly with graceful fallbacks; on other
OSes it uses best-effort os/shutil probes and many fields will simply be
unavailable — the output says so rather than guessing.

It is NOT a monitoring tool, NOT a security audit, and NOT real-time: it is a
snapshot at the instant it runs. Some fields are unavailable on some OSes;
see README.md for the honest limits table.

Exit codes:
  0  success, all requested sections fully available
  4  success with partial data availability (note printed to stderr)
  5  usage error or I/O error (bad flag, unknown section, unreadable output)
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time

PROG = "pocketbox"
VERSION = "0.1.0"
FOOTER = "snapshot at this instant; some fields unavailable on this OS"

SECTION_NAMES = ("system", "load", "memory", "disks", "procs", "ports", "git")

ISO_TIME = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())


def _read_first_line(path):
    """Return first line of path, or None if unreadable (graceful)."""
    try:
        with open(path, "r", errors="replace") as fh:
            line = fh.readline()
        return line.rstrip("\n") if line else None
    except (OSError, ValueError):
        return None


def _proc_exists(path):
    return os.path.isfile(path)


# ---------------------------------------------------------------------------
# Section collectors. Each returns a dict:
#   {"data": <section payload>, "missing": [list of unavailable field names]}
# On non-Linux most /proc-based collectors degrade to best-effort probes.
# ---------------------------------------------------------------------------

def _uptime_seconds_linux():
    line = _read_first_line("/proc/uptime")
    if not line:
        return None
    try:
        return float(line.split()[0])
    except (ValueError, IndexError):
        return None


def _uptime_from_proc_stat():
    # Fallback: btime field of /proc/stat
    line = _read_first_line("/proc/stat")
    if line is None:
        return None
    try:
        with open("/proc/stat", "r", errors="replace") as fh:
            for ln in fh:
                if ln.startswith("btime"):
                    btime = float(ln.split()[1])
                    return max(0.0, time.time() - btime)
    except (OSError, ValueError):
        pass
    return None


def _format_uptime(seconds):
    if seconds is None:
        return None
    days, rem = divmod(int(seconds), 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return "%dd %dh %dm" % (days, hours, minutes)
    return "%dh %dm" % (hours, minutes)


def collect_system():
    missing = []
    hostname = None
    kernel = None
    uptime = None
    try:
        import socket
        hostname = socket.gethostname() or None
    except Exception:
        pass
    if not hostname:
        missing.append("hostname")
    kernel = None
    if sys.platform.startswith("linux"):
        kernel = _read_first_line("/proc/sys/kernel/osrelease")
    if not kernel:
        kernel = None
    if not kernel:
        try:
            kernel = " ".join(os.uname())
        except Exception:
            kernel = None
    if not kernel:
        missing.append("kernel")
    if sys.platform.startswith("linux"):
        uptime = _uptime_seconds_linux()
        if uptime is None:
            uptime = _uptime_from_proc_stat()
    if uptime is None:
        missing.append("uptime")
    return {
        "data": {
            "hostname": hostname,
            "kernel": kernel,
            "uptime_seconds": uptime,
            "uptime_human": _format_uptime(uptime),
        },
        "missing": missing,
    }


def collect_load():
    missing = []
    loads = None
    try:
        loads = os.getloadavg()
    except (AttributeError, OSError):
        loads = None
    if loads is None and sys.platform.startswith("linux"):
        line = _read_first_line("/proc/loadavg")
        if line:
            try:
                parts = line.split()
                loads = tuple(float(p) for p in parts[:3])
            except ValueError:
                loads = None
    if loads is None:
        missing.append("load_average")
    return {
        "data": {
            "load_1": loads[0] if loads else None,
            "load_5": loads[1] if loads else None,
            "load_15": loads[2] if loads else None,
        },
        "missing": missing,
    }


def collect_memory():
    missing = []
    total = used = free = None
    if sys.platform.startswith("linux"):
        meminfo = {}
        try:
            with open("/proc/meminfo", "r", errors="replace") as fh:
                for ln in fh:
                    parts = ln.split(":")
                    if len(parts) == 2:
                        try:
                            meminfo[parts[0].strip()] = int(
                                parts[1].strip().split()[0])
                        except (ValueError, IndexError):
                            pass
        except OSError:
            meminfo = {}
        total_kb = meminfo.get("MemTotal")
        avail_kb = meminfo.get("MemAvailable")
        free_kb = meminfo.get("MemFree")
        if total_kb is not None:
            total = total_kb * 1024
            if avail_kb is not None:
                used = max(0, total - avail_kb * 1024)
                free = avail_kb * 1024
            elif free_kb is not None:
                used = max(0, total - free_kb * 1024)
                free = free_kb * 1024
            else:
                missing.append("memory_used_free")
        else:
            missing.append("memory")
    else:
        # Best-effort: sysconf page size * available pages is not portable;
        # report honestly that memory needs /proc.
        missing.append("memory (needs /proc; unavailable on this OS)")
    return {
        "data": {"total_bytes": total, "used_bytes": used, "free_bytes": free},
        "missing": missing,
    }


def _fmt_bytes(n):
    if n is None:
        return "unavailable"
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or unit == "TiB":
            return "%.1f %s" % (n, unit)
        n /= 1024.0


def collect_disks():
    missing = []
    filesystems = []
    mounts = []
    mtab_paths = ("/proc/mounts", "/etc/mtab")
    for mtab in mtab_paths:
        try:
            with open(mtab, "r", errors="replace") as fh:
                for ln in fh:
                    fields = ln.split()
                    if len(fields) >= 3:
                        mounts.append((fields[0], fields[1], fields[2]))
            if mounts:
                break
        except OSError:
            continue
    if sys.platform.startswith("linux") and not mounts:
        missing.append("mount_table")
    if not sys.platform.startswith("linux"):
        # Non-Linux: no /proc/mounts; fall back to probing the root mount.
        mounts = [("root", "/", "unknown")] if os.path.isdir("/") else []
    seen = set()
    for dev, mnt, fstype in mounts:
        if mnt in seen:
            continue
        # Skip pseudo filesystems on Linux
        if sys.platform.startswith("linux"):
            if not dev.startswith("/dev/"):
                continue
            if fstype in ("squashfs", "iso9660", "devtmpfs"):
                continue
        try:
            st = os.statvfs(mnt)
        except (OSError, AttributeError):
            continue
        if st.f_blocks == 0:
            continue
        block = st.f_frsize or st.f_bsize or 1024
        total = st.f_blocks * block
        free = st.f_bavail * block
        used = total - st.f_bavail * block if total else 0
        pct = (used * 100.0 / total) if total else 0.0
        seen.add(mnt)
        filesystems.append({
                "device": dev,
                "mount": mnt,
                "fstype": fstype,
                "total_bytes": total,
                "used_bytes": used,
                "free_bytes": free,
                "used_percent": round(pct, 1),
        })
    if not filesystems:
        missing.append("disks")
    return {"data": {"filesystems": filesystems}, "missing": missing}


def _iter_proc_pids():
    try:
        for name in os.listdir("/proc"):
            if name.isdigit():
                yield name
    except OSError:
        return


def _read_proc_file(pid, fname):
    try:
        with open("/proc/%s/%s" % (pid, fname), "r", errors="replace") as fh:
            return fh.read()
    except (OSError, ValueError):
        return None


def collect_procs(top_n=5):
    """Top-N processes by CPU time and by RSS, read from /proc (Linux only)."""
    missing = []
    by_cpu = []
    by_rss = []
    if not sys.platform.startswith("linux") or not _proc_exists("/proc/stat"):
        missing.append("processes (needs /proc; unavailable on this OS)")
        return {"data": {"top_cpu": [], "top_rss": []}, "missing": missing}

    clock_ticks = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
    page_size = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
    try:
        clock_ticks = int(clock_ticks)
    except (TypeError, ValueError):
        clock_ticks = 100

    pids = list(_iter_proc_pids())
    boot_time = None
    stat = _read_first_line("/proc/stat")
    if stat is not None:
        try:
            with open("/proc/stat", "r", errors="replace") as fh:
                for ln in fh:
                    if ln.startswith("btime"):
                        boot_time = float(ln.split()[1])
        except (OSError, ValueError, IndexError):
            boot_time = None

    for pid in pids:
        stat_txt = _read_proc_file(pid, "stat")
        if not stat_txt:
            continue
        # comm may contain spaces/parens; split after the last ')'
        rparen = stat_txt.rfind(")")
        if rparen < 0:
            continue
        comm = stat_txt[stat_txt.find("(") + 1:rparen]
        fields = stat_txt[rparen + 2:].split()
        try:
            utime, stime = int(fields[11]), int(fields[12])
            rss_pages = int(fields[21])
            ppid = int(fields[3])
        except (ValueError, IndexError):
            continue
        cpu_seconds = (utime + stime) / float(clock_ticks)
        rss_bytes = rss_pages * page_size
        entry = {"pid": int(pid), "comm": comm, "ppid": ppid,
                 "cpu_seconds": round(cpu_seconds, 2),
                 "rss_bytes": rss_bytes}
        by_cpu.append(entry)
        by_rss.append(entry)

    by_cpu.sort(key=lambda e: e["cpu_seconds"], reverse=True)
    by_rss.sort(key=lambda e: e["rss_bytes"], reverse=True)
    data = {
        "top_cpu": by_cpu[:top_n],
        "top_rss": by_rss[:top_n],
        "process_count": len(by_cpu),
    }
    if not by_cpu:
        missing.append("processes")
    return {"data": data, "missing": missing}


_INODE_TABLES = {
    "tcp": "/proc/net/tcp",
    "tcp6": "/proc/net/tcp6",
    "udp": "/proc/net/udp",
    "udp6": "/proc/net/udp6",
}


def _parse_proc_net_addr(hexaddr):
    """Parse /proc/net 'AABBCCDD:1F90' into ('a.b.c.d', 8080) IPv4 form."""
    try:
        ip_hex, port_hex = hexaddr.split(":")
        port = int(port_hex, 16)
        raw = bytes.fromhex(ip_hex)
        if len(raw) == 4:
            ip = ".".join(str(b) for b in reversed(raw))
        elif len(raw) == 16:
            # IPv6: 4 little-endian 32-bit words
            words = [raw[i:i + 4][::-1] for i in range(0, 16, 4)]
            import socket as _s
            packed = b"".join(words)
            ip = _s.inet_ntop(_s.AF_INET6, packed)
        else:
            return None
        return (ip, port)
    except (ValueError, IndexError):
        return None


def _listening_from_proc_net():
    listeners = []
    for proto, path in sorted(_INODE_TABLES.items()):
        try:
            with open(path, "r", errors="replace") as fh:
                lines = fh.readlines()
        except OSError:
            continue
        for ln in lines[1:]:
            fields = ln.split()
            if len(fields) < 4:
                continue
            local = fields[1]
            state = fields[3]
            is_udp = proto.startswith("udp")
            if is_udp:
                if state != "07":  # UDP: 07 = Unconnected/listening-ish socket
                    continue
            else:
                if state != "0A":  # TCP_LISTEN
                    continue
            addr = _parse_proc_net_addr(local)
            if addr:
                listeners.append({"proto": proto.upper(), "addr": addr[0],
                                  "port": addr[1]})
    return listeners


def _listening_from_ss():
    if shutil.which("ss") is None:
        return None
    try:
        out = subprocess.run(
            ["ss", "-tulnH"], capture_output=True, text=True, timeout=10,
            check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    listeners = []
    for ln in out.splitlines():
        fields = ln.split()
        if len(fields) < 5:
            continue
        proto = fields[0]
        addr_port = fields[4] if fields[3] == "*" else fields[3]
        try:
            addr, port = addr_port.rsplit(":", 1)
            port = int(port)
        except (ValueError, IndexError):
            continue
        if not addr:
            addr = "*"
        listeners.append({"proto": proto.upper(), "addr": addr, "port": port})
    return listeners


def collect_ports():
    missing = []
    listeners = []
    if sys.platform.startswith("linux"):
        listeners = _listening_from_proc_net()
    if not listeners:
        ss_result = _listening_from_ss()
        if ss_result is not None:
            listeners = ss_result
    if not listeners:
        missing.append("listening_ports")
        listeners = []
    # Dedupe
    uniq = []
    seen = set()
    for l in listeners:
        key = (l["proto"], l["addr"], l["port"])
        if key not in seen:
            seen.add(key)
            uniq.append(l)
    uniq.sort(key=lambda l: (l["proto"], l["port"], l["addr"]))
    return {"data": {"listeners": uniq}, "missing": missing}


def collect_git(cwd=None):
    missing = []
    data = {"in_repo": False, "branch": None, "dirty_files": None,
            "commit": None}
    cwd = cwd or os.getcwd()
    git_dir = os.path.join(cwd, ".git")
    inside = False
    if os.path.isdir(git_dir):
        inside = True
    else:
        probe = cwd
        for _ in range(64):
            parent = os.path.dirname(probe)
            if os.path.isdir(os.path.join(probe, ".git")):
                inside = True
                break
            if parent == probe:
                break
            probe = parent
    if not inside:
        return {"data": data, "missing": []}  # not a repo: not "missing" data
    data["in_repo"] = True
    git = shutil.which("git")
    if git is None:
        # Read .git manually (best-effort, no plumbing)
        head = _read_first_line(os.path.join(cwd, ".git", "HEAD"))
        if head:
            m = re.match(r"ref: (\S+)", head)
            if m:
                data["branch"] = m.group(1).split("refs/heads/")[-1]
                ref = _read_first_line(os.path.join(cwd, ".git", m.group(1)))
                data["commit"] = ref[:12] if ref else None
            else:
                data["commit"] = head[:12]
        if data["branch"] is None:
            missing.append("git_branch")
        # Without the git binary we cannot count dirty files.
        missing.append("git_dirty_count")
        return {"data": data, "missing": missing}
    def _git(*args):
        try:
            r = subprocess.run([git] + list(args), capture_output=True,
                               text=True, timeout=10, cwd=cwd)
            return r.stdout if r.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            return None
    branch = _git("rev-parse", "--abbrev-ref", "HEAD")
    commit = _git("rev-parse", "--short=12", "HEAD")
    status = _git("status", "--porcelain")
    if branch:
        data["branch"] = branch.strip()
    else:
        missing.append("git_branch")
    if commit:
        data["commit"] = commit.strip()
    if status is not None:
        data["dirty_files"] = len(status.splitlines())
    else:
        missing.append("git_dirty_count")
    return {"data": data, "missing": missing}


COLLECTORS = {
    "system": collect_system,
    "load": collect_load,
    "memory": collect_memory,
    "disks": collect_disks,
    "procs": collect_procs,
    "ports": collect_ports,
    "git": collect_git,
}


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def _align(rows):
    """Render aligned two-column-ish rows; rows are lists of str cells."""
    if not rows:
        return ""
    widths = [max(len(str(r[i])) for r in rows if i < len(r))
              for i in range(max(len(r) for r in rows))]
    out = []
    for r in rows:
        out.append("  ".join(str(c).ljust(widths[i])
                             for i, c in enumerate(r)).rstrip())
    return "\n".join(out)


def render_section(name, data):
    lines = []
    if name == "system":
        d = data["data"]
        lines.append("hostname : %s" % (d["hostname"] or "unavailable"))
        lines.append("kernel   : %s" % (d["kernel"] or "unavailable"))
        lines.append("uptime   : %s" % (d["uptime_human"] or "unavailable"))
    elif name == "load":
        d = data["data"]
        if d["load_1"] is None:
            lines.append("load     : unavailable on this OS")
        else:
            lines.append("load 1/5/15 min : %.2f %.2f %.2f"
                         % (d["load_1"], d["load_5"], d["load_15"]))
    elif name == "memory":
        d = data["data"]
        lines.append("total : %s" % _fmt_bytes(d["total_bytes"]))
        lines.append("used  : %s" % _fmt_bytes(d["used_bytes"]))
        lines.append("free  : %s" % _fmt_bytes(d["free_bytes"]))
    elif name == "disks":
        fs = data["data"]["filesystems"]
        if not fs:
            lines.append("unavailable on this OS")
        else:
            rows = [["device", "mount", "type", "total", "used", "free",
                     "use%"]]
            for f in fs:
                rows.append([f["device"], f["mount"], f["fstype"],
                             _fmt_bytes(f["total_bytes"]),
                             _fmt_bytes(f["used_bytes"]),
                             _fmt_bytes(f["free_bytes"]),
                             "%.1f%%" % f["used_percent"]])
            lines.append(_align(rows))
    elif name == "procs":
        d = data["data"]
        for title, key, col in (("top 5 by CPU time", "top_cpu", "cpu_s"),
                                ("top 5 by RSS", "top_rss", "rss")):
            lines.append(title + ":")
            procs = d[key]
            if not procs:
                lines.append("  unavailable on this OS")
                continue
            rows = [["pid", "command", col]]
            for p in procs:
                if key == "top_cpu":
                    val = "%.2f s" % p["cpu_seconds"]
                else:
                    val = _fmt_bytes(p["rss_bytes"])
                rows.append([str(p["pid"]), p["comm"][:40], val])
            lines.append(_align(rows))
    elif name == "ports":
        ls = data["data"]["listeners"]
        if not ls:
            lines.append("unavailable on this OS")
        else:
            rows = [["proto", "local address"]]
            for l in ls:
                rows.append([l["proto"], "%s:%d" % (l["addr"], l["port"])])
            lines.append(_align(rows))
    elif name == "git":
        d = data["data"]
        if not d["in_repo"]:
            lines.append("not inside a git repository")
        else:
            lines.append("branch   : %s" % (d["branch"] or "unavailable"))
            lines.append("commit   : %s" % (d["commit"] or "unavailable"))
            if d["dirty_files"] is None:
                lines.append("dirty    : unavailable")
            else:
                lines.append("dirty    : %d changed file(s)"
                             % d["dirty_files"])
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

class _Parser(argparse.ArgumentParser):
    """argparse parser that exits with pocketbox's documented code 5 on
    usage errors (argparse's default is 2, which is not in our contract)."""

    def error(self, message):
        self.print_usage(sys.stderr)
        print("%s: error: %s" % (PROG, message), file=sys.stderr)
        sys.exit(5)


def build_parser():
    p = _Parser(
        prog=PROG,
        description="read-only system snapshot for small machines "
                    "(VPS, Termux, containers)")
    p.add_argument("--json", action="store_true",
                   help="machine-readable JSON output")
    p.add_argument("--section", action="append", default=None,
                   metavar="NAME",
                   help="only these sections (repeatable): %s"
                        % ", ".join(SECTION_NAMES))
    p.add_argument("--compact", action="store_true",
                   help="one line per section, terse rendering")
    p.add_argument("--version", action="version",
                   version="%s %s" % (PROG, VERSION))
    return p


def _compact_render(name, data):
    if name == "system":
        d = data["data"]
        return "%s | %s | %s" % (d["hostname"] or "-", d["kernel"] or "-",
                                 d["uptime_human"] or "-")
    if name == "load":
        d = data["data"]
        if d["load_1"] is None:
            return "-"
        return "%.2f %.2f %.2f" % (d["load_1"], d["load_5"], d["load_15"])
    if name == "memory":
        d = data["data"]
        return "total %s used %s free %s" % (_fmt_bytes(d["total_bytes"]),
                                             _fmt_bytes(d["used_bytes"]),
                                             _fmt_bytes(d["free_bytes"]))
    if name == "disks":
        fs = data["data"]["filesystems"]
        if not fs:
            return "-"
        return "; ".join("%s %d%%" % (f["mount"], f["used_percent"])
                         for f in fs)
    if name == "procs":
        d = data["data"]
        cpu = ", ".join("%s(%s)" % (p["comm"][:20], "%.1fs" % p["cpu_seconds"])
                        for p in d["top_cpu"])
        rss = ", ".join("%s(%s)" % (p["comm"][:20], _fmt_bytes(p["rss_bytes"]))
                        for p in d["top_rss"])
        return "cpu: %s | rss: %s" % (cpu or "-", rss or "-")
    if name == "ports":
        ls = data["data"]["listeners"]
        if not ls:
            return "-"
        return ", ".join("%s %s:%d" % (l["proto"], l["addr"], l["port"])
                         for l in ls)
    if name == "git":
        d = data["data"]
        if not d["in_repo"]:
            return "not a repo"
        parts = [d["branch"] or "-"]
        if d["commit"]:
            parts.append(d["commit"])
        if d["dirty_files"] is not None:
            parts.append("%d dirty" % d["dirty_files"])
        return " ".join(parts)
    return "-"


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    sections = SECTION_NAMES
    if args.section:
        unknown = [s for s in args.section if s not in SECTION_NAMES]
        if unknown:
            print("%s: unknown section(s): %s (valid: %s)"
                  % (PROG, ", ".join(unknown), ", ".join(SECTION_NAMES)),
                  file=sys.stderr)
            return 5
        sections = tuple(args.section)

    result = {}
    render_in = {}
    missing_all = []
    try:
        for name in sections:
            collector = COLLECTORS[name]
            data = collector()
            result[name] = data["data"]
            render_in[name] = data
            missing_all.extend(data["missing"])
    except OSError as exc:
        print("%s: I/O error collecting snapshot: %s" % (PROG, exc),
              file=sys.stderr)
        return 5

    exit_code = 4 if missing_all else 0

    if args.json:
        payload = {
            "tool": PROG,
            "version": VERSION,
            "generated_at": ISO_TIME,
            "os_family": "linux" if sys.platform.startswith("linux")
                         else sys.platform,
            "sections": result,
            "unavailable": sorted(set(missing_all)),
            "honest_limits": FOOTER,
        }
        print(json.dumps(payload, indent=2, sort_keys=False))
    else:
        for name in sections:
            print("== %s ==" % name)
            if args.compact:
                print(_compact_render(name, render_in[name]))
            else:
                print(render_section(name, render_in[name]))
            print()
        print(FOOTER)

    if missing_all:
        print("%s: note: some fields unavailable: %s"
              % (PROG, "; ".join(sorted(set(missing_all)))), file=sys.stderr)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
