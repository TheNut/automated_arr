#!/usr/bin/env python3
"""Find out why the apps are slow.

    sudo python3 tools/diagnose.py [--hours 24] [--group multimedia]

Times what the apps depend on (DNS, internet, disk, media folders), collects the container logs and
writes a summary. It changes nothing in your apps. Passwords, keys, tokens, email addresses and
public IP addresses are replaced before anything is saved (DNS server addresses are kept).
"""

from __future__ import annotations

import argparse
import collections
import datetime
import grp
import ipaddress
import json
import os
import re
import shutil
import socket
import ssl
import statistics
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

STACKS = Path("/opt/stacks")
SITES = ("image.tmdb.org", "api.themoviedb.org", "github.com")
SLOW_LOOKUP = 0.5  # seconds
MAX_LOG_LINES = 50000

# --------------------------------------------------------------------------- network probes


def dns_query(server: str, name: str, kind: int = 1, timeout: float = 6.0) -> tuple[float, str | None, str]:
    """Ask one DNS server directly. Returns (seconds, first IPv4 address, error)."""
    ident = os.getpid() & 0xFFFF
    question = b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0"
    packet = struct.pack(">6H", ident, 0x0100, 1, 0, 0, 0) + question + struct.pack(">2H", kind, 1)
    start = time.monotonic()
    try:
        family = socket.AF_INET6 if ":" in server else socket.AF_INET
        with socket.socket(family, socket.SOCK_DGRAM) as sock:
            sock.settimeout(timeout)
            sock.connect((server, 53))
            sock.send(packet)
            data = sock.recv(4096)
    except OSError as exc:
        return time.monotonic() - start, None, "no answer" if isinstance(exc, TimeoutError) else str(exc)
    took = time.monotonic() - start
    code = data[3] & 0x0F
    if code:
        return took, None, {2: "SERVFAIL", 3: "name not found", 5: "refused"}.get(code, f"error {code}")
    try:
        pos = 12 + len(question) + 4
        for _ in range(struct.unpack(">H", data[6:8])[0]):
            while data[pos] and data[pos] < 192:
                pos += data[pos] + 1
            pos += 2 if data[pos] >= 192 else 1
            rtype, _, _, length = struct.unpack(">2HIH", data[pos : pos + 10])
            pos += 10
            if rtype == 1 and length == 4:
                return took, socket.inet_ntoa(data[pos : pos + 4]), ""
            pos += length
    except (IndexError, struct.error):
        pass
    return took, None, ""


def probe(servers: list[str], rounds: int = 6) -> dict:
    """Time DNS servers and web sites from wherever this process runs."""
    result: dict = {"dns": {}, "sites": {}}
    address: dict[str, str] = {}
    for server in servers:
        rows = []
        failures = 0
        for i in range(rounds):
            # AAAA is asked too, because most apps wait for both answers
            for kind in (1, 28):
                name = SITES[i % len(SITES)]
                took, ip, error = dns_query(server, name, kind)
                rows.append([round(took, 3), error])
                failures = failures + 1 if error == "no answer" else 0
                if ip:
                    address.setdefault(name, ip)
            if failures >= 4:  # clearly dead, so don't wait for the rest
                break
        result["dns"][server] = rows
    for name in SITES:
        if name not in address:
            result["sites"][name] = {"error": "could not be looked up"}
            continue
        start = time.monotonic()
        try:
            with socket.create_connection((address[name], 443), timeout=8) as raw:
                connected = time.monotonic()
                with ssl.create_default_context().wrap_socket(raw, server_hostname=name):
                    secured = time.monotonic()
            result["sites"][name] = {
                "connect": round(connected - start, 3),
                "secure": round(secured - connected, 3),
            }
        except OSError as exc:
            result["sites"][name] = {"error": str(exc) or type(exc).__name__}
    return result


# --------------------------------------------------------------------------- helpers


def run(*cmd: str, timeout: float = 60) -> str:
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout


def nameservers(text: str) -> list[str]:
    found = [line.split()[1].split("%")[0] for line in text.splitlines() if re.match(r"nameserver\s+\S", line)]
    return list(dict.fromkeys(found))


def http_time(url: str, headers: dict[str, str] | None = None, timeout: float = 20) -> tuple[float, str]:
    start = time.monotonic()
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(urllib.request.Request(url, headers=headers or {}), timeout=timeout) as resp:
            resp.read(65536)
            status = str(resp.status)
    except urllib.error.HTTPError as exc:
        status = str(exc.code)
    except Exception as exc:
        status = "no answer" if "timed out" in str(exc) else type(exc).__name__
    return time.monotonic() - start, status


class Redactor:
    """Removes secrets, using the values on this server as well as general patterns."""

    PATTERNS = (
        (re.compile(r"(?i)((?:api[_-]?key|apikey|x-api-key|access_?token|token|passkey|authkey|torrent_pass|rsskey|"
                    r"pass(?:word|wd)?|pwd|secret|sid|session|cookie|authorization|private_?key|username|user)"
                    r"[\"']?\s*[=:]\s*[\"']?)(?:bearer\s+|basic\s+)?([^\s\"'&,;}<>]+)"), r"\1[removed]"),
        (re.compile(r"(?i)(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 [removed]"),
        (re.compile(r"(\w+://)[^/\s:@]+:[^/\s@]+@"), r"\1[removed]@"),
        (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[email]"),
        (re.compile(r"\b[0-9a-fA-F]{32,}\b"), "[long-id]"),
        (re.compile(r"\beyJ[A-Za-z0-9._-]{20,}"), "[token]"),
    )
    IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")

    def __init__(self, stacks: Path) -> None:
        values: set[str] = set()
        for env in stacks.glob("*/.env"):
            for line in self._read(env).splitlines():
                key, _, value = line.partition("=")
                if re.search(r"(?i)pass|pwd|key|token|secret|user", key):
                    values.add(value.strip().strip("\"'"))
        for xml in stacks.glob("*/config/config.xml"):
            values.update(re.findall(r"<ApiKey>([^<]+)<", self._read(xml)))
        for settings in stacks.glob("*/config/settings.json"):
            values.update(re.findall(r'"(?:apiKey|clientId|token|password)"\s*:\s*"([^"]+)"', self._read(settings)))
        self.keep: set[str] = set()  # DNS servers, which the summary is about
        self.values = sorted((v for v in values if len(v) >= 6), key=len, reverse=True)

    @staticmethod
    def _read(path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def _ip(self, match: re.Match) -> str:
        if match[0] in self.keep:
            return match[0]
        try:
            return "[public-ip]" if ipaddress.ip_address(match[0]).is_global else match[0]
        except ValueError:
            return match[0]

    def __call__(self, text: str) -> str:
        for value in self.values:
            text = text.replace(value, "[removed]")
        for pattern, replacement in self.PATTERNS:
            text = pattern.sub(replacement, text)
        return self.IPV4.sub(self._ip, text)


# --------------------------------------------------------------------------- checks


class Report:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.findings: list[tuple[int, str]] = []

    def title(self, text: str) -> None:
        self.lines += ["", f"== {text} =="]
        print(f"  {text}...", flush=True)

    def add(self, text: str = "") -> None:
        self.lines.append(text)

    def found(self, weight: int, text: str) -> None:
        if (weight, text) not in self.findings:
            self.findings.append((weight, text))


def containers() -> list[dict]:
    ids = run("docker", "ps", "-aq").split()
    if not ids:
        return []
    try:
        infos = json.loads(run("docker", "inspect", *ids))
    except ValueError:
        return []
    result = []
    for info in infos:
        state = info["State"]
        ports = (info.get("NetworkSettings") or {}).get("Ports") or {}
        published = {
            int(b["HostPort"]): key
            for key, bindings in ports.items()
            if key.endswith("/tcp")
            for b in bindings or []
            if b.get("HostPort")
        }
        result.append(
            {
                "name": info["Name"].lstrip("/"),
                "running": bool(state.get("Running")),
                "pid": state.get("Pid") or 0,
                "health": (state.get("Health") or {}).get("Status", ""),
                "oom": bool(state.get("OOMKilled")),
                "restarts": info.get("RestartCount", 0),
                "started": state.get("StartedAt", "")[:19],
                "mode": info.get("HostConfig", {}).get("NetworkMode", ""),
                "networks": sorted((info.get("NetworkSettings") or {}).get("Networks") or {}),
                "ports": published,
            }
        )
    return sorted(result, key=lambda c: c["name"])


def judge_dns(report: Report, where: str, rows_by_server: dict[str, list], *, compare: str | None = None) -> None:
    for server, rows in rows_by_server.items():
        times = [r[0] for r in rows]
        bad = [r[1] for r in rows if r[1] in ("no answer", "SERVFAIL", "refused") or "rror" in r[1]]
        slow = [t for t in times if t >= SLOW_LOOKUP]
        note = f"  <-- {len(bad)} failed" if bad else f"  <-- {len(slow)} slow" if slow else ""
        report.add(
            f"  {server:<18} typical {statistics.median(times):.2f}s, slowest {max(times):.2f}s "
            f"({len(rows)} lookups){note}"
        )
        if server == compare:
            continue
        if bad:
            report.found(100, f"DNS server {server} ({where}) failed {len(bad)} of {len(rows)} lookups ({bad[0]}).")
        elif slow:
            report.found(
                95, f"DNS server {server} ({where}) was slow in {len(slow)} of {len(rows)} lookups, up to {max(times):.1f}s."
            )


def judge_sites(report: Report, where: str, sites: dict[str, dict]) -> None:
    failed = [name for name, row in sites.items() if "error" in row]
    if failed:
        report.found(70, f"Could not reach {', '.join(failed)} from {where}: {sites[failed[0]]['error']}.")
    for name, row in sites.items():
        if "error" in row:
            report.add(f"  {name:<22} {row['error']}")
            continue
        report.add(f"  {name:<22} connect {row['connect']:.2f}s, secure {row['secure']:.2f}s")
        if row["connect"] + row["secure"] > 1.5:
            report.found(60, f"Connecting to {name} from {where} took {row['connect'] + row['secure']:.1f}s.")


def check_network(report: Report, items: list[dict], clean: Redactor) -> None:
    report.title("DNS and internet, from the server")
    text = Path("/etc/resolv.conf").read_text(errors="replace") if Path("/etc/resolv.conf").exists() else ""
    servers = nameservers(text)
    report.add("  /etc/resolv.conf: " + (", ".join(servers) or "no DNS servers"))
    if any(s.startswith("127.") for s in servers):
        upstream = Path("/run/systemd/resolve/resolv.conf")
        if upstream.exists():
            extra = nameservers(upstream.read_text(errors="replace"))
            report.add("  which forwards to: " + ", ".join(extra))
            servers += [s for s in extra if s not in servers]
    compare = "1.1.1.1"
    clean.keep.update(servers, [compare])
    found = probe([*servers, *([] if compare in servers else [compare])])
    judge_dns(report, "used by the server", found["dns"], compare=None if compare in servers else compare)
    if compare not in servers:
        report.add(f"  ({compare} is Cloudflare, only for comparison)")
    judge_sites(report, "the server", found["sites"])

    # Containers on the same network with the same DNS behave the same, so one of each is enough
    groups: dict[tuple, list[dict]] = {}
    for item in items:
        if not item["running"] or not item["pid"] or item["mode"] in ("host", "none"):
            continue
        if item["mode"].startswith("container:"):
            continue  # shares the gateway's network, which is tested on its own
        found_servers = nameservers(run("docker", "exec", item["name"], "cat", "/etc/resolv.conf", timeout=15))
        clean.keep.update(found_servers)
        if found_servers:
            groups.setdefault((*item["networks"], "|", *found_servers), []).append({**item, "dns": found_servers})
    for members in groups.values():
        chosen = next((m for m in members if m["name"] in ("seerrng", "seerr")), members[0])
        report.title(f"DNS and internet, from inside {chosen['name']}")
        others = [m["name"] for m in members if m is not chosen]
        if others:
            report.add("  Same network and DNS: " + ", ".join(others))
        output = run(
            "nsenter", "-t", str(chosen["pid"]), "-n",
            sys.executable, "-I", str(Path(__file__).resolve()), "--probe", *chosen["dns"],
            timeout=240,
        )
        try:
            inside = json.loads(output)
        except ValueError:
            report.add("  Could not be tested")
            continue
        judge_dns(report, f"inside {chosen['name']}", inside["dns"])
        judge_sites(report, chosen["name"], inside["sites"])


def check_apps(report: Report, items: list[dict], stacks: Path) -> None:
    report.title("How quickly each app answers on this server")
    for item in items:
        flags = []
        if not item["running"]:
            flags.append("not running")
        if item["health"] == "unhealthy":
            flags.append("unhealthy")
            report.found(65, f"{item['name']} reports that it is unhealthy.")
        if item["oom"]:
            flags.append("ran out of memory")
            report.found(90, f"{item['name']} was stopped for running out of memory.")
        if item["restarts"]:
            flags.append(f"restarted {item['restarts']} times by itself")
            if item["restarts"] >= 3:
                report.found(65, f"{item['name']} has restarted by itself {item['restarts']} times.")
        report.add(f"  {item['name']} (since {item['started']}){': ' + ', '.join(flags) if flags else ''}")
        for port, inside in sorted(item["ports"].items()):
            results = [http_time(f"http://127.0.0.1:{port}/", timeout=15)]
            if not results[0][1].isdigit():
                report.add(f"      port {port} ({inside}): not a web page [{results[0][1]}]")
                continue
            results += [http_time(f"http://127.0.0.1:{port}/", timeout=15) for _ in range(2)]
            slowest = max(r[0] for r in results)
            report.add(f"      port {port} ({inside}): " + ", ".join(f"{t:.2f}s [{s}]" for t, s in results))
            if slowest > 2:
                report.found(55, f"{item['name']} took {slowest:.1f}s to answer on port {port}, even on this server.")

    ports = {i["name"]: next(iter(sorted(i["ports"])), None) for i in items if i["running"]}
    for app in ("seerrng", "seerr"):
        port = ports.get(app)
        try:
            key = json.loads((stacks / app / "config/settings.json").read_text())["main"]["apiKey"]
        except (OSError, ValueError, KeyError):
            continue
        if not port:
            continue
        report.title(f"What {app} does when you open its pages")
        for label, path in (
            ("its own status (no internet)", "status"),
            ("requests (its database)", "request?take=20"),
            ("popular movies (TMDB)", "discover/movies"),
            ("popular shows (TMDB)", "discover/tv"),
            ("trending (TMDB)", "discover/trending"),
        ):
            times = [http_time(f"http://127.0.0.1:{port}/api/v1/{path}", {"X-Api-Key": key}, 40) for _ in range(2)]
            report.add(f"  {label:<30} first {times[0][0]:.2f}s [{times[0][1]}], again {times[1][0]:.2f}s [{times[1][1]}]")
            if times[0][0] > 2:
                reason = "waiting for the internet" if "TMDB" in label else "slow by itself, not because of the internet"
                report.found(75, f"{app}: {label.split(' (')[0]} took {times[0][0]:.1f}s ({reason}).")


def check_system(report: Report) -> None:
    report.title("Processor, memory and disks")

    def disks() -> dict[str, int]:
        rows = (line.split() for line in Path("/proc/diskstats").read_text().splitlines())
        return {r[2]: int(r[12]) for r in rows if re.fullmatch(r"sd[a-z]+|nvme\d+n\d+|vd[a-z]+", r[2])}

    try:
        before = disks()
        time.sleep(5)
        busy = {d: (v - before.get(d, v)) / 50 for d, v in disks().items()}
        cpus = os.cpu_count() or 1
        load = os.getloadavg()
        report.add(f"  Load {load[0]:.1f} / {load[1]:.1f} / {load[2]:.1f} on {cpus} processor threads")
        if load[1] > cpus * 1.5:
            report.found(80, f"The server is overloaded: load {load[1]:.1f} on {cpus} threads.")
        memory = dict(re.findall(r"^(\w+):\s+(\d+)", Path("/proc/meminfo").read_text(), re.M))
        total, free = int(memory["MemTotal"]) / 2**20, int(memory["MemAvailable"]) / 2**20
        swap = (int(memory["SwapTotal"]) - int(memory["SwapFree"])) / 2**20
        report.add(f"  Memory {free:.1f} GB available of {total:.1f} GB, {swap:.1f} GB in swap")
        if free / total < 0.08:
            report.found(85, f"Memory is nearly full: {free:.1f} GB available of {total:.1f} GB.")
        for name, percent in busy.items():
            report.add(f"  Disk {name} busy {percent:.0f}% of the time")
            if percent > 80:
                report.found(80, f"Disk {name} is busy {percent:.0f}% of the time.")
        for kind, meaning in (("cpu", "the processor"), ("io", "a disk or the NAS"), ("memory", "memory")):
            path = Path(f"/proc/pressure/{kind}")
            if path.exists():
                value = float(re.search(r"some .*?avg300=([\d.]+)", path.read_text())[1])
                report.add(f"  Programs waiting for {meaning}: {value:.0f}% of the last 5 minutes")
                if value > 25:
                    report.found(75, f"Programs spent {value:.0f}% of the last 5 minutes waiting for {meaning}.")
        for path in ("/", str(STACKS)):
            usage = shutil.disk_usage(path) if Path(path).exists() else None
            if usage and usage.free / usage.total < 0.05:
                report.found(85, f"The disk holding {path} is {100 * usage.used / usage.total:.0f}% full.")
    except (OSError, KeyError, TypeError, ValueError) as exc:
        report.add(f"  Partly unavailable ({type(exc).__name__})")
    stats = run("docker", "stats", "--no-stream", "--format", "{{.CPUPerc}}\t{{.MemUsage}}\t{{.Name}}")
    rows = [line.split("\t") for line in stats.splitlines() if line.count("\t") == 2]
    rows.sort(key=lambda r: -float(r[0].rstrip("%") or 0) if re.match(r"[\d.]+%", r[0]) else 0)
    for cpu, used, name in rows:
        report.add(f"  {name:<20} processor {cpu:>8}   memory {used}")


def check_storage(report: Report) -> None:
    mounts = []
    for line in Path("/proc/mounts").read_text().splitlines():
        source, target, kind = line.split()[:3]
        if kind in ("nfs", "nfs4", "cifs", "fuse.mergerfs", "mergerfs"):
            mounts.append((target.replace("\\040", " "), kind))
    if not mounts:
        return
    report.title("Media folders")
    for target, kind in dict.fromkeys(mounts):
        times = []
        for _ in range(3):
            start = time.monotonic()
            try:
                subprocess.run(["ls", "-l", target], capture_output=True, timeout=20)
                times.append(time.monotonic() - start)
            except subprocess.TimeoutExpired:
                times.append(20.0)
        report.add(f"  {target} ({kind}): " + ", ".join(f"{t:.2f}s" for t in times))
        if max(times) >= 2:
            report.found(70, f"Listing {target} took up to {max(times):.1f}s, so the NAS or its connection is slow.")


PROBLEMS = (
    ("DNS lookup failures", r"EAI_AGAIN|ENOTFOUND|getaddrinfo|name or service not known|temporary failure in name|"
                            r"name does not resolve|resource temporarily unavailable \([\w.-]+:\d+\)|no such host"),
    ("timeouts", r"\btimed[ -]?out\b|(?<!ping )\btimeout (?:of|exceeded|error|expired|while|after)|ETIMEDOUT|ECONNABORTED|"
                 r"\b(?:connect|connection|read|request|gateway)[ _-]timeout\b|Timeout(?:Error|Exception)|"
                 r"deadline exceeded|HttpClient\.Timeout"),
    ("busy database", r"database (?:is|table is) locked|SQLITE_BUSY"),
    ("refused connections", r"ECONNREFUSED|connection refused"),
    ("dropped connections", r"ECONNRESET|connection reset|socket hang up|broken pipe"),
    ("rate limits", r"too many requests|\b(?:http|status|code|error)\W{0,3}(?:code\W{0,3})?429\b|"
                    r"rate.?limit(?:ed|ing)?\b.{0,20}(?:exceed|reach|hit)|(?:exceed|reach|hit).{0,20}rate.?limit"),
    ("out of memory", r"out of memory|heap limit|OutOfMemory"),
)


def local_time(stamp: str) -> str:
    """Turn Docker's UTC time into this server's own time."""
    try:
        moment = datetime.datetime.fromisoformat(stamp).replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return stamp
    return moment.astimezone().strftime("%H:%M")


def check_logs(report: Report, items: list[dict], hours: int, folder: Path, clean: Redactor) -> None:
    report.title(f"Problems in the logs (last {hours} hours)")
    folder.mkdir()
    totals: collections.Counter = collections.Counter()
    for item in items:
        try:
            done = subprocess.run(
                ["docker", "logs", "--timestamps", "--since", f"{hours}h", "--tail", str(MAX_LOG_LINES), item["name"]],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", timeout=120,
            )
            text = clean(done.stdout)
        except (OSError, subprocess.TimeoutExpired):
            report.add(f"  {item['name']}: log could not be read")
            continue
        safe_name = re.sub(r"[^\w.-]", "_", item["name"])
        (folder / f"{safe_name}.log").write_text(text, encoding="utf-8")
        counts: collections.Counter = collections.Counter()
        hosts: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
        samples: collections.Counter = collections.Counter()
        earlier = 0
        latest = ""
        for line in text.splitlines():
            for label, pattern in PROBLEMS:
                if re.search(pattern, line, re.I):
                    # Docker's timestamps and start times are both in UTC
                    if line[:19] < item["started"]:
                        earlier += 1
                        break
                    latest = line[:16]
                    counts[label] += 1
                    host = re.search(r'"upstreamHost":"([^"]+)"|https?://([\w.-]+)|\(([\w-]+(?:\.[\w-]+)+):\d+\)', line)
                    if host:
                        hosts[label][next(g for g in host.groups() if g)] += 1
                    body = re.sub(r"^\S+\s", "", line)
                    samples[re.sub(r"\d+", "#", body)[:170]] += 1
                    break
        if not counts and not earlier:
            continue
        totals.update(counts)
        report.add(f"  {item['name']} (since it started{f', latest {local_time(latest)}' if latest else ''}):")
        if earlier:
            report.add(f"      {earlier} more from before its last start, not counted here")
        for label, count in counts.most_common():
            top = ", ".join(f"{h} x{n}" for h, n in hosts[label].most_common(3))
            report.add(f"      {label}: {count}" + (f"  ({top})" if top else ""))
            if label == "busy database" and count >= 5:
                report.found(60, f"{item['name']}'s database was locked {count} times.")
            if label in ("DNS lookup failures", "timeouts") and count >= 10:
                report.found(50 if label == "timeouts" else 68, f"{item['name']} logged {count} {label}" + (f", mostly {top}." if top else "."))
        for sample, count in samples.most_common(3):
            report.add(f"        {count}x {sample}")
    if not totals:
        report.add("  None since the apps last started")


def share(folder: Path, uid: int, gid: int) -> None:
    """Give the results to one user and group. Nobody else can open them."""
    for path in (*folder.rglob("*"), folder):
        os.chown(path, uid, gid)
        path.chmod(0o770 if path.is_dir() else 0o660)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--hours", type=int, default=24, help="how far back to read the logs (default 24)")
    parser.add_argument("--group", help="group that may open the results (default: your own)")
    parser.add_argument("--probe", nargs="+", metavar="DNS", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.probe:
        print(json.dumps(probe(args.probe)))
        return 0
    if os.geteuid() != 0:
        print("Run this with sudo: sudo python3 tools/diagnose.py")
        return 1
    if not shutil.which("docker"):
        print("Docker was not found on this machine.")
        return 1

    gid = int(os.environ.get("SUDO_GID", 0))
    if args.group:
        try:
            gid = grp.getgrnam(args.group).gr_gid
        except KeyError:
            print(f"There is no group called {args.group}.")
            return 1

    os.umask(0o077)
    stamp = datetime.datetime.now()
    folder = Path.cwd() / f"arr-diagnostics-{stamp:%Y%m%d-%H%M%S}"
    folder.mkdir()
    print("Checking. This takes 2 to 5 minutes and changes nothing in your apps.")
    clean, report, items = Redactor(STACKS), Report(), containers()
    checks = (
        lambda: check_system(report),
        lambda: check_network(report, items, clean),
        lambda: check_storage(report),
        lambda: check_apps(report, items, STACKS),
        lambda: check_logs(report, items, args.hours, folder / "logs", clean),
    )
    for check in checks:
        try:
            check()
        except Exception as exc:  # one failed check must not lose the others
            report.add(f"  This check stopped early: {type(exc).__name__}: {exc}")
    report.findings.sort(key=lambda f: -f[0])
    top = [f"Diagnostics from {stamp:%Y-%m-%d %H:%M}", "", "MOST LIKELY CAUSES, WORST FIRST"]
    top += [f"  {i}. {text}" for i, (_, text) in enumerate(report.findings, 1)] or [
        "  Nothing stood out. Run this again while the apps feel slow."
    ]
    summary = clean("\n".join([*top, *report.lines])) + "\n"
    (folder / "summary.txt").write_text(summary, encoding="utf-8")
    share(folder, int(os.environ.get("SUDO_UID", 0)), gid)
    print("\n" + clean("\n".join(top)))
    print(f"\nFull summary: {folder / 'summary.txt'}\nLogs:         {folder / 'logs'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
