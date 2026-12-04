# pocketbox

A read-only system snapshot CLI for small machines — VPS boxes, Termux, and
containers. One Python file, standard library only, no network access, no
dependencies. It prints a point-in-time snapshot of the machine: identity,
load, memory, local disks, top processes, listening ports, and (if run inside
a git repository) brief git context.

`pocketbox` is **not** a monitoring tool, not a security audit, and not
real-time. It is a snapshot at the instant it runs, and on non-Linux operating
systems many fields are simply unavailable — the output says so instead of
guessing.

## Install

No install needed. Either run it directly:

```sh
python3 pocketbox.py              # full snapshot
python3 pocketbox.py --compact    # one line per section
```

or copy the file somewhere on your `PATH`:

```sh
cp pocketbox.py ~/.local/bin/pocketbox
chmod +x ~/.local/bin/pocketbox
pocketbox
```

Python 3.9+ required. Nothing else.

## Flags

| Flag | Effect |
|---|---|
| `--json` | Machine-readable JSON payload (schema below) |
| `--section NAME` | Only the named section; repeatable (`system`, `load`, `memory`, `disks`, `procs`, `ports`, `git`) |
| `--compact` | Terse one-line rendering per section |
| `--version` | Print version |

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success; all requested sections fully available |
| 4 | Success, but some fields were unavailable (note printed to stderr) |
| 5 | Usage error (unknown flag/section) or I/O error while collecting |

## Example output

Real run of `python3 pocketbox.py` on a Linux box (hostname trimmed is real;
timestamps and numbers vary per run):

```
== system ==
hostname : hermes-wb
kernel   : 6.8.0-138-generic
uptime   : 2d 14h 35m

== load ==
load 1/5/15 min : 0.28 0.21 0.13

== memory ==
total : 7.4 GiB
used  : 2.4 GiB
free  : 5.1 GiB

== disks ==
device     mount                          type  total     used      free      use%
/dev/vda2  /run/host/os-release           ext4  58.9 GiB  18.1 GiB  40.8 GiB  30.7%
/dev/vdb   /etc/machine-id                xfs   49.9 GiB  1.2 GiB   48.7 GiB  2.4%
/dev/vdb   /etc/ssh/ssh_host_ed25519_key  xfs   49.9 GiB  1.2 GiB   48.7 GiB  2.4%
/dev/vdb   /home                          xfs   44.4 GiB  46.2 MiB  44.3 GiB  0.1%
/dev/vdb   /var/lib/docker                xfs   44.4 GiB  46.2 MiB  44.3 GiB  0.1%
/dev/vdb   /workspace                     xfs   44.4 GiB  46.2 MiB  44.3 GiB  0.1%
... (one row per local /dev/* mount)

== procs ==
top 5 by CPU time:
pid    command      cpu_s
68     containerd   142.49 s
196    dockerd      13.61 s
35309  chrome       1.60 s
35393  chrome       0.97 s
35222  xfce4-panel  0.90 s
top 5 by RSS:
pid    command  rss
35309  chrome   222.5 MiB
35393  chrome   181.8 MiB
35340  chrome   165.2 MiB
35568  chrome   160.4 MiB
35656  chrome   138.8 MiB

== ports ==
proto  local address
TCP    0.0.0.0:22
TCP    127.0.0.1:34223
TCP    127.0.0.1:42991
TCP    127.0.0.1:44801
TCP6   :::22

== git ==
branch   : main
commit   : 52892f71aa5e
dirty    : 6 changed file(s)

snapshot at this instant; some fields unavailable on this OS
```

`--json` emits a payload with top-level keys `tool`, `version`,
`generated_at`, `os_family`, `sections` (one object per section),
`unavailable` (list of field names that could not be read), and
`honest_limits`:

```json
{
  "tool": "pocketbox",
  "version": "0.1.0",
  "generated_at": "2026-12-04T08:23:41",
  "os_family": "linux",
  "sections": {
    "system": {
      "hostname": "hermes-wb",
      "kernel": "6.8.0-138-generic",
      "uptime_seconds": 225328.38,
      "uptime_human": "2d 14h 35m"
    },
    "memory": {
      "total_bytes": 7994224640,
      "used_bytes": 2572623872,
      "free_bytes": 5421600768
    }
  },
  "unavailable": [],
  "honest_limits": "snapshot at this instant; some fields unavailable on this OS"
}
```

## Honest limits

What works and what does not, per platform:

| Field | Linux | Other OSes | How |
|---|---|---|---|
| hostname | full | full | `socket.gethostname()` |
| kernel | full | best-effort (`os.uname()` string) | `/proc/sys/kernel/osrelease` |
| uptime | full | unavailable | `/proc/uptime`, fallback `/proc/stat` `btime` |
| load average | full | macOS/BSD via `os.getloadavg()`; Windows unavailable | `os.getloadavg()`, fallback `/proc/loadavg` |
| memory total/used/free | full | unavailable | `/proc/meminfo` (`MemAvailable`, falls back to `MemFree`) |
| disks | full for `/dev/*` mounts; pseudo-FS skipped | root mount only, no type | `/proc/mounts` (or `/etc/mtab`) + `os.statvfs` |
| top processes by CPU/RSS | full; CPU is *cumulative CPU time*, not instantaneous % | unavailable | `/proc/*/stat` utime+stime, rss pages |
| listening ports | full, parsed from `/proc/net/tcp{,6}`, `udp{,6}`; falls back to `ss -tulnH` if present | `ss` only if installed | never uses nmap, never scans |
| git context | full with `git` binary; without it: branch/commit read from `.git` files, dirty count unavailable | same (no network, no fetch) | `git rev-parse` / `git status --porcelain`, or manual `.git/HEAD` read |

Known caveats, honestly:

- **CPU figures are cumulative seconds** of CPU time used since process
  start, not "% of one core right now". Ranking by it is a useful proxy on
  long-lived servers, not a live meter.
- **UDP "listening"** uses the unconnected-socket state flag; the UDP model
  has no true LISTEN state, so this can over- or under-report.
- **Disk rows** dedupe by mountpoint and skip overlay/tmpfs pseudo mounts on
  Linux; bind mounts of the same device appear once per mountpoint.
- **Memory "free"** is `MemAvailable` (what the kernel says is actually
  usable), not the raw `MemFree` counter — it will look larger than `free`
  command's "free" column, and that is correct.
- Everything is read-only; pocketbox never writes, scans the network, or
  shells out except to `ss` (optional) and `git` (optional).

## Tests

```sh
./run_tests.sh          # or: python3 -m unittest test_pocketbox -v
```

The suite covers the `--json` schema, rendering of every section, and
graceful degradation when `/proc` paths are missing (mocked). CI runs the
same suite on GitHub Actions (ubuntu-latest).

## License

MIT — see LICENSE.
