#!/usr/bin/env python3
"""Hop heartbeat agent. Requires Python 3.10+; intended for Linux VPSes."""

import argparse
import ast
import concurrent.futures
import contextlib
import datetime as dt
import functools
import gc
import getpass
import hashlib
import http.client
import ipaddress
import json
import math
import os
from pathlib import Path
import platform
import random
import re
import shutil
import signal
import socket
import ssl
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import warnings

VERSION = "2.14.0"
INTERVAL = 1
RETRY_MIN_DELAY = 2
PROBE_INTERVAL = 300
PROBE_WATCHDOG_SECONDS = 150.0
PROBE_TIMEOUT = 5.0
OBS_TIMEOUT = 2.5
OBS_PROBES = 3
OBS_PROBE_TIMEOUT = 1.2
OBS_PROBE_GAP = 0.15
OBS_RETRANSMIT_MS = 1000.0
TRACE_INTERVAL = 86400
GEO_INTERVAL = 21600
BLOCK_PROBES = 4
MAX_OBS_TARGETS = 320
MAX_OBS_LATENCIES = 512
TIMEOUT = 10
MAX_BACKOFF = 300
MAX_JSON = 262_144
START = time.monotonic()

_CN_BACKBONE_PREFIXES = (
    (ipaddress.ip_network('59.43.0.0/16'), 4809),
    (ipaddress.ip_network('202.97.0.0/16'), 4134),
    (ipaddress.ip_network('219.158.0.0/16'), 4837),
    (ipaddress.ip_network('218.105.0.0/16'), 9929),
    (ipaddress.ip_network('210.51.0.0/16'), 9929),
    (ipaddress.ip_network('223.120.0.0/16'), 58453),
    (ipaddress.ip_network('223.121.0.0/16'), 58807),
    (ipaddress.ip_network('221.183.0.0/16'), 9808),
    (ipaddress.ip_network('111.24.0.0/14'), 9808),
)

_SPEED_CTRL_SERVERS = (
    'https://dlcv2.cnspeedtest.cn:8443',
    'http://dlc.duoweisoft.com:8096',
    'http://dlcv2.duoweisoft.com:8088',
)
_SPEED_PKG = 'com.cnspeedtest.globalspeed'
_SPEED_APP = 'globalspeed'
_SPEED_SALT = '12345555'
_SPEED_UA_DALVIK = 'Dalvik/2.1.0 (Linux; U; Android 14; NE2210 Build/TP1A.220624.014)'
_SPEED_UA_BROWSER = 'Mozilla/5.0 (Windows NT 10.0; WOW64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/100.0.4896.60 Safari/537.36'
_SPEED_UA_UPLOAD = 'Dalvik/1.6.0 (Linux; U; Android 4.2.2; GT-I9505 Build/JDQ39)'
_SPEED_BOUNDARY = '00content0boundary00'
_TCP_INFO_OPT = getattr(socket, 'TCP_INFO', 11)


class AgentError(Exception):
    def __init__(self, message, *, retry=False):
        super().__init__(message)
        self.retry = retry


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def base_url(value):
    if not isinstance(value, str) or any(ord(c) < 33 or ord(c) == 127 for c in value):
        raise AgentError("Invalid server URL. Enter the base HTTPS URL.")
    try:
        parts = urllib.parse.urlsplit(value)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise AgentError("Invalid server URL.") from None
    if (not host or '\\' in value or parts.username is not None or parts.password is not None
            or '?' in value or '#' in value or parts.path not in ('', '/')
            or port == 0):
        raise AgentError("Enter the server origin only: scheme, hostname and optional port.")
    if parts.scheme == 'https' or (parts.scheme == 'http' and host in ('localhost', '127.0.0.1', '::1')):
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, '', '', ''))
    raise AgentError("HTTPS is required; HTTP is reserved for localhost, 127.0.0.1 and ::1.")


def check_token(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 4096 or any(not 33 <= ord(c) <= 126 for c in value):
        raise AgentError("Token is empty or has an invalid format.")
    return value


def read_token(from_stdin):
    if from_stdin:
        return check_token(sys.stdin.readline(4098).rstrip('\r\n'))
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', getpass.GetPassWarning)
            return check_token(getpass.getpass('Enrollment token: '))
    except (getpass.GetPassWarning, EOFError, OSError):
        raise AgentError("Hidden token input is unavailable. Pipe the token to --token-stdin.") from None


class _PersistentTransport(threading.local):
    """Each thread owns its idle connections, one per server origin."""

    def __init__(self):
        self.connections = {}

    def close(self):
        while self.connections:
            _, conn = self.connections.popitem()
            conn.close()

    def post(self, url, path, body, headers):
        parts = urllib.parse.urlsplit(base_url(url))
        scheme, host = parts.scheme, parts.hostname
        port = parts.port or (443 if scheme == 'https' else 80)
        origin = (scheme, host, port)
        while True:
            # Only a fully consumed response can put the connection back.
            conn = self.connections.pop(origin, None)
            reused = conn is not None
            try:
                if not reused:
                    if scheme == 'https':
                        conn = http.client.HTTPSConnection(host, port, timeout=TIMEOUT, context=ssl.create_default_context())
                    else:
                        conn = http.client.HTTPConnection(host, port, timeout=TIMEOUT)
                conn.request('POST', path, body=body, headers=headers)
                with conn.getresponse() as resp:
                    status = resp.status
                    if 300 <= status < 400:
                        raise AgentError(f'HTTP {status}: redirect blocked; configure the final server HTTPS origin.')
                    raw = resp.read(MAX_JSON + 1)
                    if len(raw) > MAX_JSON:
                        raise AgentError('Server response exceeded the size limit.')
                    # A bounded read can silently return a truncated Content-Length body.
                    if resp.length:
                        raise http.client.IncompleteRead(raw, resp.length)
                    keep_alive = not resp.will_close and 'close' not in resp.getheader('Connection', '').lower()
                if keep_alive:
                    self.connections[origin] = conn
                return status, raw
            except (OSError, EOFError, http.client.HTTPException, ValueError) as err:
                # The popped socket may have expired while idle. A fresh attempt never retries.
                if reused and isinstance(err, (OSError, EOFError, http.client.CannotSendRequest, http.client.BadStatusLine)):
                    continue
                if (isinstance(err, ssl.SSLCertVerificationError)
                        or isinstance(getattr(err, 'reason', None), ssl.SSLCertVerificationError)):
                    raise AgentError('TLS certificate verification failed. Check the server certificate and system clock.') from None
                if 'Tunnel connection failed: 407' in str(err):
                    raise AgentError('HTTP 407: outbound proxy requires authentication.') from None
                raise AgentError('Connection failed or timed out contacting the server.', retry=True) from None
            finally:
                if conn is not None and origin not in self.connections:
                    conn.close()


_transport = _PersistentTransport()


def close_persistent_connections():
    """Close only the calling thread's cached connections."""
    _transport.close()


def post(url, path, payload, token=None):
    headers = {'Content-Type': 'application/json', 'Accept': 'application/json',
               'Connection': 'keep-alive', 'User-Agent': 'HopAgent/' + VERSION}
    if token is not None:
        headers['Authorization'] = 'Bearer ' + token
    body = json.dumps(payload, separators=(',', ':')).encode('utf-8')
    status, raw = _transport.post(url, path, body, headers)
    if status == 401:
        raise AgentError('HTTP 401: enrollment token or stored agent credential was rejected.')
    if status == 403:
        raise AgentError('HTTP 403: server denied this agent or enrollment request.')
    if status == 407:
        raise AgentError('HTTP 407: outbound proxy requires authentication.')
    if not 200 <= status < 300:
        raise AgentError(f'HTTP {status}: server rejected the request.', retry=status in (408, 425, 429) or 500 <= status < 600)
    try:
        result = json.loads(raw)
    except (ValueError, RecursionError):
        raise AgentError('Server returned invalid JSON.') from None
    if not isinstance(result, dict):
        raise AgentError('Server returned an unexpected response.')
    return result


def deliver(url, token, path, payload, attempts=3):
    """Send a finished check to the panel, giving up quietly when the panel refuses it or stays unreachable."""
    for attempt in range(1, attempts + 1):
        try:
            return post(url, path, payload, token=token)
        except AgentError as err:
            if not err.retry:
                break
        if attempt < attempts:
            time.sleep(2 * attempt)


def _compute_initial_due_mono(now_mono, now_epoch, startup_delay, interval, last_run_at=0, stagger_sec=0):
    """When a check first runs after the agent starts; `stagger_sec` differs per machine to spread the load."""
    if not last_run_at:
        return now_mono + startup_delay + stagger_sec % 120
    remaining = interval - max(0, now_epoch - last_run_at)
    if remaining > 0:
        return now_mono + max(startup_delay, remaining + stagger_sec)
    return now_mono + startup_delay + stagger_sec


class Background:
    """Runs a job on a thread of its own, one run at a time."""

    def __init__(self, name, patience=math.inf):
        self.name = name
        self.patience = patience
        self.thread = None
        self.started_at = 0.0

    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def busy(self):
        """Running, and not for so long that the run must be stuck."""
        return self.running() and time.monotonic() - self.started_at < self.patience

    def start(self, job, *args, wait=False):
        self.started_at = time.monotonic()
        self.thread = threading.Thread(target=job, args=args, name=self.name, daemon=True)
        self.thread.start()
        if wait:
            self.thread.join()


class Refresher:
    """Remembers the answer of a slow lookup and renews it in the background."""

    def __init__(self, name, lookup, keep, retry):
        self.background = Background(name)
        self.lookup = lookup
        self.keep = keep
        self.retry = retry
        self.value = None
        self.next_at = -math.inf

    def _refresh(self):
        value = None
        try:
            value = self.lookup()
        finally:
            self.value = value or self.value
            self.next_at = time.monotonic() + (self.keep if value else self.retry)

    def current(self, wait=False):
        if time.monotonic() >= self.next_at and not self.background.running():
            self.background.start(self._refresh, wait=wait)
        return self.value


class Check:
    """A check that runs on the panel's schedule and whenever the panel asks for it."""

    def __init__(self, name, job, send, delay, *, on_request=False, patience=math.inf):
        self.background = Background(name, patience)
        self.job = job
        self.send = send
        self.delay = delay  # after the agent starts, so that a restart does not begin with everything at once
        self.on_request = on_request  # the panel may ask for it even while its schedule is switched off
        self.plan = None
        self.next_at = math.inf
        self.last_trigger = 0

    def poll(self, cfg):
        now = time.monotonic()
        interval = cfg['interval'] or math.inf  # 0: only on request
        plan = interval, cfg.get('initial_delay', self.delay)
        if plan != self.plan:
            self.plan = plan
            self.next_at = math.inf if interval == math.inf else _compute_initial_due_mono(
                now, int(time.time()), plan[1], interval, cfg['last_run_at'], cfg['stagger_sec'])
        if self.background.busy():
            return
        enabled, trigger = cfg['enabled'], cfg['trigger_at']
        requested = trigger > self.last_trigger and (enabled or self.on_request)
        # Still running although no longer busy means stuck: do not wait another interval for a result.
        if requested or enabled and (now >= self.next_at or self.background.running()):
            if requested:
                self.last_trigger = trigger
            self.next_at = now + interval
            self.background.start(self.job, self.send, cfg)


def _run_all(jobs, workers, timeout):
    """Run {key: function} on threads and yield (key, result) as each is done, leaving out what fails or takes too long."""
    if not jobs:
        return
    pool = concurrent.futures.ThreadPoolExecutor(min(workers, len(jobs)))
    futures = {pool.submit(job): key for key, job in jobs.items()}
    try:
        for future in concurrent.futures.as_completed(futures, timeout):
            if not future.exception():
                yield futures[future], future.result()
    except concurrent.futures.TimeoutError:
        pass
    finally:
        # Without waiting: a stuck name lookup cannot be interrupted.
        pool.shutdown(wait=False, cancel_futures=True)


def check_id(value):
    if (isinstance(value, bool) or not isinstance(value, (str, int))
            or not 1 <= len(str(value).strip()) <= 256):
        raise AgentError('Invalid node ID in agent response or state.')
    return value


def store_state(path, data):
    if os.path.lexists(path):
        raise AgentError('State file already exists; choose a different path.')
    fd, temp = tempfile.mkstemp(prefix='.app-agent-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fp:
            if os.name == 'posix':
                os.fchmod(fp.fileno(), 0o600)
            json.dump(data, fp, separators=(',', ':'))
            fp.write('\n')
            fp.flush()
            os.fsync(fp.fileno())
        # Create the final directory entry atomically without replacing an existing one.
        try:
            os.link(temp, path)
        except FileExistsError:
            raise AgentError('State file already exists; enrollment did not replace it.') from None
    finally:
        os.unlink(temp)


def load_state(path):
    try:
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
        if path.is_symlink():
            raise AgentError('State must not be a symbolic link.')
        with os.fdopen(os.open(path, flags), 'rb') as fp:
            info = os.fstat(fp.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise AgentError('State must be a regular file.')
            if os.name == 'posix' and (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600):
                raise AgentError('State must be owned by the agent user with permissions 0600.')
            raw = fp.read(MAX_JSON + 1)
        if len(raw) > MAX_JSON:
            raise AgentError('State file exceeded the size limit.')
        data = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        raise AgentError('Could not read the agent state file.') from None
    if not isinstance(data, dict):
        raise AgentError('Invalid agent state file.')
    check_id(data.get('id'))
    return base_url(data.get('url')), check_token(data.get('token'))


def _read(path, limit=-1):
    """Text of a file under /proc, /sys or /etc; empty when it cannot be read."""
    try:
        with open(path, encoding='utf-8', errors='replace') as fp:
            return fp.read(limit)
    except OSError:
        return ''


def _read_int(path):
    text = _read(path, 64).strip()
    return int(text) if text.isdigit() else None


def uptime_seconds():
    try:
        return int(float(_read('/proc/uptime', 128).split()[0]))
    except (IndexError, ValueError):
        return int(time.monotonic() - START)


def ipv6_configured():
    # Only inspect local interface configuration; no DNS, sockets or probes.
    for line in _read('/proc/net/if_inet6').splitlines():
        words = line.split()
        # Linux scope 00: globally scoped IPv6, not loopback or link-local.
        if len(words) == 6 and words[3] == '00' and words[5] != 'lo':
            return True
    return False


def _clean_geo_text(value, limit=80):
    if not isinstance(value, str):
        return ''
    s = ' '.join(value.split()).strip()
    if not s or any(ord(ch) < 32 for ch in s):
        return ''
    return s[:limit]


def _parse_geo_coord(value, limit):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if not (-limit <= v <= limit):
        return None
    return round(v, 4)


def fetch_geo_info(timeout=4.0):
    """Fetch redacted public egress geolocation (never returns the IP address)."""
    sources = (
        'https://ipinfo.io/json',
        'https://ipwho.is/',
        'https://get.geojs.io/v1/ip/geo.json',
    )
    ctx = ssl.create_default_context()
    for url in sources:
        try:
            req = urllib.request.Request(url, headers={'User-Agent': f'hop-agent/{VERSION}'})
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                raw = resp.read(16384)
            data = json.loads(raw.decode('utf-8'))
            if not isinstance(data, dict) or data.get('success') is False:
                continue
            cc = _clean_geo_text(data.get('country_code') or data.get('country'), 2).upper()
            if len(cc) != 2 or not cc.isalpha():
                continue
            lat = _parse_geo_coord(data.get('latitude'), 90.0)
            lon = _parse_geo_coord(data.get('longitude'), 180.0)
            if (lat is None or lon is None) and isinstance(data.get('loc'), str) and ',' in data['loc']:
                parts = data['loc'].split(',', 1)
                lat = _parse_geo_coord(parts[0].strip(), 90.0)
                lon = _parse_geo_coord(parts[1].strip(), 180.0)
            if lat is None or lon is None:
                continue
            country = _clean_geo_text(data.get('country') if len(str(data.get('country') or '')) > 2 else '', 60)
            region = _clean_geo_text(data.get('region'), 60)
            city = _clean_geo_text(data.get('city'), 60)
            return {
                'country_code': cc,
                'country': country,
                'region': region,
                'city': city,
                'lat': lat,
                'lon': lon,
            }
        except (OSError, ValueError, urllib.error.URLError):
            continue
    return None


def detect_public_ipv6():
    """Whether IPv6 connections leave this machine, including through address translation."""
    return any(_tcp_rtt(ip, 443, 1.5) is not None for ip in ('2606:4700:4700::1111', '2001:4860:4860::8888'))


def _families():
    return ('ipv4', 'ipv6') if detect_public_ipv6() else ('ipv4',)


_CGROUP_MEM_CEILING = 1 << 56


def _parse_cpuset_count(text):
    """Number of CPUs in a Linux cpuset list such as '0-3,6', or None."""
    try:
        spans = [[int(cpu) for cpu in chunk.split('-')] for chunk in text.split(',') if chunk.strip()]
    except ValueError:
        return None
    return sum(span[-1] - span[0] + 1 for span in spans) or None


def _cgroup_vcpu_limit(root='/sys/fs/cgroup'):
    """CPUs a container may use according to its cgroup (v2 or v1) CPU set and quota, or None."""
    limits = []
    for name in ('cpuset.cpus.effective', 'cpuset.cpus', 'cpuset/cpuset.effective_cpus', 'cpuset/cpuset.cpus'):
        count = _parse_cpuset_count(_read(f'{root}/{name}'))
        if count:
            limits.append(count)
            break
    for quota in (_read(f'{root}/cpu.max').split(),
                  [_read(f'{root}/cpu/cpu.cfs_quota_us').strip(), _read(f'{root}/cpu/cpu.cfs_period_us').strip()]):
        if len(quota) == 2 and quota[0].isdigit() and quota[1].isdigit() and int(quota[1]) > 0:
            limits.append(max(1, math.ceil(int(quota[0]) / int(quota[1]))))
    return min(limits, default=None)


def _cgroup_memory_bounds(root='/sys/fs/cgroup'):
    """(used, limit) in bytes when a container's cgroup (v2 or v1) caps its memory, else (None, None)."""
    for limit_file, used_file, stat_file in (
        ('memory.max', 'memory.current', 'memory.stat'),
        ('memory/memory.limit_in_bytes', 'memory/memory.usage_in_bytes', 'memory/memory.stat'),
    ):
        limit = _read_int(f'{root}/{limit_file}')
        if limit and limit < _CGROUP_MEM_CEILING:
            used = _read_int(f'{root}/{used_file}')
            if used is not None:
                # v1 lists the group's own figure first and the total including its children after it.
                cache = re.findall(r'^(?:total_)?inactive_file (\d+)', _read(f'{root}/{stat_file}'), re.M)
                used = min(limit, max(0, used - int(cache[-1] if cache else 0)))
            return used, limit
    return None, None


def detect_os_label():
    """Distribution and kernel, such as 'Alpine 3.24 (6.12.1-0-lts)'."""
    try:
        info = platform.freedesktop_os_release()
    except (OSError, ValueError):
        return f'{platform.system()} {platform.release()}'
    distro, version = info['ID'].lower(), info.get('VERSION_ID', '')
    name = {'alpine': 'Alpine', 'debian': 'Debian', 'ubuntu': 'Ubuntu'}.get(distro, info['NAME'])
    if distro == 'alpine':
        version = '.'.join(version.split('.')[:2])
    label = f'{name} {version}' if version and version not in name else info['PRETTY_NAME']
    return f"{' '.join(label.split())} ({platform.release()})"[:150]


def _meminfo(path='/proc/meminfo'):
    """The sizes in /proc/meminfo, in bytes."""
    return {key: int(kib) * 1024 for key, kib in re.findall(r'^(\w+):\s+(\d+) kB$', _read(path), re.M)}


def memory_usage(path='/proc/meminfo', cgroup_root='/sys/fs/cgroup'):
    """(used, total) bytes of memory, as far as a container's limit allows."""
    info = _meminfo(path)
    total, free = info.get('MemTotal'), info.get('MemAvailable')
    used = total - free if total is not None and free is not None and free <= total else None
    capped, limit = _cgroup_memory_bounds(cgroup_root)
    if limit and (total is None or limit < total):
        total = limit
        used = min(used, limit) if capped is None and used is not None else capped
    return used, total


def root_disk_usage():
    try:
        disk = shutil.disk_usage('/')
    except OSError:
        return None, None
    return disk.used, disk.total


def discover_hardware():
    out = {'vcpu': os.cpu_count(), 'arch': platform.machine()[:32]}
    if sys.platform != 'linux':
        return out
    out['vcpu'] = min(filter(None, (out['vcpu'], _cgroup_vcpu_limit())), default=None)
    model = re.search(r'^(?:model name|hardware|cpu model)[ \t]*:[ \t]*(\S.*)', _read('/proc/cpuinfo'), re.M | re.I)
    if model:
        out['cpu_model'] = ' '.join(model[1].split())[:150]
    sizes = {'memory_bytes': memory_usage()[1], 'root_disk_bytes': root_disk_usage()[1]}
    return out | {key: size for key, size in sizes.items() if size}


HARDWARE = discover_hardware()
OS_LABEL = detect_os_label()
_LOW_MEM_HOST = 0 < HARDWARE.get('memory_bytes', 0) < 384 * 1024 * 1024
_TINY_MEM_HOST = 0 < HARDWARE.get('memory_bytes', 0) <= 200 * 1024 * 1024
_LOW_MEM_HEAVY_LOCK = threading.Lock()


@contextlib.contextmanager
def _heavy():
    """Decorates the heavy checks: a host with little memory runs them one after another."""
    if not _LOW_MEM_HOST:
        yield
        return
    with _LOW_MEM_HEAVY_LOCK:
        try:
            yield
        finally:
            gc.collect()


def _linux_cap_bit(field_prefix, bit=13, status_path='/proc/self/status'):
    """Read a Linux capability bit (default bit 13 = CAP_NET_RAW) from /proc/self/status."""
    if sys.platform != 'linux':
        return False
    try:
        for line in Path(status_path).read_text(encoding='ascii', errors='ignore').splitlines():
            if line.startswith(field_prefix):
                return bool(int(line.split()[1], 16) & (1 << bit))
    except (OSError, ValueError, IndexError):
        return os.geteuid() == 0
    return os.geteuid() == 0


def _has_cap_net_raw(status_path='/proc/self/status'):
    """True when this process holds effective CAP_NET_RAW (needed by unprivileged nexttrace)."""
    return _linux_cap_bit('CapEff:', 13, status_path)


def _cap_net_raw_bounded(status_path='/proc/self/status'):
    """True when CAP_NET_RAW is permitted in the container's capability bounding set (needed by mtr)."""
    return _linux_cap_bit('CapBnd:', 13, status_path)


def cpu_times(path='/proc/stat'):
    """The kernel's tick counters: user, nice, system, idle, iowait, irq, softirq, steal."""
    row = _read(path, 1024).split('\n', 1)[0].split()
    # The guest columns after these are already included in user and nice.
    return tuple(map(int, row[1:9])) if len(row) >= 9 and row[0] == 'cpu' else None


def cpu_breakdown(before, after):
    """(busy, waiting for the disk, stolen by the host) in percent between two samples."""
    if before is None or after is None:
        return None, None, None
    elapsed = [b - a for a, b in zip(before, after)]
    ticks = sum(elapsed)
    if ticks <= 0 or min(elapsed) < 0:
        return None, None, None
    idle, iowait, steal = elapsed[3], elapsed[4], elapsed[7]
    return tuple(round(part / ticks * 100, 3) for part in (ticks - idle - iowait, iowait, steal))


def load_average_1m(path='/proc/loadavg'):
    try:
        load = float(_read(path, 64).split()[0])
    except (IndexError, ValueError):
        return None
    return round(load, 2) if 0 <= load <= 65536 else None


def net_counters(path='/proc/net/dev'):
    """{interface: (received, sent)} in bytes since boot, or None."""
    lines = _read(path).splitlines()
    if len(lines) < 2:
        return None
    result = {}
    try:
        for line in lines[2:]:
            name, _, fields = line.rpartition(':')
            values = fields.split()
            if name.strip() != 'lo':
                result[name.strip()] = (int(values[0]), int(values[8]))
    except (IndexError, ValueError):
        return None
    return result


def net_delta(before, after, elapsed):
    if before is None or after is None or elapsed <= 0 or before.keys() != after.keys():
        return None, None
    rates = []
    for i in (0, 1):
        deltas = [after[k][i] - v[i] for k, v in before.items()]
        rates.append(round(sum(deltas) / elapsed, 3) if all(v >= 0 for v in deltas) else None)
    return tuple(rates)


class HostMetrics:
    def __init__(self):
        self.cpu = self.net = None
        self.net_time = 0

    def sample(self):
        cpu, net, now = cpu_times(), net_counters(), time.monotonic()
        busy, iowait, steal = cpu_breakdown(self.cpu, cpu)
        rx, tx = net_delta(self.net, net, now - self.net_time)
        self.cpu, self.net, self.net_time = cpu, net, now
        used_mem, total_mem = memory_usage()
        used_disk, total_disk = root_disk_usage()
        return {
            'cpu_percent': busy,
            'cpu_iowait_percent': iowait,
            'cpu_steal_percent': steal,
            'load_1': load_average_1m(),
            'memory_used_bytes': used_mem,
            'memory_total_bytes': total_mem,
            'root_disk_used_bytes': used_disk,
            'root_disk_total_bytes': total_disk,
            'rx_bytes_per_second': rx,
            'tx_bytes_per_second': tx,
            'rx_total_bytes': sum(v[0] for v in net.values()) if net else None,
            'tx_total_bytes': sum(v[1] for v in net.values()) if net else None,
        }


def probe_panel(url):
    """One TCP connect per address family to the panel this agent is enrolled with."""
    panel = urllib.parse.urlsplit(url)
    port = panel.port or (443 if panel.scheme == 'https' else 80)
    ips = _resolve(panel.hostname, port, usable=bool)
    result = {}
    for family in ('ipv4', 'ipv6'):
        rtt = None
        if ips and family in ips:
            rtt = _tcp_rtt(ips[family], port, PROBE_TIMEOUT / len(ips))
        status = 'ok' if rtt is not None else 'failed' if ips is None or family in ips else 'unavailable'
        result[family] = {'status': status, 'rtt_ms': None if rtt is None else round(rtt, 3)}
    return result


def _ip(text):
    """The address written in `text`, or None."""
    try:
        return ipaddress.ip_address(str(text).strip())
    except ValueError:
        return None


# Name server answers that mean "this name has no such address", as opposed to a failed lookup.
_NO_ADDRESS = [getattr(socket, name) for name in ('EAI_NODATA', 'EAI_ADDRFAMILY') if hasattr(socket, name)]


def _resolve(host, port, families=('ipv4', 'ipv6'), usable=lambda ip: _safe_target_ip(ip)):
    """{family: first usable address} for a host name or address; None when the lookup failed."""
    if _ip(host):
        found = [str(_ip(host))]
    else:
        kinds = {('ipv4',): socket.AF_INET, ('ipv6',): socket.AF_INET6}
        try:
            records = socket.getaddrinfo(host, port, kinds.get(families, socket.AF_UNSPEC), socket.SOCK_STREAM, socket.IPPROTO_TCP)
        except (OSError, UnicodeError) as err:
            return {} if getattr(err, 'errno', None) in _NO_ADDRESS else None
        found = [record[4][0] for record in records]
    ips = {}
    for ip in filter(usable, found):
        family = 'ipv6' if ':' in ip else 'ipv4'
        if family in families:
            ips.setdefault(family, ip)
    return ips


def _tcp_rtt(ip, port, timeout):
    """Milliseconds until a TCP connection was open, or None."""
    try:
        with socket.socket(socket.AF_INET6 if ':' in ip else socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            started = time.monotonic()
            sock.connect((ip, port))
            return (time.monotonic() - started) * 1000
    except OSError:
        return None


def _safe_target_ip(ip_text, allow_loopback=False):
    try:
        ip = ipaddress.ip_address(ip_text)
    except ValueError:
        return False
    if allow_loopback and ip.is_loopback:
        return True
    return (ip.is_global and not ip.is_multicast and not ip.is_reserved
            and not ip.is_link_local and not ip.is_loopback and not ip.is_unspecified)


def _probe_tcp_target(host, port, allow_loopback=False, try_ipv6=True, probes=1):
    families = (('ipv4', socket.AF_INET), ('ipv6', socket.AF_INET6))
    lit_ip = None
    try:
        lit_ip = ipaddress.ip_address(host)
    except ValueError:
        lit_ip = None
    if lit_ip is not None:
        if lit_ip.version == 6 and not try_ipv6:
            return {
                'ipv4': {'status': 'unavailable', 'rtt_ms': None},
                'ipv6': {'status': 'unavailable', 'rtt_ms': None},
            }, {}
        query_family = socket.AF_INET6 if lit_ip.version == 6 else socket.AF_INET
    else:
        query_family = socket.AF_UNSPEC if try_ipv6 else socket.AF_INET
    try:
        records = socket.getaddrinfo(host, port, query_family, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        if exc.errno in (getattr(socket, 'EAI_NODATA', None), getattr(socket, 'EAI_ADDRFAMILY', None)) and exc.errno is not None:
            records = []
        else:
            return {
                'ipv4': {'status': 'unavailable' if (lit_ip and lit_ip.version == 6) else 'failed', 'rtt_ms': None},
                'ipv6': {'status': 'unavailable' if ((lit_ip and lit_ip.version == 4) or not try_ipv6) else 'failed', 'rtt_ms': None},
            }, {}
    except (OSError, UnicodeError):
        return {
            'ipv4': {'status': 'unavailable' if (lit_ip and lit_ip.version == 6) else 'failed', 'rtt_ms': None},
            'ipv6': {'status': 'unavailable' if ((lit_ip and lit_ip.version == 4) or not try_ipv6) else 'failed', 'rtt_ms': None},
        }, {}
    chosen = {}
    for family, kind, proto, _, addr in records:
        if family in (socket.AF_INET, socket.AF_INET6) and kind == socket.SOCK_STREAM and family not in chosen:
            if _safe_target_ip(addr[0], allow_loopback=allow_loopback):
                chosen[family] = (proto, addr)
    result = {}
    ips = {}
    for key, family in families:
        if (key == 'ipv6' and not try_ipv6) or family not in chosen:
            result[key] = {'status': 'unavailable', 'rtt_ms': None}
            continue
        proto, addr = chosen[family]
        ips[key] = addr[0]
        if probes <= 1:
            try:
                with socket.socket(family, socket.SOCK_STREAM, proto) as conn:
                    conn.settimeout(OBS_TIMEOUT)
                    t0 = time.monotonic()
                    conn.connect(addr)
                    result[key] = {'status': 'ok', 'rtt_ms': round((time.monotonic() - t0) * 1000, 3)}
            except OSError:
                result[key] = {'status': 'failed', 'rtt_ms': None}
            continue
        # Komari-style multi-probe sample: several TCP handshakes per round. A connect
        # slower than the 1 s initial SYN RTO only succeeded after a retransmission,
        # so it counts as a lost packet instead of a multi-second latency spike.
        rtts = []
        lost = 0
        for i in range(probes):
            if i:
                time.sleep(OBS_PROBE_GAP)
            try:
                with socket.socket(family, socket.SOCK_STREAM, proto) as conn:
                    conn.settimeout(OBS_PROBE_TIMEOUT)
                    t0 = time.monotonic()
                    conn.connect(addr)
                    ms = (time.monotonic() - t0) * 1000
                if ms >= OBS_RETRANSMIT_MS:
                    lost += 1
                else:
                    rtts.append(ms)
            except OSError:
                lost += 1
        if rtts:
            result[key] = {
                'status': 'ok', 'rtt_ms': round(sum(rtts) / len(rtts), 3),
                'sent': probes, 'lost': lost,
            }
        else:
            result[key] = {'status': 'failed', 'rtt_ms': None, 'sent': probes, 'lost': probes}
    return result, ips


def _infer_hop_asn(raw_asn, host_text):
    """Extract numeric ASN from mtr -z output or known CN backbone IPv4 prefixes (never reports IP)."""
    if isinstance(raw_asn, int) and 1 <= raw_asn <= 4294967294:
        return raw_asn
    if isinstance(raw_asn, str):
        s = raw_asn.strip().upper()
        if s.startswith('AS'):
            s = s[2:]
        if s.isdigit():
            val = int(s)
            if 1 <= val <= 4294967294:
                return val
    if isinstance(host_text, str) and host_text and '?' not in host_text:
        try:
            ip = ipaddress.ip_address(host_text.strip())
            if isinstance(ip, ipaddress.IPv4Address):
                for net, asn in _CN_BACKBONE_PREFIXES:
                    if ip in net:
                        return asn
        except ValueError:
            pass
    return None


_HOP_GEO_CACHE = {}
_HOP_GEO_LOCK = threading.Lock()
_HOP_GEO_TTL = 86400

_CN_PROVINCE_SUFFIXES = (
    '壮族自治区', '回族自治区', '维吾尔自治区', '自治区', '特别行政区', '省', '市',
)
_GLOBALPING_CITY_TO_PROV = {
    'beijing': '北京', 'shanghai': '上海', 'tianjin': '天津', 'chongqing': '重庆',
    'guangzhou': '广东', 'shenzhen': '广东', 'dongguan': '广东', 'foshan': '广东', 'zhuhai': '广东',
    'chengdu': '四川', 'mianyang': '四川',
    'hangzhou': '浙江', 'ningbo': '浙江', 'jiaxing': '浙江', 'wenzhou': '浙江', 'jinhua': '浙江',
    'nanjing': '江苏', 'suzhou': '江苏', 'wuxi': '江苏', 'yangzhou': '江苏', 'changzhou': '江苏', 'xuzhou': '江苏',
    'wuhan': '湖北', 'changsha': '湖南', 'fuzhou': '福建', 'xiamen': '福建', 'quanzhou': '福建',
    'nanning': '广西', 'guilin': '广西', 'zhengzhou': '河南', 'puyang': '河南', 'luoyang': '河南',
    'hefei': '安徽', 'wuhu': '安徽', 'jinan': '山东', 'qingdao': '山东', 'yantai': '山东',
    'nanchang': '江西', 'kunming': '云南', 'guiyang': '贵州', "xi'an": '陕西', 'xian': '陕西',
    'shijiazhuang': '河北', 'taiyuan': '山西', 'shenyang': '辽宁', 'dalian': '辽宁',
    'changchun': '吉林', 'harbin': '黑龙江', 'hohhot': '内蒙古', 'lanzhou': '甘肃',
    'haikou': '海南', 'sanya': '海南', 'yinchuan': '宁夏', 'xining': '青海', 'urumqi': '新疆', 'lhasa': '西藏',
}
_GLOBALPING_CARRIER_ASNS = {
    '电信': {4134, 4809, 23764, 4811, 4812, 4813, 4816, 23650, 23724},
    '联通': {4837, 9929, 10099, 4808, 9800, 17621, 17622, 17623, 17816},
    '移动': {9808, 58453, 58807, 24400, 24445, 56040, 56041, 56042, 56044, 56046, 56047, 56048},
}


def _short_cn_name(text):
    s = (text or '').strip()
    for suf in _CN_PROVINCE_SUFFIXES:
        if s.endswith(suf) and len(s) > len(suf):
            return s[:-len(suf)]
    return s


def _format_hop_geo_entry(rec):
    cc = _clean_geo_text(rec.get('countryCode'), 2).upper()
    if len(cc) != 2 or not cc.isalpha():
        cc = ''
    reg = _clean_geo_text(rec.get('regionName'), 40)
    city = _clean_geo_text(rec.get('city'), 40)
    country = _clean_geo_text(rec.get('country'), 40)
    loc = ''
    if cc == 'CN':
        r_short = _short_cn_name(reg)
        c_short = _short_cn_name(city)
        if r_short in ('北京', '上海', '天津', '重庆'):
            loc = r_short
        elif r_short and c_short and c_short != r_short and not c_short.endswith('区'):
            loc = f'{r_short} {c_short}'
        else:
            loc = r_short or c_short or '中国'
    elif cc in ('HK', 'MO', 'TW', 'SG'):
        loc = {'HK': '香港', 'MO': '澳门', 'TW': '台湾', 'SG': '新加坡'}.get(cc, city or country)
    else:
        if city and country and city != country:
            loc = f'{country} {city}'
        else:
            loc = city or reg or country

    org = _clean_geo_text(rec.get('org') or rec.get('isp') or rec.get('asname') or '', 80)
    asn = None
    as_raw = rec.get('as')
    if isinstance(as_raw, str) and as_raw.strip():
        parts = as_raw.strip().split(None, 1)
        asn = _infer_hop_asn(parts[0], '')
        if not org and len(parts) > 1:
            org = _clean_geo_text(parts[1], 80)
    return {'country_code': cc, 'location': loc[:80], 'org': org[:80], 'asn': asn}


def _lookup_router_ips_geo(ip_list):
    """Batch resolve public backbone router IPs to redacted country_code/location/org (cached 24h)."""
    now = time.monotonic()
    out = {}
    missing = []
    with _HOP_GEO_LOCK:
        for ip_s in ip_list:
            cached = _HOP_GEO_CACHE.get(ip_s)
            if cached and cached[0] > now:
                out[ip_s] = cached[1]
            else:
                missing.append(ip_s)
    if not missing:
        return out
    fields = 'status,query,country,countryCode,regionName,city,isp,org,as,asname'
    for offset in range(0, len(missing), 95):
        chunk = missing[offset:offset + 95]
        body = [{'query': ip_s, 'lang': 'zh-CN', 'fields': fields} for ip_s in chunk]
        try:
            req = urllib.request.Request(
                'http://ip-api.com/batch',
                data=json.dumps(body).encode('utf-8'),
                headers={'Content-Type': 'application/json', 'User-Agent': f'hop-agent/{VERSION}'},
                method='POST',
            )
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                rows = json.loads(resp.read(262_144).decode('utf-8', errors='replace'))
        except (OSError, ValueError, urllib.error.URLError):
            continue
        if not isinstance(rows, list):
            continue
        exp = time.monotonic() + _HOP_GEO_TTL
        with _HOP_GEO_LOCK:
            if len(_HOP_GEO_CACHE) > 4096:
                _HOP_GEO_CACHE.clear()
            for r in rows:
                if not isinstance(r, dict) or r.get('status') != 'success':
                    continue
                q = str(r.get('query') or '').strip()
                if not q:
                    continue
                entry = _format_hop_geo_entry(r)
                _HOP_GEO_CACHE[q] = (exp, entry)
                out[q] = entry
        if offset + 95 < len(missing):
            time.sleep(0.35)
    return out


def _self_networks(*ips):
    """Return /24 (IPv4) or /48 (IPv6) networks around this machine's own public addresses."""
    nets = []
    for raw in ips:
        if not raw:
            continue
        try:
            addr = ipaddress.ip_address(str(raw).strip())
        except ValueError:
            continue
        plen = 24 if addr.version == 4 else 48
        nets.append(ipaddress.ip_network(f'{addr}/{plen}', strict=False))
    return nets


def _hop_ip_publishable(ip_s, self_nets):
    """True when a router hop IP is a global address outside this machine's own prefix."""
    try:
        addr = ipaddress.ip_address(str(ip_s).strip())
    except ValueError:
        return False
    if not addr.is_global:
        return False
    for net in self_nets or ():
        if addr.version == net.version and addr in net:
            return False
    return True


def _enrich_and_strip_hops(hops, *, allow_geo=True, self_ip='', self_geo=None, self_nets=None):
    """Attach geo/org to public router hops; keep publishable router IPs, mask the machine's own prefix."""
    if not hops:
        return []
    pub_ips = []
    if allow_geo:
        seen = set()
        for h in hops:
            ip_s = h.get('_ip')
            if not ip_s or ip_s in seen or (self_ip and ip_s == self_ip):
                continue
            if _safe_target_ip(ip_s, allow_loopback=False):
                seen.add(ip_s)
                pub_ips.append(ip_s)
    geo_map = _lookup_router_ips_geo(pub_ips) if pub_ips else {}
    nets = list(self_nets or []) + _self_networks(self_ip)
    cleaned = []
    for h in hops:
        ip_s = h.pop('_ip', None)
        if ip_s and _hop_ip_publishable(ip_s, nets) and ip_s != self_ip:
            h['ip'] = str(ipaddress.ip_address(ip_s.strip()))
        else:
            h.pop('hostname', None)
        if self_ip and ip_s == self_ip and isinstance(self_geo, dict):
            if self_geo.get('country_code'):
                h['country_code'] = self_geo['country_code']
            if self_geo.get('city') or self_geo.get('region'):
                h['location'] = self_geo.get('city') or self_geo.get('region')
        elif ip_s and ip_s in geo_map:
            info = geo_map[ip_s]
            if info.get('country_code') and not h.get('country_code'):
                h['country_code'] = info['country_code']
            if info.get('location') and not h.get('location'):
                h['location'] = info['location']
            if info.get('org') and not h.get('org'):
                h['org'] = info['org']
            if info.get('asn') and not h.get('asn'):
                h['asn'] = info['asn']
        cleaned.append(h)
    return cleaned


def _run_mtr_trace(ip_str, port, family, protocol='tcp'):
    mtr = shutil.which('mtr')
    if not mtr or sys.platform != 'linux' or not _cap_net_raw_bounded():
        return None
    flag = '-6' if family == 'ipv6' else '-4'
    # Avoid `-z` (mtr's synchronous Team Cymru DNS ASN lookup often stalls >30s
    # on unresponsive backbone hops); hop ASNs and locations are resolved in batch
    # via `_infer_hop_asn` + `_enrich_and_strip_hops` right after tracing.
    base_fast = [mtr, '-j', '-n', '-c', '2', '-i', '0.5', '-m', '20']
    base_compat = [mtr, '-j', '-n', '-c', '2', '-m', '20']
    tail = (['-T', '-P', str(port), '-Z', '2'] if protocol == 'tcp' else []) + [flag, ip_str]
    for base in (base_fast, base_compat):
        cmd = base + tail
        try:
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=25, check=False)
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0 or not proc.stdout:
            continue
        try:
            data = json.loads(proc.stdout.decode('utf-8', errors='replace'))
        except ValueError:
            continue
        hubs = (data.get('report') or {}).get('hubs') or []
        hops = []
        for idx, h in enumerate(hubs[:64], 1):
            if not isinstance(h, dict):
                continue
            host_txt = str(h.get('host') or '').strip()
            asn = _infer_hop_asn(h.get('ASN') or h.get('asn'), host_txt)
            hop_rec = {
                'hop': int(h.get('count', idx)),
                'loss_pct': float(h['Loss%']) if isinstance(h.get('Loss%'), (int, float)) else None,
                'last_ms': float(h['Last']) if isinstance(h.get('Last'), (int, float)) else None,
                'avg_ms': float(h['Avg']) if isinstance(h.get('Avg'), (int, float)) else None,
                'best_ms': float(h['Best']) if isinstance(h.get('Best'), (int, float)) else None,
                'wrst_ms': float(h['Wrst']) if isinstance(h.get('Wrst'), (int, float)) else None,
            }
            if asn is not None:
                hop_rec['asn'] = asn
            if host_txt and '?' not in host_txt:
                hop_rec['_ip'] = host_txt
            hops.append(hop_rec)
        if hops:
            return hops
    return None


NEXTTRACE_VERSION = '1.7.6'
_NEXTTRACE_SHA256 = {
    'amd64': '9f219ba91318a3e1534bd28c661ef8019da42825ed48257035c508962d007271',
    'arm64': 'aeab456e2f8aebd62cd1dd2d6458d2ec57b38f5d707e196bab41f999ff898810',
}
_NEXTTRACE_STATE = {'path': None, 'failed_at': float('-inf')}
_NEXTTRACE_LOCK = threading.Lock()
_NT_COUNTRY_CODES = {
    '中国': 'CN', '香港': 'HK', '中国香港': 'HK', '澳门': 'MO', '中国澳门': 'MO', '台湾': 'TW', '中国台湾': 'TW',
    '美国': 'US', '日本': 'JP', '韩国': 'KR', '新加坡': 'SG', '德国': 'DE', '英国': 'GB', '法国': 'FR',
    '荷兰': 'NL', '加拿大': 'CA', '澳大利亚': 'AU', '俄罗斯': 'RU', '马来西亚': 'MY', '泰国': 'TH',
    '越南': 'VN', '印度': 'IN', '印度尼西亚': 'ID', '菲律宾': 'PH', '瑞士': 'CH', '瑞典': 'SE',
    '意大利': 'IT', '西班牙': 'ES', '波兰': 'PL', '奥地利': 'AT', '爱尔兰': 'IE', '比利时': 'BE',
    '芬兰': 'FI', '挪威': 'NO', '丹麦': 'DK', '土耳其': 'TR', '阿联酋': 'AE', '巴西': 'BR', '卢森堡': 'LU',
}


def _nexttrace_arch():
    mach = platform.machine().lower()
    if mach in ('x86_64', 'amd64'):
        return 'amd64'
    if mach in ('aarch64', 'arm64'):
        return 'arm64'
    return ''


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _ensure_nexttrace():
    """Download (once, SHA256-pinned) the NextTrace tiny build used for detailed hop geo/ECMP traces."""
    if sys.platform != 'linux' or _TINY_MEM_HOST or not _has_cap_net_raw():
        return None
    arch = _nexttrace_arch()
    want = _NEXTTRACE_SHA256.get(arch)
    if not want:
        return None
    with _NEXTTRACE_LOCK:
        cached = _NEXTTRACE_STATE['path']
        if cached and os.path.isfile(cached):
            return cached
        # Installed by install-agent.sh / update-agent.sh (root, outside the service sandbox).
        here = os.path.dirname(os.path.abspath(__file__))
        for pre in (os.path.join(here, f'nexttrace-{NEXTTRACE_VERSION}'), f'/opt/hop-agent/nexttrace-{NEXTTRACE_VERSION}'):
            if os.path.isfile(pre) and os.access(pre, os.X_OK):
                try:
                    if _sha256_file(pre) == want:
                        _NEXTTRACE_STATE['path'] = pre
                        return pre
                except OSError:
                    pass
        if time.monotonic() - _NEXTTRACE_STATE['failed_at'] < 6 * 3600:
            return None
        base = None
        for cand in ('/var/lib/hop-agent', here):
            if os.path.isdir(cand) and os.access(cand, os.W_OK):
                base = cand
                break
        if base is None:
            _NEXTTRACE_STATE['failed_at'] = time.monotonic()
            return None
        target = os.path.join(base, f'nexttrace-{NEXTTRACE_VERSION}')
        tmp = target + '.part'
        try:
            if os.path.isfile(target) and _sha256_file(target) == want:
                _NEXTTRACE_STATE['path'] = target
                return target
            url = (f'https://github.com/nxtrace/NTrace-core/releases/download/v{NEXTTRACE_VERSION}/'
                   f'nexttrace-tiny_linux_{arch}')
            req = urllib.request.Request(url, headers={'User-Agent': f'hop-agent/{VERSION}'})
            digest = hashlib.sha256()
            total = 0
            with urllib.request.urlopen(req, timeout=60, context=ssl.create_default_context()) as resp:
                with open(tmp, 'wb') as fh:
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > 64 * 1024 * 1024:
                            raise ValueError('nexttrace size limit exceeded')
                        digest.update(chunk)
                        fh.write(chunk)
                    fh.flush()
                    os.fsync(fh.fileno())
            if digest.hexdigest() != want:
                raise ValueError('nexttrace checksum mismatch')
            os.chmod(tmp, 0o755)
            os.replace(tmp, target)
            _NEXTTRACE_STATE['path'] = target
            return target
        except (OSError, ValueError, urllib.error.URLError):
            try:
                if os.path.lexists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass
            _NEXTTRACE_STATE['failed_at'] = time.monotonic()
            return None


def _parse_nexttrace_output(text):
    """Merge every NextTrace JSON document by TTL into hop rows (ECMP routers kept as extra rows)."""
    runs = []
    dec = json.JSONDecoder()
    idx = 0
    while True:
        start = text.find('{', idx)
        if start < 0:
            break
        try:
            doc, end = dec.raw_decode(text, start)
        except ValueError:
            idx = start + 1
            continue
        idx = end
        if isinstance(doc, dict) and isinstance(doc.get('Hops'), list):
            runs.append(doc['Hops'])
    if not runs:
        return None
    depth = max(len(r) for r in runs)
    rows = []
    answered = False
    for ttl in range(1, min(depth, 64) + 1):
        seen = {}
        order = []
        total = 0
        got = 0
        for r in runs:
            if ttl > len(r) or not isinstance(r[ttl - 1], list):
                continue
            for p in r[ttl - 1]:
                if not isinstance(p, dict):
                    continue
                total += 1
                addr = p.get('Address') if isinstance(p.get('Address'), dict) else None
                ip_s = str((addr or {}).get('IP') or '').strip()
                if not ip_s:
                    continue
                got += 1
                ent = seen.get(ip_s)
                if ent is None:
                    ent = {'_ip': ip_s, 'rtts': []}
                    seen[ip_s] = ent
                    order.append(ip_s)
                host = str(p.get('Hostname') or '').strip()
                if host and host != ip_s and 'hostname' not in ent:
                    ent['hostname'] = host[:120]
                rtt = p.get('RTT')
                if isinstance(rtt, (int, float)) and rtt > 0:
                    ent['rtts'].append(round(rtt / 1_000_000.0, 2))
                geo = p.get('Geo') if isinstance(p.get('Geo'), dict) else None
                if geo:
                    asn = _infer_hop_asn(str(geo.get('asnumber') or ''), ip_s)
                    if asn and 'asn' not in ent:
                        ent['asn'] = asn
                    country = str(geo.get('country') or '').strip()
                    parts = []
                    for v in (country, geo.get('prov'), geo.get('city')):
                        v = str(v or '').strip()
                        if v and v not in parts:
                            parts.append(v)
                    if parts and 'location' not in ent:
                        ent['location'] = ' '.join(parts)[:80]
                    cc = _NT_COUNTRY_CODES.get(country)
                    if cc and 'country_code' not in ent:
                        ent['country_code'] = cc
                    owner = ' '.join(str(geo.get('owner') or '').split())
                    isp = str(geo.get('isp') or '').strip()
                    if (owner or isp) and 'org' not in ent:
                        ent['org'] = (owner or isp)[:100]
                    if isp and 'isp' not in ent:
                        ent['isp'] = isp[:60]
                    whois = str(geo.get('whois') or '').strip()
                    if whois and 'whois' not in ent:
                        ent['whois'] = whois[:40]
        loss = round((total - got) / total * 100.0, 1) if total else 100.0
        if not order:
            rows.append({'hop': ttl, 'loss_pct': 100.0})
            continue
        answered = True
        for ip_s in order:
            ent = seen[ip_s]
            rtts = ent.pop('rtts')
            if ent.get('asn') is None:
                fallback = _infer_hop_asn(None, ip_s)
                if fallback:
                    ent['asn'] = fallback
                else:
                    ent.pop('asn', None)
            rec = {'hop': ttl, 'loss_pct': loss, **ent}
            if rtts:
                rec['last_ms'] = rtts[-1]
                rec['avg_ms'] = round(sum(rtts) / len(rtts), 2)
                rec['best_ms'] = min(rtts)
                rec['wrst_ms'] = max(rtts)
            rows.append(rec)
    if not answered:
        return None
    while rows and '_ip' not in rows[-1]:
        rows.pop()
    return rows[:160] or None


def _run_nexttrace(bin_path, ip_str, port, protocol='tcp', with_geo=False):
    """Run one pinned NextTrace pass (3 probes/TTL) and return merged hop rows."""
    cmd = [bin_path]
    if protocol == 'tcp':
        cmd += ['-T', '-p', str(port)]
    cmd += ['-q', '3', '-m', '30', '-M', '-j']
    if not with_geo:
        cmd += ['-n', '-d', 'disable-geoip']
    cmd += ['--traceroute', ip_str]
    env = {k: v for k, v in os.environ.items() if k != 'NEXTTRACE_DATAPROVIDER'}
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=75, check=False, env=env)
    except (OSError, subprocess.SubprocessError):
        return None
    if not proc.stdout:
        return None
    return _parse_nexttrace_output(proc.stdout.decode('utf-8', errors='replace'))


def _merge_hop_geo(dst_hops, src_hops):
    """Copy geo/owner details learnt in one pass onto the same router IPs of another pass."""
    info = {}
    for h in src_hops or ():
        ip_s = h.get('_ip')
        if ip_s:
            info.setdefault(ip_s, h)
    for h in dst_hops or ():
        ref = info.get(h.get('_ip'))
        if not ref:
            continue
        for k in ('asn', 'location', 'country_code', 'org', 'isp', 'whois', 'hostname'):
            if ref.get(k) and not h.get(k):
                h[k] = ref[k]


def _get_public_ipv4(timeout=5.0):
    ctx = ssl.create_default_context()
    for src in ('https://api4.ipify.org', 'https://ipv4.icanhazip.com'):
        try:
            req = urllib.request.Request(src, headers={'User-Agent': f'hop-agent/{VERSION}'})
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                ip_s = resp.read(128).decode('ascii', errors='ignore').strip()
            if _safe_target_ip(ip_s, allow_loopback=False) and ':' not in ip_s:
                return ip_s
        except (OSError, ValueError, urllib.error.URLError):
            continue
    return ''


def _extract_cn_probes_stream(resp, max_bytes=16_777_216):
    """Stream-filter a top-level JSON array response and parse only CN probe objects (<200 KB RAM)."""
    probes = []
    buf = bytearray()
    total = 0
    in_str = False
    esc = False
    depth = 0
    obj_start = -1
    while total < max_bytes:
        chunk = resp.read(min(32768, max_bytes - total))
        if not chunk:
            break
        total += len(chunk)
        scan_from = len(buf)
        buf.extend(chunk)
        i = scan_from
        n = len(buf)
        consumed = 0
        while i < n:
            b = buf[i]
            if in_str:
                if esc:
                    esc = False
                elif b == 0x5C:  # '\\'
                    esc = True
                elif b == 0x22:  # '"'
                    in_str = False
            else:
                if b == 0x22:  # '"'
                    in_str = True
                elif b == 0x7B:  # '{'
                    if depth == 0:
                        obj_start = i
                    depth += 1
                elif b == 0x7D and depth > 0:  # '}'
                    depth -= 1
                    if depth == 0 and obj_start >= 0:
                        raw_obj = bytes(buf[obj_start:i + 1])
                        obj_start = -1
                        consumed = i + 1
                        if b'"CN"' in raw_obj:
                            try:
                                doc = json.loads(raw_obj.decode('utf-8', errors='replace'))
                                if isinstance(doc, dict):
                                    probes.append(doc)
                            except ValueError:
                                pass
            i += 1
        if depth == 0:
            buf.clear()
        elif consumed > 0 and obj_start >= consumed:
            del buf[:consumed]
            obj_start -= consumed
        elif len(buf) > 524_288:
            # Guard against malformed unbounded single object
            return probes
    return probes


def _trace_outbound(send, targets, own_geo):
    traces = _collect_globalping_outbound(targets, self_geo=own_geo)
    for offset in range(0, len(traces), 32):
        send('/api/agent/observations', {'latencies': [], 'traces': traces[offset:offset + 32]})


def _collect_globalping_outbound(clean_targets, self_geo=None):
    """Run free public Globalping MTR from China 3-carrier probes to this VPS (masks own prefix)."""
    my_ip = _get_public_ipv4()
    if not my_ip:
        return []
    cn_map = {}
    for t in clean_targets:
        if t.get('category') == 'cn' and t.get('region') and t.get('carrier'):
            cn_map[(t['region'], t['carrier'])] = t['id']
    if not cn_map:
        return []
    ctx = ssl.create_default_context()
    try:
        req = urllib.request.Request('https://api.globalping.io/v1/probes', headers={'User-Agent': f'hop-agent/{VERSION}'})
        with urllib.request.urlopen(req, timeout=12.0, context=ctx) as resp:
            probes = _extract_cn_probes_stream(resp, max_bytes=16_777_216)
    except (OSError, ValueError, urllib.error.URLError):
        return []
    if not probes:
        return []

    # Match available China 3-carrier probes to (province, carrier) target IDs
    chosen = {}
    for p in probes:
        loc = p.get('location') if isinstance(p, dict) else None
        if not isinstance(loc, dict) or loc.get('country') != 'CN':
            continue
        asn = loc.get('asn')
        city = str(loc.get('city') or '').strip()
        prov = _GLOBALPING_CITY_TO_PROV.get(city.lower())
        if not prov:
            continue
        carrier = ''
        for c_name, asn_set in _GLOBALPING_CARRIER_ASNS.items():
            if asn in asn_set:
                carrier = c_name
                break
        if not carrier or (prov, carrier) not in cn_map:
            continue
        key = (prov, carrier)
        if key not in chosen:
            chosen[key] = {'target_id': cn_map[key], 'city': city, 'asn': asn, 'prov': prov, 'carrier': carrier}
    if not chosen:
        return []

    # Order deterministically across selected targets, up to 18 probes total (3 batches of 6)
    ordered = sorted(chosen.values(), key=lambda x: (x['target_id'], x['prov'], x['carrier']))[:18]

    raw_traces = []
    for proto_name, m_opts in (
        ('tcp', {'protocol': 'TCP', 'port': 443, 'packets': 3}),
        ('icmp', {'protocol': 'ICMP', 'packets': 3}),
    ):
        for offset in range(0, len(ordered), 6):
            batch = ordered[offset:offset + 6]
            payload = {
                'type': 'mtr',
                'target': my_ip,
                'inProgressUpdates': False,
                'locations': [{'country': 'CN', 'city': b['city'], 'asn': b['asn'], 'limit': 1} for b in batch],
                'measurementOptions': m_opts,
            }
            try:
                req = urllib.request.Request(
                    'https://api.globalping.io/v1/measurements',
                    data=json.dumps(payload).encode('utf-8'),
                    headers={'Content-Type': 'application/json', 'User-Agent': f'hop-agent/{VERSION}'},
                    method='POST',
                )
                with urllib.request.urlopen(req, timeout=12.0, context=ctx) as resp:
                    created = json.loads(resp.read(65536).decode('utf-8', errors='replace'))
            except (OSError, ValueError, urllib.error.URLError):
                continue
            mid = created.get('id') if isinstance(created, dict) else None
            if not mid:
                continue
            result_doc = None
            for _ in range(12):
                time.sleep(2.0)
                try:
                    greq = urllib.request.Request(
                        f'https://api.globalping.io/v1/measurements/{urllib.parse.quote(str(mid))}',
                        headers={'User-Agent': f'hop-agent/{VERSION}'},
                    )
                    with urllib.request.urlopen(greq, timeout=10.0, context=ctx) as resp:
                        doc = json.loads(resp.read(524_288).decode('utf-8', errors='replace'))
                    if isinstance(doc, dict) and doc.get('status') != 'in-progress':
                        result_doc = doc
                        break
                except (OSError, ValueError, urllib.error.URLError):
                    break
            if not result_doc:
                continue
            for item in result_doc.get('results') or []:
                pr = item.get('probe') or {}
                res = item.get('result') or {}
                if res.get('status') != 'finished':
                    continue
                p_city = str(pr.get('city') or '').strip().lower()
                p_asn = pr.get('asn')
                p_prov = _GLOBALPING_CITY_TO_PROV.get(p_city)
                p_car = ''
                for c_name, asn_set in _GLOBALPING_CARRIER_ASNS.items():
                    if p_asn in asn_set:
                        p_car = c_name
                        break
                tid = cn_map.get((p_prov, p_car)) if p_prov and p_car else None
                if not tid:
                    continue
                raw_hops = res.get('hops') or []
                hops = []
                for idx, h in enumerate(raw_hops[:64], 1):
                    if not isinstance(h, dict):
                        continue
                    st = h.get('stats') or {}
                    ip_s = str(h.get('resolvedAddress') or '').strip()
                    asns = h.get('asn')
                    first_asn = asns[0] if isinstance(asns, list) and asns else None
                    asn_val = _infer_hop_asn(first_asn, ip_s)
                    timings = h.get('timings') or []
                    last_rtt = None
                    if isinstance(timings, list) and timings:
                        t_last = timings[-1].get('rtt') if isinstance(timings[-1], dict) else None
                        if isinstance(t_last, (int, float)):
                            last_rtt = round(float(t_last), 3)
                    hop_rec = {
                        'hop': idx,
                        'loss_pct': float(st['loss']) if isinstance(st.get('loss'), (int, float)) else None,
                        'last_ms': last_rtt if last_rtt is not None else (float(st['avg']) if isinstance(st.get('avg'), (int, float)) else None),
                        'avg_ms': float(st['avg']) if isinstance(st.get('avg'), (int, float)) else None,
                        'best_ms': float(st['min']) if isinstance(st.get('min'), (int, float)) else None,
                        'wrst_ms': float(st['max']) if isinstance(st.get('max'), (int, float)) else None,
                    }
                    if asn_val is not None:
                        hop_rec['asn'] = asn_val
                    if ip_s and '?' not in ip_s:
                        hop_rec['_ip'] = ip_s
                    hops.append(hop_rec)
                if hops:
                    raw_traces.append((tid, proto_name, hops))

    # Batch enrich all outbound hops and strip every IP (including self_ip)
    all_hops = [h for _, _, hs in raw_traces for h in hs]
    if all_hops:
        _enrich_and_strip_hops(all_hops, allow_geo=True, self_ip=my_ip, self_geo=self_geo, self_nets=_self_networks(my_ip))
    now_ep = int(time.time())
    return [
        {
            'target_id': tid,
            'direction': 'outbound',
            'protocol': proto_name,
            'family': 'ipv4',
            'measured_at': now_ep,
            'hops': hops,
        }
        for tid, proto_name, hops in raw_traces
    ]


def _speed_md5(text):
    return hashlib.md5(text.encode('utf-8')).hexdigest()


def _speed_enqueue_token(imei, ts, bandwidth):
    h1 = _speed_md5(f'model=Android&imei={imei}')
    h2 = _speed_md5(f'stime={ts}&band={bandwidth}&rand={_SPEED_SALT}')
    return _speed_md5(h1 + h2)


def _format_host_port(host, port):
    if ':' in host and not host.startswith('['):
        return f'[{host}]:{port}'
    return f'{host}:{port}'


def _read_linux_tcp_info(sock):
    """Read kernel TCP RTT (ms) and cumulative retransmitted packets via TCP_INFO."""
    if sys.platform != 'linux':
        return None, None
    try:
        buf = sock.getsockopt(socket.IPPROTO_TCP, _TCP_INFO_OPT, 256)
    except OSError:
        return None, None
    rtt_ms = None
    retrans_pkt = None
    if len(buf) >= 72:
        rtt_us = struct.unpack_from('I', buf, 68)[0]
        if 0 < rtt_us < 60_000_000:
            rtt_ms = round(rtt_us / 1000.0, 2)
    if len(buf) >= 104:
        retrans_pkt = int(struct.unpack_from('I', buf, 100)[0])
    return rtt_ms, retrans_pkt


def _speed_http_get(url_str, timeout=8.0):
    ctx = ssl.create_default_context()
    req = urllib.request.Request(url_str, headers={'User-Agent': _SPEED_UA_DALVIK})
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return resp.read(262_144).decode('utf-8', errors='replace')


_SPEED_CTRL_COOLDOWN_UNTIL = 0.0
_SPEED_NODE_CACHE: dict[str, list[tuple[str, int]]] = {}


def _speed_match_candidates(region, city, carrier, family='ipv4', fallback_endpoints=None, max_candidates=3):
    """Discover up to max_candidates reachable CAICT carrier speedtest endpoints with TCP handshake RTT."""
    global _SPEED_CTRL_COOLDOWN_UNTIL
    cache_key = f'{region}:{carrier}:{family}'
    ipv6_flag = '1' if family == 'ipv6' else '0'
    qs = urllib.parse.urlencode({
        'ip': '2001:4860:4860::8888' if family == 'ipv6' else '1.1.1.1',
        'network': '4',
        'province': region,
        'city': city,
        'wifioper': carrier,
        'mobileoperid': '',
        'ipv6': ipv6_flag,
        'model': 'Android',
        'pkg': _SPEED_PKG,
    })
    servers = []
    now_mono = time.monotonic()
    if now_mono >= _SPEED_CTRL_COOLDOWN_UNTIL:
        for base in _SPEED_CTRL_SERVERS:
            try:
                body = _speed_http_get(f'{base}/dataServer/mobilematch_many.php?{qs}', timeout=4.0)
                arr = json.loads(body)
                if isinstance(arr, list) and arr:
                    servers = arr
                    break
            except (OSError, ValueError, urllib.error.URLError):
                continue
        if not servers:
            # Circuit-break unreachable/rate-limited dispatch controllers for 5 minutes
            # so remaining targets switch directly to cached/fallback carrier endpoints.
            _SPEED_CTRL_COOLDOWN_UNTIL = time.monotonic() + 300.0

    ordered_cands: list[tuple[str, int]] = []
    seen_cands: set[tuple[str, int]] = set()

    def _add_cand(host_ip, port):
        try:
            ip_s = str(host_ip or '').strip()
            p_i = int(port or 0)
        except (TypeError, ValueError):
            return
        if not ip_s or not 1 <= p_i <= 65535:
            return
        if not _safe_target_ip(ip_s, allow_loopback=False):
            return
        pair = (ip_s, p_i)
        if pair not in seen_cands:
            seen_cands.add(pair)
            ordered_cands.append(pair)

    if servers:
        for prefer in (True, False):
            for item in servers:
                if not isinstance(item, dict):
                    continue
                hname = str(item.get('hostname') or '')
                matched = (carrier in hname) and (city in hname or region in hname or str(item.get('pname') or '') == region)
                if matched == prefer:
                    _add_cand(item.get('hostip'), item.get('port'))
        if ordered_cands:
            _SPEED_NODE_CACHE[cache_key] = ordered_cands[:4]

    for pair in _SPEED_NODE_CACHE.get(cache_key, ()):
        _add_cand(pair[0], pair[1])
    if family == 'ipv4' and isinstance(fallback_endpoints, (list, tuple)):
        for ep in fallback_endpoints:
            if isinstance(ep, (list, tuple)) and len(ep) == 2:
                _add_cand(ep[0], ep[1])

    reachable: list[tuple[str, int, float]] = []
    limit = max(1, int(max_candidates))
    for host_ip, port in ordered_cands:
        try:
            t0 = time.monotonic()
            with socket.create_connection((host_ip, port), timeout=2.5):
                hand_ms = round((time.monotonic() - t0) * 1000.0, 2)
            reachable.append((host_ip, port, hand_ms))
            if len(reachable) >= limit:
                break
        except OSError:
            continue
    return reachable


def _speed_enqueue(host_ip, port, wait_seconds=12.0):
    imei = f'86{random.randint(10**12, 10**13 - 1)}'
    bandwidth = 1000
    addr = _format_host_port(host_ip, port)
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        ts = str(int(time.time()))
        tok = _speed_enqueue_token(imei, ts, bandwidth)
        qurl = (
            f'http://{addr}/speed/dovalid?key=&flag=true&bandwidth={bandwidth}'
            f'&model=Android&imei={urllib.parse.quote(imei)}&time={ts}'
            f'&app={_SPEED_APP}&token={tok}&pkg={_SPEED_PKG}'
        )
        try:
            body = _speed_http_get(qurl, timeout=5.0).strip()
        except (OSError, urllib.error.URLError):
            time.sleep(1.0)
            continue
        if body.startswith('1') and len(body) > 2:
            return body[2:]
        if body.startswith('-1'):
            return None
        time.sleep(1.0)
    return None


def _speed_dequeue(host_ip, port, key):
    addr = _format_host_port(host_ip, port)
    try:
        req = urllib.request.Request(
            f'http://{addr}/speed/dovalid?key={urllib.parse.quote(key)}',
            data=b'',
            headers={'User-Agent': _SPEED_UA_DALVIK, 'Content-Type': 'application/x-www-form-urlencoded'},
            method='POST',
        )
        with urllib.request.urlopen(req, timeout=4.0):
            pass
    except (OSError, urllib.error.URLError):
        pass


def _speed_run_upload(host_ip, port, key, duration=10, fallback_rtt=None):
    """Single-thread upload (VPS -> CN = return path) with per-second Mbps & TCP_INFO."""
    addr = _format_host_port(host_ip, port)
    fn = time.strftime('SPEED_%Y%m%d_%H%M%S.000', time.gmtime())
    header = (
        f'POST /speed/doAnalsLoad.do HTTP/1.1\r\nConnection: close\r\nCache-Control: no-cache\r\n'
        f'Charset: UTF-8\r\nKey: {key}\r\nContent-Type: multipart/form-data;boundary={_SPEED_BOUNDARY}\r\n'
        f'User-Agent: {_SPEED_UA_UPLOAD}\r\nHost: {addr}\r\nAccept-Encoding: gzip\r\n'
        f'Content-Length: 900000000\r\n\r\n--{_SPEED_BOUNDARY}\r\n'
        f'Content-Disposition: form-data; name="upload";filename="{fn}"\r\n\r\n'
    ).encode('ascii')
    payload = os.urandom(32768)
    per_sec = []
    rtt_ms = fallback_rtt
    retrans_pkt = None
    sock = None
    try:
        sock = socket.create_connection((host_ip, port), timeout=8.0)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(3.0)
        sock.sendall(header)
        last_t = time.monotonic()
        hard_deadline = last_t + duration + 4.0
        sec_bytes = 0
        while len(per_sec) < duration and time.monotonic() < hard_deadline:
            try:
                sent = sock.send(payload)
            except OSError:
                break
            if sent <= 0:
                break
            sec_bytes += sent
            now = time.monotonic()
            if now - last_t >= 1.0:
                per_sec.append(round(sec_bytes * 8.0 / 1_000_000.0 / (now - last_t), 2))
                sec_bytes = 0
                last_t = now
        if sec_bytes > 0 and len(per_sec) < duration:
            dt = max(0.25, time.monotonic() - last_t)
            per_sec.append(round(sec_bytes * 8.0 / 1_000_000.0 / dt, 2))
        k_rtt, k_retrans = _read_linux_tcp_info(sock)
        if k_rtt is not None:
            rtt_ms = k_rtt
        retrans_pkt = k_retrans
    except OSError:
        pass
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
    if not per_sec:
        return {'status': 'failed', 'per_sec': [], 'avg_mbps': None, 'max_mbps': None, 'tcp_rtt_ms': rtt_ms, 'retrans_pkt': None}
    return {
        'status': 'ok',
        'per_sec': per_sec,
        'avg_mbps': round(sum(per_sec) / len(per_sec), 2),
        'max_mbps': round(max(per_sec), 2),
        'tcp_rtt_ms': rtt_ms,
        'retrans_pkt': retrans_pkt,
    }


def _speed_run_download(host_ip, port, key, duration=10, fallback_rtt=None):
    """Single-thread download (CN -> VPS = outbound path) with per-second Mbps & TCP_INFO."""
    addr = _format_host_port(host_ip, port)
    req_bytes = (
        f'GET /speed/File(1G).dl?r={int(time.time())}&key={key} HTTP/1.1\r\n'
        f'Accept: */*\r\nConnection: close\r\nUser-Agent: {_SPEED_UA_BROWSER}\r\nHost: {addr}\r\n\r\n'
    ).encode('ascii')
    per_sec = []
    rtt_ms = fallback_rtt
    sock = None
    try:
        sock = socket.create_connection((host_ip, port), timeout=8.0)
        sock.settimeout(3.0)
        sock.sendall(req_bytes)
        buf = b''
        body_extra = 0
        while b'\r\n\r\n' not in buf and len(buf) < 8192:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
        sep = buf.find(b'\r\n\r\n')
        if sep >= 0:
            body_extra = len(buf) - (sep + 4)
        last_t = time.monotonic()
        hard_deadline = last_t + duration + 4.0
        sec_bytes = body_extra
        while len(per_sec) < duration and time.monotonic() < hard_deadline:
            try:
                chunk = sock.recv(65536)
            except OSError:
                break
            if not chunk:
                break
            sec_bytes += len(chunk)
            now = time.monotonic()
            if now - last_t >= 1.0:
                per_sec.append(round(sec_bytes * 8.0 / 1_000_000.0 / (now - last_t), 2))
                sec_bytes = 0
                last_t = now
        if sec_bytes > 0 and len(per_sec) < duration:
            dt = max(0.25, time.monotonic() - last_t)
            per_sec.append(round(sec_bytes * 8.0 / 1_000_000.0 / dt, 2))
        k_rtt, _ = _read_linux_tcp_info(sock)
        if k_rtt is not None:
            rtt_ms = k_rtt
    except OSError:
        pass
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
    if not per_sec:
        return {'status': 'failed', 'per_sec': [], 'avg_mbps': None, 'max_mbps': None, 'tcp_rtt_ms': rtt_ms, 'retrans_pkt': None}
    return {
        'status': 'ok',
        'per_sec': per_sec,
        'avg_mbps': round(sum(per_sec) / len(per_sec), 2),
        'max_mbps': round(max(per_sec), 2),
        'tcp_rtt_ms': rtt_ms,
        'retrans_pkt': None,
    }


def _speed_measure_target(target, duration=10, family='ipv4'):
    """Measure one public CN carrier target with automatic failover across backup carrier endpoints."""
    now_ep = int(time.time())
    name = target['name']
    cands = _speed_match_candidates(
        target['region'],
        target['city'],
        target['carrier'],
        family=family,
        fallback_endpoints=target.get('endpoints'),
        max_candidates=3,
    )
    if not cands:
        return [
            {'target': name, 'direction': 'return', 'status': 'failed', 'per_sec': [], 'avg_mbps': None, 'max_mbps': None, 'tcp_rtt_ms': None, 'retrans_pkt': None, 'measured_at': now_ep},
            {'target': name, 'direction': 'outbound', 'status': 'failed', 'per_sec': [], 'avg_mbps': None, 'max_mbps': None, 'tcp_rtt_ms': None, 'retrans_pkt': None, 'measured_at': now_ep},
        ]

    best_hand_ms = None
    last_pair = None
    for idx, (host_ip, port, hand_ms) in enumerate(cands):
        best_hand_ms = hand_ms if best_hand_ms is None else min(best_hand_ms, hand_ms)
        wait_sec = 9.0 if idx + 1 < len(cands) else 12.0
        key = _speed_enqueue(host_ip, port, wait_seconds=wait_sec)
        if not key:
            continue
        try:
            ret_res = _speed_run_upload(host_ip, port, key, duration=duration, fallback_rtt=hand_ms)
            out_res = _speed_run_download(host_ip, port, key, duration=duration, fallback_rtt=hand_ms)
        finally:
            _speed_dequeue(host_ip, port, key)
        done_ep = int(time.time())
        last_pair = [
            {'target': name, 'direction': 'return', 'measured_at': done_ep, **ret_res},
            {'target': name, 'direction': 'outbound', 'measured_at': done_ep, **out_res},
        ]
        if ret_res.get('status') == 'ok' or out_res.get('status') == 'ok':
            return last_pair

    if last_pair is not None:
        return last_pair
    done_ep = int(time.time())
    return [
        {'target': name, 'direction': 'return', 'status': 'failed', 'per_sec': [], 'avg_mbps': None, 'max_mbps': None, 'tcp_rtt_ms': best_hand_ms, 'retrans_pkt': None, 'measured_at': done_ep},
        {'target': name, 'direction': 'outbound', 'status': 'failed', 'per_sec': [], 'avg_mbps': None, 'max_mbps': None, 'tcp_rtt_ms': best_hand_ms, 'retrans_pkt': None, 'measured_at': done_ep},
    ]


@_heavy()
def run_speedtests(send, cfg):
    """Test the chosen carriers one after another, reporting each as it is done."""
    round_at = int(time.time())
    for target in cfg['targets']:
        rows = _speed_measure_target(target, duration=cfg['duration'])
        send('/api/agent/speedtests', {'round_at': round_at, 'family': 'ipv4', 'items': rows})


_IPQ_UA = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
    'AppleWebKit/537.36 (KHTML, like Gecko) '
    'Chrome/131.0.0.0 Safari/537.36'
)
_IPQ_DNSBL_V4 = (
    'zen.spamhaus.org', 'sbl.spamhaus.org', 'xbl.spamhaus.org', 'pbl.spamhaus.org',
    'b.barracudacentral.org', 'bl.spamcop.net', 'cbl.abuseat.org', 'psbl.surriel.com',
    'dnsbl.sorbs.net', 'spam.dnsbl.sorbs.net', 'http.dnsbl.sorbs.net', 'socks.dnsbl.sorbs.net',
    'misc.dnsbl.sorbs.net', 'web.dnsbl.sorbs.net', 'dul.dnsbl.sorbs.net', 'zombie.dnsbl.sorbs.net',
    'dnsbl-1.uceprotect.net', 'dnsbl-2.uceprotect.net', 'dnsbl-3.uceprotect.net',
    'dnsbl.dronebl.org', 'rbl.efnetrbl.org', 'tor.dan.me.uk', 'torexit.dan.me.uk',
    'all.spamrats.com', 'dyna.spamrats.com', 'noptr.spamrats.com', 'spam.spamrats.com',
    'bl.mailspike.net', 'z.mailspike.net', 'rep.mailspike.net', 'bl.spamcannibal.org',
    'db.wpbl.info', 'dnsbl.justspam.org', 'bl.0spam.org', 'nbl.0spam.org',
    'rbl.0spam.org', 'bl.nordspam.com', 'ubl.unsubscore.com', 'hostkarma.junkemailfilter.com',
    'dnsrbl.org', 'ix.dnsbl.manitu.net', 'truncate.gbudb.net', 'rbl.interserver.net',
    'bl.blocklist.de', 'all.s5h.net', 'rbl.realtimeblacklist.com', 'spamrbl.imp.ch',
    'wormrbl.imp.ch', 'rbl.megarbl.net', 'dnsbl.spfbl.net', 'rbl.blockedservers.com',
    'bl.suomispam.net', 'bl.konstant.no', 'bl.fmb.la', 'bl.nosolicitado.org',
    'singular.ttk.pte.hu', 'korea.services.net', 'spam.rbl.msrbl.net', 'images.rbl.msrbl.net',
    'phishing.rbl.msrbl.net', 'virus.rbl.msrbl.net', 'web.rbl.msrbl.net', 'cbl.anti-spam.org.cn',
    'cblless.anti-spam.org.cn',
)
_IPQ_DNSBL_V6 = (
    'zen.spamhaus.org', 'b.barracudacentral.org', 'bl.mailspike.net',
    'dnsbl.dronebl.org', 'all.s5h.net', 'bl.blocklist.de',
    'bl.0spam.org', 'bl.nordspam.com', 'dnsbl.spfbl.net', 'rbl.interserver.net',
)
_IPQ_FAST_TOKEN = 'YXNkZmFzZGxmbnNkYWZoYXNkZmhrYWxm'
_IPQ_IATA_ZH = {
    'LAX': '洛杉矶', 'SJC': '圣何塞', 'SFO': '旧金山', 'SEA': '西雅图', 'DFW': '达拉斯',
    'ORD': '芝加哥', 'IAD': '华盛顿', 'JFK': '纽约', 'EWR': '纽约', 'MIA': '迈阿密',
    'ATL': '亚特兰大', 'DEN': '丹佛', 'PHX': '凤凰城', 'SLC': '盐湖城', 'BOS': '波士顿',
    'SIN': '新加坡', 'HKG': '香港', 'TPE': '台北', 'NRT': '东京', 'HND': '东京',
    'KIX': '大阪', 'ICN': '首尔', 'GMP': '首尔', 'FRA': '法兰克福', 'AMS': '阿姆斯特丹',
    'LHR': '伦敦', 'CDG': '巴黎', 'SYD': '悉尼', 'MEL': '墨尔本', 'YYZ': '多伦多',
    'YVR': '温哥华', 'BOM': '孟买', 'MAA': '钦奈', 'GRU': '圣保罗',
}
_IPQ_CLAUDE_BLOCKED_CC = {'CN', 'HK', 'MO', 'RU', 'BY', 'KP', 'IR', 'SY', 'CU'}
_IPQ_GEMINI_BLOCKED_CC = {'CN', 'HK', 'MO', 'RU', 'BY', 'KP', 'IR', 'SY', 'CU'}
_IPQ_IQIYI_MOD_MAP = {
    'us': 'US', 'tw': 'TW', 'ntw': 'TW', 'hk': 'HK', 'sg': 'SG', 'my': 'MY',
    'th': 'TH', 'vn': 'VN', 'id': 'ID', 'ph': 'PH', 'kr': 'KR', 'jp': 'JP',
    'gb': 'GB', 'au': 'AU', 'ca': 'CA', 'de': 'DE', 'fr': 'FR', 'in': 'IN',
}


def _ipq_connect_socket(host, port, af, timeout):
    """Open a TCP socket strictly restricted to the requested address family."""
    last_err = OSError('No matching address')
    for fam, socktype, proto, _, sa in socket.getaddrinfo(host, port, af, socket.SOCK_STREAM):
        sock = None
        try:
            sock = socket.socket(fam, socktype, proto)
            sock.settimeout(timeout)
            sock.connect(sa)
            return sock
        except OSError as err:
            last_err = err
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
    raise last_err


def _ipq_make_opener(af, follow_redirects=True):
    """Build a urllib opener bound to a single IP address family (IPv4 or IPv6)."""
    ctx = ssl.create_default_context()

    class _FamHTTPConn(http.client.HTTPConnection):
        def connect(self):
            self.sock = _ipq_connect_socket(self.host, self.port, af, self.timeout)

    class _FamHTTPSConn(http.client.HTTPSConnection):
        def connect(self):
            raw = _ipq_connect_socket(self.host, self.port, af, self.timeout)
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)

    class _FamHTTPHandler(urllib.request.HTTPHandler):
        def http_open(self, req):
            return self.do_open(_FamHTTPConn, req)

    class _FamHTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(_FamHTTPSConn, req, context=ctx)

    handlers = [_FamHTTPHandler(), _FamHTTPSHandler(), urllib.request.ProxyHandler({})]
    if not follow_redirects:
        handlers.append(NoRedirect())
    return urllib.request.build_opener(*handlers)


def _ipq_fetch(url, af, *, headers=None, timeout=8.0, max_bytes=360000, follow_redirects=True, data=None):
    """Execute a bounded HTTP(S) request on a single IP family."""
    if _TINY_MEM_HOST and max_bytes > 131072:
        max_bytes = 131072
    hdr = {
        'User-Agent': _IPQ_UA,
        'Accept': 'text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.9',
    }
    if headers:
        hdr.update(headers)
    req = urllib.request.Request(url, data=data, headers=hdr)
    opener = _ipq_make_opener(af, follow_redirects=follow_redirects)
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(max_bytes)
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.geturl(), raw.decode('utf-8', 'ignore')
    except urllib.error.HTTPError as err:
        try:
            body = err.read(min(max_bytes, 120000)).decode('utf-8', 'ignore')
        except Exception:
            body = ''
        hdrs = {k.lower(): v for k, v in err.headers.items()} if err.headers else {}
        return err.code, hdrs, err.geturl() or url, body
    except Exception:
        return -1, {}, url, ''


def _ipq_detect_public_ip(family):
    """Detect the node's own public unicast IPv4 or IPv6 address locally."""
    af = socket.AF_INET6 if family == 'ipv6' else socket.AF_INET
    urls = (
        ('https://api6.ipify.org', 'https://ipv6.icanhazip.com', 'https://ifconfig.co/ip')
        if family == 'ipv6'
        else ('https://api4.ipify.org', 'https://ipv4.icanhazip.com', 'https://ifconfig.co/ip')
    )
    for u in urls:
        st, _, _, body = _ipq_fetch(u, af, timeout=5.0, max_bytes=256)
        if st != 200 or not body:
            continue
        cand = body.strip().splitlines()[0].strip()
        try:
            addr = ipaddress.ip_address(cand)
        except ValueError:
            continue
        if ((family == 'ipv4' and addr.version == 4) or (family == 'ipv6' and addr.version == 6)) and addr.is_global:
            return str(addr)
    return None


def _ipq_clean_text(val, max_len=80):
    """Clean a short label and ensure no raw IP address or URL leaks."""
    if not isinstance(val, str):
        return None
    s = re.sub(r'\s+', ' ', val).strip()
    if not s or len(s) > max_len or s.lower() in ('null', 'unknown', 'n/a', 'none'):
        return None
    if re.search(r'\d{1,3}(?:\.\d{1,3}){3}', s) or ':' in s or '://' in s:
        return None
    return s


def _ipq_cc(val):
    """Normalize a 2-letter uppercase country code."""
    if isinstance(val, str):
        v = val.strip().upper()
        if re.fullmatch(r'[A-Z]{2}', v):
            return v
    return None


def _ipq_norm_type(val):
    """Normalize IP usage / company type keywords across providers."""
    if not isinstance(val, str):
        return None
    s = val.strip().lower()
    if not s or s in ('null', 'unknown', 'n/a', 'none'):
        return None
    if any(k in s for k in ('hosting', 'datacenter', 'data center', 'server', 'dch', 'cdn', 'cloud')):
        return 'Hosting'
    if any(k in s for k in ('residential', 'isp', 'fixed line', 'consumer', 'broadband')):
        return 'ISP'
    if any(k in s for k in ('mobile', 'cellular', 'wireless')):
        return 'Mobile'
    if any(k in s for k in ('business', 'commercial', 'corporate', 'enterprise', 'company', 'com')):
        return 'Business'
    if any(k in s for k in ('education', 'edu', 'university')):
        return 'Education'
    if any(k in s for k in ('government', 'gov', 'military')):
        return 'Government'
    return _ipq_clean_text(val, 32)


def _ipq_parse_scamalytics(html):
    """Extract score, risk factors, and location from Scamalytics public IP HTML."""
    out = {'score': None, 'factors': {}, 'country': None, 'city': None}
    if not html:
        return out
    m_score = re.search(r'"score"\s*:\s*"?(\d{1,3})"?', html) or re.search(r'Fraud Score:\s*(\d{1,3})', html, re.I)
    if m_score:
        val = int(m_score.group(1))
        if 0 <= val <= 100:
            out['score'] = val
    m_bl = re.search(r'"is_blacklisted_external"\s*:\s*(true|false)', html, re.I)
    if m_bl:
        out['factors']['Abuser'] = m_bl.group(1).lower() == 'true'
    row_map = (
        ('Anonymizing VPN', 'VPN'),
        ('Tor Exit Node', 'Tor'),
        ('Server', 'Server'),
        ('Public Proxy', 'Proxy'),
        ('Web Proxy', 'Proxy'),
        ('Search Engine Robot', 'Robot'),
    )
    for label_text, fkey in row_map:
        m = re.search(rf'{re.escape(label_text)}.*?<div class="risk ([^"]+)">\s*([^<]+?)\s*<', html, re.S | re.I)
        if not m:
            continue
        ans = m.group(2).strip().lower()
        if ans == 'yes':
            out['factors'][fkey] = True
        elif ans == 'no' and fkey not in out['factors']:
            out['factors'][fkey] = False
    m_cc = re.search(r'<th>Country Code</th>\s*<td>\s*([A-Z]{2})\s*</td>', html, re.I)
    if m_cc:
        out['country'] = _ipq_cc(m_cc.group(1))
    m_city = re.search(r'<th>City</th>\s*<td>\s*([^<]{1,60})\s*</td>', html, re.I)
    if m_city:
        out['city'] = _ipq_clean_text(m_city.group(1), 60)
    return out


def _ipq_collect_intel(ip_str, af, api_keys=None):
    """Query multiple free public + optional free-key intelligence databases concurrently."""
    enc_ip = urllib.parse.quote(ip_str, safe='')
    keys = api_keys if isinstance(api_keys, dict) else {}
    k_abuse = str(keys.get('abuseipdb') or '').strip()
    k_ip2loc = str(keys.get('ip2location') or '').strip()
    k_ipapi = str(keys.get('ipapi_is') or '').strip()
    results = {}

    def _q_ipinfo():
        st, _, _, body = _ipq_fetch(
            f'https://ipinfo.io/widget/demo/{enc_ip}',
            socket.AF_INET,
            headers={'Referer': 'https://ipinfo.io/', 'Origin': 'https://ipinfo.io'},
            timeout=8.0,
        )
        if st == 200 and body:
            try:
                return json.loads(body).get('data') or {}
            except ValueError:
                pass
        return {}

    def _q_scam():
        st, _, _, body = _ipq_fetch(f'https://scamalytics.com/ip/{enc_ip}', socket.AF_INET, timeout=9.0, max_bytes=220000)
        return _ipq_parse_scamalytics(body) if st == 200 else {}

    def _q_dbip():
        st, _, _, body = _ipq_fetch(f'https://api.db-ip.com/v2/free/{enc_ip}', socket.AF_INET, timeout=8.0, max_bytes=32000)
        data = {}
        if st == 200 and body:
            try:
                data = json.loads(body)
            except ValueError:
                data = {}
        return data

    def _q_ip2loc():
        q = f'https://api.ip2location.io/?ip={enc_ip}'
        if k_ip2loc:
            q += '&key=' + urllib.parse.quote(k_ip2loc, safe='')
        st, _, _, body = _ipq_fetch(q, socket.AF_INET, timeout=8.0, max_bytes=64000)
        if st == 200 and body:
            try:
                return json.loads(body)
            except ValueError:
                pass
        return {}

    def _q_abuseipdb():
        if not k_abuse:
            return {}
        url = f'https://api.abuseipdb.com/api/v2/check?ipAddress={enc_ip}&maxAgeInDays=90'
        st, _, _, body = _ipq_fetch(
            url,
            socket.AF_INET,
            headers={'Key': k_abuse, 'Accept': 'application/json'},
            timeout=8.0,
            max_bytes=32000,
        )
        if st == 200 and body:
            try:
                return json.loads(body).get('data') or {}
            except ValueError:
                pass
        return {}

    def _q_ip_api():
        url = f'http://ip-api.com/json/{enc_ip}?fields=status,countryCode,regionName,city,timezone,isp,org,as,hosting,proxy,mobile'
        st, _, _, body = _ipq_fetch(url, socket.AF_INET, timeout=8.0, max_bytes=16000)
        if st == 200 and body:
            try:
                d = json.loads(body)
                return d if d.get('status') == 'success' else {}
            except ValueError:
                pass
        return {}

    def _q_ipwhois():
        st, _, _, body = _ipq_fetch(f'https://ipwho.is/{enc_ip}', socket.AF_INET, timeout=8.0, max_bytes=32000)
        if st == 200 and body:
            try:
                d = json.loads(body)
                return d if d.get('success') else {}
            except ValueError:
                pass
        return {}

    def _q_ipapi_is():
        q = f'https://api.ipapi.is/?q={enc_ip}'
        if k_ipapi:
            q += '&key=' + urllib.parse.quote(k_ipapi, safe='')
        st, _, _, body = _ipq_fetch(q, socket.AF_INET, timeout=8.0, max_bytes=64000)
        if st == 200 and body:
            try:
                return json.loads(body)
            except ValueError:
                pass
        return {}

    def _q_proxycheck():
        st, _, _, body = _ipq_fetch(
            f'https://proxycheck.io/v2/{enc_ip}?vpn=1&asn=1&risk=1',
            socket.AF_INET,
            timeout=8.0,
            max_bytes=32000,
        )
        if st == 200 and body:
            try:
                d = json.loads(body)
                if d.get('status') == 'ok' and isinstance(d.get(ip_str), dict):
                    return d[ip_str]
            except ValueError:
                pass
        return {}

    def _q_registered_meta():
        meta = {'country': None, 'rir': None}
        st, _, _, body = _ipq_fetch(
            f'https://stat.ripe.net/data/whois/data.json?resource={enc_ip}',
            socket.AF_INET,
            timeout=9.0,
            max_bytes=524288,
        )
        if st == 200 and body:
            try:
                j = json.loads(body)
                data = j.get('data') or {}
                auths = data.get('authorities') or []
                if auths and isinstance(auths[0], str):
                    meta['rir'] = auths[0].upper()[:16]
                for bucket in (data.get('records') or [], data.get('irr_records') or []):
                    for grp in bucket:
                        for rec in grp:
                            if str(rec.get('key', '')).lower() == 'country':
                                cc = _ipq_cc(rec.get('value'))
                                if cc and cc != 'EU' and not meta['country']:
                                    meta['country'] = cc
            except ValueError:
                pass
        if not meta['country']:
            st2, _, _, body2 = _ipq_fetch(f'https://rdap.org/ip/{enc_ip}', socket.AF_INET, timeout=8.0, max_bytes=120000)
            if st2 == 200 and body2:
                try:
                    j2 = json.loads(body2)
                    cc = _ipq_cc(j2.get('country'))
                    if cc and cc != 'EU':
                        meta['country'] = cc
                    if not meta['country']:
                        for ent in j2.get('entities') or []:
                            vc = ent.get('vcardArray')
                            if isinstance(vc, list) and len(vc) >= 2 and isinstance(vc[1], list):
                                for item in vc[1]:
                                    if isinstance(item, list) and len(item) >= 4 and item[0] == 'adr':
                                        vals = item[3] if isinstance(item[3], list) else []
                                        for part in reversed(vals):
                                            c2 = _ipq_cc(part)
                                            if c2 and c2 != 'EU':
                                                meta['country'] = c2
                                                break
                except ValueError:
                    pass
        return meta

    jobs = {
        'ipinfo': _q_ipinfo,
        'scam': _q_scam,
        'dbip': _q_dbip,
        'ip2loc': _q_ip2loc,
        'abuseipdb': _q_abuseipdb,
        'ip_api': _q_ip_api,
        'ipwhois': _q_ipwhois,
        'ipapi_is': _q_ipapi_is,
        'proxycheck': _q_proxycheck,
        'reg_meta': _q_registered_meta,
    }
    ipq_workers = 2 if _TINY_MEM_HOST else (min(3, len(jobs)) if _LOW_MEM_HOST else len(jobs))
    with concurrent.futures.ThreadPoolExecutor(max_workers=ipq_workers) as ex:
        futs = {k: ex.submit(fn) for k, fn in jobs.items()}
        for k, f in futs.items():
            try:
                results[k] = f.result(timeout=12.0)
            except Exception:
                results[k] = {}
    return results


def _ipq_probe_media(af, primary_cc):
    """Probe major streaming, AI, local regional media, and platform region identifiers."""
    media = {}
    local_media = {}
    platforms = {}

    def _m_netflix():
        st1, h1, u1, _ = _ipq_fetch('https://www.netflix.com/title/81280792', af, timeout=8.0, max_bytes=32000)
        st2, h2, u2, _ = _ipq_fetch('https://www.netflix.com/title/80018499', af, timeout=8.0, max_bytes=32000)
        orig_url = h1.get('x-originating-url') or h2.get('x-originating-url') or u1 or u2 or ''
        m = re.search(r'netflix\.com/([a-z]{2})(?:-[a-z]{2})?/title/', orig_url, re.I)
        cc = _ipq_cc(m.group(1)) if m else ('US' if (st1 == 200 or st2 == 200) else None)
        if st1 == 200:
            st_lbl = 'Yes'
        elif st2 == 200:
            st_lbl = 'OriginalsOnly'
        elif st1 == -1 and st2 == -1:
            return None
        else:
            st_lbl = 'No'
        typ = ('Native' if cc and primary_cc and cc == primary_cc else ('DNS' if cc and primary_cc else None)) if st_lbl != 'No' else None
        return {'Status': st_lbl, 'Region': cc, 'Type': typ}

    def _m_tiktok():
        st, _, _, body = _ipq_fetch('https://www.tiktok.com/explore', af, timeout=8.0, max_bytes=200000)
        if st == -1:
            return None
        m = re.search(r'"region":"([A-Z]{2})"', body)
        if st == 200 and m:
            cc = _ipq_cc(m.group(1))
            typ = 'Native' if (cc and primary_cc and cc == primary_cc) else ('DNS' if cc and primary_cc else None)
            return {'Status': 'Yes', 'Region': cc, 'Type': typ}
        return {'Status': 'No', 'Region': None, 'Type': None}

    def _m_disney():
        st, _, u, body = _ipq_fetch('https://www.disneyplus.com/', af, timeout=8.0, max_bytes=120000)
        if st == -1:
            return None
        low = body.lower()
        if st in (403, 451) or 'unavailable' in u.lower() or 'not available in your region' in low:
            return {'Status': 'No', 'Region': None, 'Type': None}
        m = re.search(r'disneyplus\.com/[a-z]{2}-([a-z]{2})', u, re.I) or re.search(r'"countryCode":"([A-Z]{2})"', body)
        cc = _ipq_cc(m.group(1)) if m else primary_cc
        if st == 200 and ('disney' in low or 'bamgrid' in low):
            typ = 'Native' if (cc and primary_cc and cc == primary_cc) else None
            return {'Status': 'Yes', 'Region': cc, 'Type': typ}
        return {'Status': 'No', 'Region': None, 'Type': None}

    def _m_youtube():
        st, _, _, body = _ipq_fetch('https://www.youtube.com/premium', af, timeout=8.0, max_bytes=420000)
        if st == -1:
            return None, None
        m = (
            re.search(r'"countryCode":"([A-Z]{2})"', body)
            or re.search(r'"GL":"([A-Z]{2})"', body)
            or re.search(r'"gl":"([A-Z]{2})"', body)
        )
        cc = _ipq_cc(m.group(1)) if m else primary_cc
        low = body.lower()
        if st == 200 and 'not available in your country' not in low and 'youtube premium is not available' not in low:
            typ = 'Native' if (cc and primary_cc and cc == primary_cc) else ('DNS' if cc and primary_cc else None)
            return {'Status': 'Yes', 'Region': cc, 'Type': typ}, cc
        return {'Status': 'No', 'Region': cc, 'Type': None}, cc

    def _m_prime():
        st, _, _, body = _ipq_fetch('https://www.primevideo.com/', af, timeout=8.0, max_bytes=420000)
        if st == -1:
            return None
        m = re.search(r'"currentTerritory":"([A-Z]{2})"', body) or re.search(r'"territory":"([A-Z]{2})"', body)
        cc = _ipq_cc(m.group(1)) if m else None
        low = body.lower()
        if st == 200 and 'vpn or proxy' not in low and 'service area restriction' not in low:
            typ = 'Native' if (cc and primary_cc and cc == primary_cc) else None
            return {'Status': 'Yes', 'Region': cc or primary_cc, 'Type': typ}
        return {'Status': 'No', 'Region': cc, 'Type': None}

    def _m_reddit():
        st, _, _, body = _ipq_fetch('https://www.reddit.com/', af, timeout=8.0, max_bytes=64000)
        if st == -1:
            return None
        low = body.lower()
        if st == 200 and 'blocked by network security' not in low and 'whoa there, pardner' not in low:
            return {'Status': 'Yes', 'Region': None, 'Type': None}
        return {'Status': 'Block', 'Region': None, 'Type': None}

    def _m_chatgpt():
        st_t, _, _, trace = _ipq_fetch('https://chatgpt.com/cdn-cgi/trace', af, timeout=7.0, max_bytes=4096)
        m_loc = re.search(r'loc=([A-Z]{2})', trace)
        cc = _ipq_cc(m_loc.group(1)) if m_loc else None
        st_a, _, _, body_a = _ipq_fetch('https://api.openai.com/compliance/cookie_requirements', af, timeout=7.0, max_bytes=16000)
        if st_t == -1 and st_a == -1:
            return None
        low = body_a.lower()
        if 'unsupported_country' in low or st_a in (403, 451) or (cc in _IPQ_CLAUDE_BLOCKED_CC):
            return {'Status': 'No', 'Region': cc, 'Type': None}
        if st_a == 200 or (st_t == 200 and cc):
            typ = 'Native' if (cc and primary_cc and cc == primary_cc) else None
            return {'Status': 'Yes', 'Region': cc, 'Type': typ}
        return {'Status': 'No', 'Region': cc, 'Type': None}

    def _m_claude():
        st_t, _, _, trace = _ipq_fetch('https://claude.ai/cdn-cgi/trace', af, timeout=7.0, max_bytes=4096)
        m_loc = re.search(r'loc=([A-Z]{2})', trace)
        cc = _ipq_cc(m_loc.group(1)) if m_loc else None
        if st_t == -1:
            return None
        if cc and cc in _IPQ_CLAUDE_BLOCKED_CC:
            return {'Status': 'No', 'Region': cc, 'Type': None}
        st_l, _, u_l, body_l = _ipq_fetch('https://claude.ai/login', af, timeout=7.0, max_bytes=32000)
        if 'unavailable' in u_l.lower() or 'app unavailable' in body_l.lower() or st_l == 451:
            return {'Status': 'No', 'Region': cc, 'Type': None}
        return {'Status': 'Yes', 'Region': cc, 'Type': None}

    def _m_gemini():
        st, _, u, body = _ipq_fetch('https://gemini.google.com/', af, timeout=8.0, max_bytes=180000)
        if st == -1:
            return None
        low = body.lower()
        cc = primary_cc
        m = re.search(r'"([A-Z]{2})","https://gemini\.google\.com', body)
        if m:
            cc = _ipq_cc(m.group(1))
        if (cc in _IPQ_GEMINI_BLOCKED_CC) or 'gemini.google.com/faq' in u.lower() or 'not available in your country' in low:
            return {'Status': 'No', 'Region': cc, 'Type': None}
        if st == 200:
            return {'Status': 'Yes', 'Region': cc, 'Type': None}
        return {'Status': 'No', 'Region': cc, 'Type': None}

    def _m_google_search():
        st, _, u, body = _ipq_fetch('https://www.google.com/search?q=test', af, timeout=8.0, max_bytes=120000)
        if st == -1:
            return None
        low = body.lower()
        if st == 429 or '/sorry' in u.lower() or 'unusual traffic' in low or 'g-recaptcha' in low:
            return {'Status': 'Captcha', 'Region': None, 'Type': None}
        if st == 200:
            return {'Status': 'NoCaptcha', 'Region': None, 'Type': None}
        return {'Status': 'Captcha', 'Region': None, 'Type': None}

    def _p_apple():
        st, _, _, body = _ipq_fetch('https://gspe1-ssl.ls.apple.com/pep/gcc', af, timeout=6.0, max_bytes=64)
        return _ipq_cc(body) if st == 200 else None

    def _p_iqiyi():
        st, _, _, body = _ipq_fetch('https://www.iq.com/', af, timeout=7.0, max_bytes=180000)
        if st != 200:
            return None
        m = re.search(r'mod=([a-z]{2,3})', body)
        if m:
            return _IPQ_IQIYI_MOD_MAP.get(m.group(1).lower()) or _ipq_cc(m.group(1))
        return None

    def _p_bing():
        st, _, _, body = _ipq_fetch('https://www.bing.com/', af, timeout=7.0, max_bytes=180000)
        if st != 200:
            return None
        m = re.search(r'Region:"([A-Z]{2})"', body) or re.search(r'\bcc=([A-Z]{2})\b', body)
        return _ipq_cc(m.group(1)) if m else None

    def _p_gplay():
        st, _, _, body = _ipq_fetch('https://play.google.com/store/apps', af, timeout=7.0, max_bytes=200000)
        if st != 200:
            return None
        m = re.search(r'\bgl=([A-Z]{2})\b', body) or re.search(r'"countryCode":"([A-Z]{2})"', body)
        return _ipq_cc(m.group(1)) if m else primary_cc

    def _p_steam():
        st, _, _, body = _ipq_fetch('https://store.steampowered.com/app/730/', af, timeout=8.0, max_bytes=200000)
        if st != 200:
            return None
        m = re.search(r'priceCurrency["\']\s*content=["\']([A-Z]{3})', body) or re.search(r'"currency":"([A-Z]{3})"', body)
        return m.group(1).upper() if m else None

    def _p_netflix_cdn():
        url = f'https://api.fast.com/netflix/speedtest/v2?https=true&token={_IPQ_FAST_TOKEN}&urlCount=1'
        st, _, _, body = _ipq_fetch(url, af, timeout=7.0, max_bytes=32000)
        if st != 200 or not body:
            return None
        try:
            j = json.loads(body)
            targets = j.get('targets') or []
            if not targets:
                return None
            t0 = targets[0]
            loc = t0.get('location') or {}
            city = _ipq_clean_text(loc.get('city'), 24)
            turl = str(t0.get('url') or '')
            m_iata = re.search(r'\.([a-z]{3})\d{2,3}\.', turl) or re.search(r'-([a-z]{3})\d{1,3}-', turl)
            iata = m_iata.group(1).upper() if m_iata else None
            if iata and iata in _IPQ_IATA_ZH:
                return f'{_IPQ_IATA_ZH[iata]} {iata}'
            if city and iata:
                return f'{city} {iata}'
            return city or iata
        except ValueError:
            return None

    local_defs = {
        'US': (
            ('Hulu', 'Hulu', 'https://www.hulu.com/', ('not available in your region', 'outside the united states')),
            ('Max', 'Max', 'https://www.max.com/', ('not available in your region', 'not yet available')),
            ('ParamountPlus', 'Paramount+', 'https://www.paramountplus.com/', ('not available in your region', 'geo')),
            ('Peacock', 'Peacock', 'https://www.peacocktv.com/', ('unavailable in your region', 'not yet available')),
        ),
        'KR': (
            ('CoupangPlay', 'Coupang Play', 'https://www.coupangplay.com/', ('not available', 'access denied')),
            ('TVING', 'TVING', 'https://www.tving.com/', ('not available', 'overseas')),
        ),
        'JP': (
            ('Abema', 'Abema', 'https://api.abema.io/v1/ip/check?device=android', ('"isoCountryCode":"JP"',)),
            ('DMM', 'DMM', 'https://www.dmm.com/', ('not available in your region', 'foreign')),
            ('TVer', 'TVer', 'https://tver.jp/', ('not available', 'overseas')),
        ),
        'HK': (
            ('Viu', 'Viu', 'https://www.viu.com/', ('not available in your region', 'service not available')),
            ('MyTVSuper', 'myTV SUPER', 'https://www.mytvsuper.com/', ('not available in your region',)),
        ),
        'TW': (
            ('Bahamut', '巴哈姆特动画疯', 'https://ani.gamer.com.tw/', ('not available', 'forbidden')),
            ('KKTV', 'KKTV', 'https://www.kktv.me/', ('not available',)),
        ),
        'SG': (
            ('meWATCH', 'meWATCH', 'https://www.mewatch.sg/', ('not available in your region',)),
        ),
        'GB': (
            ('BBCiPlayer', 'BBC iPlayer', 'https://www.bbc.co.uk/iplayer', ('only works in the uk', 'outside the uk')),
            ('ITVX', 'ITVX', 'https://www.itv.com/', ('outside the uk', 'not available')),
        ),
    }

    def _probe_local(key, display, url, markers):
        st, _, _, body = _ipq_fetch(url, af, timeout=7.0, max_bytes=80000)
        if st == -1:
            return None
        if key == 'Abema':
            ok = '"isoCountryCode":"JP"' in body
            return {'Name': display, 'Status': 'Yes' if ok else 'No', 'Region': 'JP' if ok else None}
        low = body.lower()
        blocked = st in (403, 451) or any(mk in low for mk in markers)
        if st == 200 and not blocked:
            return {'Name': display, 'Status': 'Yes', 'Region': primary_cc}
        return {'Name': display, 'Status': 'No', 'Region': None}

    jobs = {
        'm:Netflix': _m_netflix,
        'm:TikTok': _m_tiktok,
        'm:DisneyPlus': _m_disney,
        'm:YouTube': _m_youtube,
        'm:AmazonPrimeVideo': _m_prime,
        'm:Reddit': _m_reddit,
        'm:ChatGPT': _m_chatgpt,
        'm:Claude': _m_claude,
        'm:Gemini': _m_gemini,
        'm:GoogleSearch': _m_google_search,
        'p:Apple': _p_apple,
        'p:iQIYI': _p_iqiyi,
        'p:Bing': _p_bing,
        'p:GooglePlay': _p_gplay,
        'p:Steam': _p_steam,
        'p:NetflixCDN': _p_netflix_cdn,
    }
    for key, display, url, markers in local_defs.get(primary_cc or '', ()):
        jobs[f'l:{key}'] = (lambda k=key, d=display, u=url, m=markers: _probe_local(k, d, u, m))

    media_workers = 2 if _TINY_MEM_HOST else (3 if _LOW_MEM_HOST else 12)
    with concurrent.futures.ThreadPoolExecutor(max_workers=media_workers) as ex:
        futs = {k: ex.submit(fn) for k, fn in jobs.items()}
        for k, f in futs.items():
            try:
                res = f.result(timeout=12.0)
            except Exception:
                res = None
            if res is None:
                continue
            if k == 'm:YouTube':
                m_val, yt_cc = res
                if m_val:
                    media['YouTube'] = m_val
                if yt_cc:
                    platforms['YouTube'] = yt_cc
            elif k.startswith('m:'):
                media[k[2:]] = res
            elif k.startswith('p:'):
                if res:
                    platforms[k[2:]] = res
            elif k.startswith('l:'):
                local_media[k[2:]] = res

    return media, local_media, platforms


def _ipq_system_dns_servers():
    """Read nameservers from /etc/resolv.conf with public fallbacks."""
    servers = []
    try:
        for line in Path('/etc/resolv.conf').read_text(encoding='utf-8', errors='ignore').splitlines():
            parts = line.strip().split()
            if len(parts) >= 2 and parts[0] == 'nameserver':
                try:
                    addr = ipaddress.ip_address(parts[1])
                    if addr.version == 4:
                        servers.append(str(addr))
                except ValueError:
                    pass
    except OSError:
        pass
    for fb in ('1.1.1.1', '8.8.8.8'):
        if fb not in servers:
            servers.append(fb)
    return servers[:3]


def _ipq_parse_dns_a_answers(resp):
    """Extract IPv4 A record octets from a raw DNS response packet."""
    if len(resp) < 12:
        return []
    _, _, qdcount, ancount, _, _ = struct.unpack('!HHHHHH', resp[:12])
    if ancount <= 0:
        return []
    off = 12

    def _skip_name(pos):
        steps = 0
        while pos < len(resp) and steps < 64:
            length = resp[pos]
            if length == 0:
                return pos + 1
            if (length & 0xC0) == 0xC0:
                return pos + 2
            pos += 1 + length
            steps += 1
        return len(resp)

    for _ in range(qdcount):
        off = _skip_name(off) + 4
        if off > len(resp):
            return []
    addrs = []
    for _ in range(ancount):
        off = _skip_name(off)
        if off + 10 > len(resp):
            break
        rtype, rclass, _, rdlen = struct.unpack('!HHIH', resp[off:off + 10])
        off += 10
        if off + rdlen > len(resp):
            break
        if rtype == 1 and rclass == 1 and rdlen == 4:
            addrs.append(tuple(resp[off:off + 4]))
        off += rdlen
    return addrs


def _ipq_dns_query_a(qname, server, timeout=1.5):
    """Send a pure-Python UDP DNS A query; returns 'clean', 'listed', or None."""
    txid = random.randint(0, 65535)
    labels = b''.join(bytes([len(p)]) + p.encode('ascii') for p in qname.strip('.').split('.')) + b'\x00'
    pkt = struct.pack('!HHHHHH', txid, 0x0100, 1, 0, 0, 0) + labels + struct.pack('!HH', 1, 1)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.settimeout(timeout)
        sock.sendto(pkt, (server, 53))
        resp, _ = sock.recvfrom(512)
        if len(resp) < 12:
            return None
        r_txid, flags, _, ancount, _, _ = struct.unpack('!HHHHHH', resp[:12])
        if r_txid != txid:
            return None
        rcode = flags & 0x0F
        if rcode == 3:
            return 'clean'
        if rcode == 0:
            if ancount == 0:
                return 'clean'
            answers = _ipq_parse_dns_a_answers(resp)
            if not answers:
                return None
            # Reject DNSBL policy/rate-limit codes (e.g., Spamhaus 127.255.255.254).
            if any(a == 127 and b == 255 for a, b, _, _ in answers):
                return None
            if any(a == 127 and b == 0 and 2 <= d <= 254 for a, b, _, d in answers):
                return 'listed'
            return None
        return None
    except OSError:
        return None
    finally:
        try:
            sock.close()
        except OSError:
            pass


def _ipq_reverse_for_dnsbl(ip_str, family):
    """Build reversed label prefix for IPv4 or IPv6 DNSBL lookup."""
    addr = ipaddress.ip_address(ip_str)
    if family == 'ipv4' and addr.version == 4:
        return '.'.join(reversed(str(addr).split('.')))
    if family == 'ipv6' and addr.version == 6:
        return '.'.join(reversed(addr.exploded.replace(':', '')))
    return None


_IPQ_NAMED_DNSBL = (
    ('Spamhaus', 'zen.spamhaus.org'),
    ('Barracuda', 'b.barracudacentral.org'),
    ('SpamCop', 'bl.spamcop.net'),
    ('SORBS', 'dnsbl.sorbs.net'),
    ('UCEPROTECT', 'dnsbl-1.uceprotect.net'),
    ('DroneBL', 'dnsbl.dronebl.org'),
    ('0spam', 'bl.0spam.org'),
    ('Mailspike', 'bl.mailspike.net'),
    ('Blocklist.de', 'bl.blocklist.de'),
    ('NordSpam', 'bl.nordspam.com'),
    ('SpamRATS', 'all.spamrats.com'),
    ('PSBL', 'psbl.surriel.com'),
)


def _ipq_probe_mail(ip_str, family):
    """Check outbound TCP port 25 connectivity and concurrent DNSBL status."""
    af = socket.AF_INET6 if family == 'ipv6' else socket.AF_INET
    mx_targets = (
        ('Gmail', 'gmail-smtp-in.l.google.com'),
        ('Outlook', 'outlook-com.olc.protection.outlook.com'),
        ('Apple', 'mx01.mail.icloud.com'),
    )
    mail = {}

    def _test_mx(host):
        try:
            sock = _ipq_connect_socket(host, 25, af, 3.0)
            try:
                sock.close()
            except OSError:
                pass
            return True
        except OSError:
            return False

    rev = _ipq_reverse_for_dnsbl(ip_str, family)
    zones = _IPQ_DNSBL_V6 if family == 'ipv6' else _IPQ_DNSBL_V4
    dns_servers = _ipq_system_dns_servers()
    dns_srv = dns_servers[0] if dns_servers else '1.1.1.1'
    zone_status = {}

    mail_workers = 4 if _LOW_MEM_HOST else 24
    with concurrent.futures.ThreadPoolExecutor(max_workers=mail_workers) as ex:
        mx_futs = {name: ex.submit(_test_mx, host) for name, host in mx_targets}
        bl_futs = {z: ex.submit(_ipq_dns_query_a, f'{rev}.{z}', dns_srv, 1.5) for z in zones} if rev else {}
        for name, f in mx_futs.items():
            try:
                mail[name] = bool(f.result(timeout=4.0))
            except Exception:
                mail[name] = False
        clean_n = listed_n = 0
        for z, f in bl_futs.items():
            try:
                r = f.result(timeout=2.5)
            except Exception:
                r = None
            zone_status[z] = r
            if r == 'clean':
                clean_n += 1
            elif r == 'listed':
                listed_n += 1

    mail['Port25'] = any(mail.get(k) is True for k, _ in mx_targets)
    if clean_n + listed_n > 0:
        mail['DNSBlacklist'] = {
            'Total': len(zones),
            'Clean': clean_n,
            'Marked': 0,
            'Blacklisted': listed_n,
        }
    named_hits = []
    for label_name, zone in _IPQ_NAMED_DNSBL:
        st = zone_status.get(zone)
        if st in ('clean', 'listed'):
            named_hits.append({'name': label_name, 'listed': st == 'listed'})
    return mail, named_hits


def _collect_ip_quality(family, api_keys=None):
    """Run full pure-Python IP quality inspection for one address family (ipv4/ipv6)."""
    ip_str = _ipq_detect_public_ip(family)
    if not ip_str:
        return None
    af = socket.AF_INET6 if family == 'ipv6' else socket.AF_INET
    intel = _ipq_collect_intel(ip_str, af, api_keys=api_keys)

    ipinfo = intel.get('ipinfo') or {}
    scam = intel.get('scam') or {}
    dbip = intel.get('dbip') or {}
    ip2loc = intel.get('ip2loc') or {}
    abuse = intel.get('abuseipdb') or {}
    ip_api = intel.get('ip_api') or {}
    ipwhois = intel.get('ipwhois') or {}
    ipapi_is = intel.get('ipapi_is') or {}
    pcheck = intel.get('proxycheck') or {}
    reg_meta = intel.get('reg_meta') or {}
    reg_cc = reg_meta.get('country')

    geo = {}
    cc_votes = {}

    def _add_geo(prov, cc_raw, city_raw):
        cc = _ipq_cc(cc_raw)
        city = _ipq_clean_text(city_raw, 60)
        if cc or city:
            geo[prov] = {'Country': cc, 'City': city}
        if cc:
            cc_votes[cc] = cc_votes.get(cc, 0) + 1

    ipapi_loc = ipapi_is.get('location') if isinstance(ipapi_is.get('location'), dict) else {}
    _add_geo('IPinfo', ipinfo.get('country'), ipinfo.get('city'))
    _add_geo('SCAMALYTICS', scam.get('country'), scam.get('city'))
    _add_geo('DBIP', dbip.get('countryCode'), dbip.get('city'))
    _add_geo('IP2LOCATION', ip2loc.get('country_code'), ip2loc.get('city_name'))
    _add_geo('AbuseIPDB', abuse.get('countryCode'), None)
    _add_geo('ip-api', ip_api.get('countryCode'), ip_api.get('city'))
    _add_geo('IPWHOIS', ipwhois.get('country_code'), ipwhois.get('city'))
    _add_geo('ipapi', ipapi_loc.get('country_code') or ipapi_is.get('country_code') or ipapi_is.get('country'), ipapi_loc.get('city') or ipapi_is.get('city'))
    _add_geo('ProxyCheck', pcheck.get('isocode'), pcheck.get('city'))

    primary_cc = max(cc_votes, key=cc_votes.get) if cc_votes else None
    primary_city = (
        _ipq_clean_text(ipinfo.get('city'), 60)
        or _ipq_clean_text(ip_api.get('city'), 60)
        or _ipq_clean_text(dbip.get('city'), 60)
        or _ipq_clean_text(ip2loc.get('city_name'), 60)
    )

    asn_str = None
    for cand in (
        (ipinfo.get('asn') or {}).get('asn') if isinstance(ipinfo.get('asn'), dict) else None,
        ip2loc.get('asn'),
        (ipapi_is.get('asn') or {}).get('asn') if isinstance(ipapi_is.get('asn'), dict) else None,
        (ipwhois.get('connection') or {}).get('asn') if isinstance(ipwhois.get('connection'), dict) else None,
        ip_api.get('as'),
        pcheck.get('asn'),
    ):
        if cand is None:
            continue
        m_as = re.search(r'(\d{1,10})', str(cand))
        if m_as:
            asn_str = 'AS' + m_as.group(1)
            break

    org = (
        _ipq_clean_text((ipinfo.get('asn') or {}).get('name') if isinstance(ipinfo.get('asn'), dict) else None)
        or _ipq_clean_text(ip2loc.get('as'))
        or _ipq_clean_text((ipapi_is.get('asn') or {}).get('org') if isinstance(ipapi_is.get('asn'), dict) else None)
        or _ipq_clean_text(abuse.get('isp'))
        or _ipq_clean_text(ip_api.get('org') or ip_api.get('isp'))
        or _ipq_clean_text(pcheck.get('organisation') or pcheck.get('provider'))
    )

    scores = {}
    if isinstance(ip2loc.get('fraud_score'), (int, float)) and 0 <= ip2loc['fraud_score'] <= 100:
        scores['IP2LOCATION'] = int(round(ip2loc['fraud_score']))
    if isinstance(abuse.get('abuseConfidenceScore'), (int, float)) and 0 <= abuse['abuseConfidenceScore'] <= 100:
        scores['AbuseIPDB'] = int(round(abuse['abuseConfidenceScore']))
    if isinstance(scam.get('score'), int):
        scores['SCAMALYTICS'] = scam['score']
    if isinstance(ipapi_is.get('company'), dict):
        ab_raw = str(ipapi_is['company'].get('abuser_score') or '').split()[0]
        try:
            ab_num = float(ab_raw)
            if 0 <= ab_num <= 1:
                scores['ipapi'] = f'{ab_num * 100:.2f}%'
        except ValueError:
            pass
    if isinstance(pcheck.get('risk'), (int, float)) and 0 <= pcheck['risk'] <= 100:
        scores['ProxyCheck'] = int(round(pcheck['risk']))

    factors = {k: {} for k in ('Proxy', 'Tor', 'VPN', 'Server', 'Abuser', 'Robot', 'CountryCode')}
    for prov, g in geo.items():
        if g.get('Country'):
            factors['CountryCode'][prov] = g['Country']

    priv = ipinfo.get('privacy') if isinstance(ipinfo.get('privacy'), dict) else {}
    if priv:
        for src_k, dst_k in (('proxy', 'Proxy'), ('tor', 'Tor'), ('vpn', 'VPN'), ('hosting', 'Server')):
            if isinstance(priv.get(src_k), bool):
                factors[dst_k]['IPinfo'] = priv[src_k]
    for fkey, fval in (scam.get('factors') or {}).items():
        if isinstance(fval, bool) and fkey in factors:
            factors[fkey]['SCAMALYTICS'] = fval
    if ip2loc:
        if isinstance(ip2loc.get('is_proxy'), bool):
            factors['Proxy']['IP2LOCATION'] = ip2loc['is_proxy']
        px_obj = ip2loc.get('proxy') if isinstance(ip2loc.get('proxy'), dict) else {}
        if px_obj:
            for src_k, dst_k in (
                ('is_tor', 'Tor'),
                ('is_vpn', 'VPN'),
                ('is_data_center', 'Server'),
                ('is_spammer', 'Abuser'),
                ('is_scanner', 'Robot'),
            ):
                if isinstance(px_obj.get(src_k), bool):
                    factors[dst_k]['IP2LOCATION'] = px_obj[src_k]
    if abuse:
        if isinstance(abuse.get('isTor'), bool):
            factors['Tor']['AbuseIPDB'] = abuse['isTor']
        if isinstance(abuse.get('abuseConfidenceScore'), (int, float)):
            factors['Abuser']['AbuseIPDB'] = abuse['abuseConfidenceScore'] >= 25
    if ipapi_is:
        for src_k, dst_k in (
            ('is_proxy', 'Proxy'),
            ('is_tor', 'Tor'),
            ('is_vpn', 'VPN'),
            ('is_datacenter', 'Server'),
            ('is_abuser', 'Abuser'),
            ('is_crawler', 'Robot'),
        ):
            if isinstance(ipapi_is.get(src_k), bool):
                factors[dst_k]['ipapi'] = ipapi_is[src_k]
    if ip_api:
        if isinstance(ip_api.get('proxy'), bool):
            factors['Proxy']['ip-api'] = ip_api['proxy']
        if isinstance(ip_api.get('hosting'), bool):
            factors['Server']['ip-api'] = ip_api['hosting']
    if pcheck:
        px = pcheck.get('proxy')
        if px in ('yes', 'no'):
            factors['Proxy']['ProxyCheck'] = (px == 'yes')
        pt = str(pcheck.get('type') or '').lower()
        if pt:
            factors['VPN']['ProxyCheck'] = ('vpn' in pt)
            factors['Server']['ProxyCheck'] = any(k in pt for k in ('hosting', 'business', 'datacenter'))

    usage_types = {}
    company_types = {}
    if isinstance(ipinfo.get('asn'), dict):
        u = _ipq_norm_type(ipinfo['asn'].get('type'))
        if u:
            usage_types['IPinfo'] = u
    if isinstance(ipinfo.get('company'), dict):
        c_t = _ipq_norm_type(ipinfo['company'].get('type'))
        if c_t:
            company_types['IPinfo'] = c_t
    if ip2loc.get('usage_type'):
        u = _ipq_norm_type(ip2loc.get('usage_type'))
        if u:
            usage_types['IP2LOCATION'] = u
    if isinstance(ip2loc.get('as_info'), dict) and ip2loc['as_info'].get('as_usage_type'):
        c_t = _ipq_norm_type(ip2loc['as_info'].get('as_usage_type'))
        if c_t:
            company_types['IP2LOCATION'] = c_t
    if abuse.get('usageType'):
        u = _ipq_norm_type(abuse.get('usageType'))
        if u:
            usage_types['AbuseIPDB'] = u
    if isinstance(ipapi_is.get('asn'), dict) and ipapi_is['asn'].get('type'):
        u = _ipq_norm_type(ipapi_is['asn'].get('type'))
        if u:
            usage_types['ipapi'] = u
    if isinstance(ipapi_is.get('company'), dict) and ipapi_is['company'].get('type'):
        c_t = _ipq_norm_type(ipapi_is['company'].get('type'))
        if c_t:
            company_types['ipapi'] = c_t
    if pcheck.get('type'):
        u = _ipq_norm_type(pcheck.get('type'))
        if u:
            usage_types['ProxyCheck'] = u
    if ip_api:
        if ip_api.get('hosting') is True:
            usage_types['ip-api'] = 'Hosting'
        elif ip_api.get('mobile') is True:
            usage_types['ip-api'] = 'Mobile'
        elif ip_api.get('hosting') is False:
            usage_types['ip-api'] = 'ISP'
    if isinstance(scam.get('factors'), dict) and isinstance(scam['factors'].get('Server'), bool):
        usage_types['SCAMALYTICS'] = 'Hosting' if scam['factors']['Server'] else 'ISP'

    ip_type = next(iter(usage_types.values()), None)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
        fut_media = ex.submit(_ipq_probe_media, af, primary_cc)
        fut_mail = ex.submit(_ipq_probe_mail, ip_str, family)
        media, local_media, platforms = fut_media.result(timeout=25.0)
        mail, named_hits = fut_mail.result(timeout=20.0)

    if isinstance(abuse.get('abuseConfidenceScore'), (int, float)):
        named_hits.append({'name': 'AbuseIPDB', 'listed': abuse['abuseConfidenceScore'] >= 25})

    tz = (
        _ipq_clean_text(ipinfo.get('timezone'), 60)
        or _ipq_clean_text(ip_api.get('timezone'), 60)
        or _ipq_clean_text((ipwhois.get('timezone') or {}).get('id') if isinstance(ipwhois.get('timezone'), dict) else None, 60)
        or _ipq_clean_text(ipapi_loc.get('timezone'), 60)
    )
    as_domain = (
        _ipq_clean_text((ipinfo.get('asn') or {}).get('domain') if isinstance(ipinfo.get('asn'), dict) else None, 80)
        or _ipq_clean_text((ipapi_is.get('asn') or {}).get('domain') if isinstance(ipapi_is.get('asn'), dict) else None, 80)
        or _ipq_clean_text(abuse.get('domain'), 80)
        or _ipq_clean_text((ipwhois.get('connection') or {}).get('domain') if isinstance(ipwhois.get('connection'), dict) else None, 80)
    )
    extra = {}
    if tz:
        extra['timezone'] = tz
    if as_domain:
        extra['as_domain'] = as_domain
    if reg_meta.get('rir'):
        extra['rir'] = reg_meta['rir']
    if isinstance(ipinfo.get('is_anycast'), bool):
        extra['anycast'] = ipinfo['is_anycast']
    elif isinstance(ipapi_is.get('is_anycast'), bool):
        extra['anycast'] = ipapi_is['is_anycast']
    if isinstance(abuse.get('totalReports'), int):
        extra['total_reports'] = abuse['totalReports']
    if named_hits:
        extra['blacklist_hits'] = named_hits

    now_utc = dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    return {
        'Head': {
            'Source': 'HopAgent',
            'Time': now_utc,
            'Version': f'HopAgent-{VERSION}',
        },
        'Info': {
            'ASN': asn_str,
            'Organization': org,
            'Region': {'Code': primary_cc} if primary_cc else {},
            'RegisteredRegion': {'Code': reg_cc} if reg_cc else {},
            'City': {'Name': primary_city} if primary_city else {},
            'Type': ip_type,
        },
        'Type': {
            'Usage': usage_types,
            'Company': company_types,
        },
        'Score': scores,
        'Factor': factors,
        'Geo': geo,
        'Extra': extra,
        'Media': media,
        'LocalMedia': local_media,
        'Platform': platforms,
        'Mail': mail,
    }


@_heavy()
def run_ip_quality(send, cfg):
    for family in ('ipv4', 'ipv6') if detect_public_ipv6() else ('ipv4',):
        report = _collect_ip_quality(family, api_keys=cfg['keys'])
        if report:
            send('/api/agent/ipquality', {'family': family, 'report': report})


def _bench_sysbench_cpu():
    """Run single-core and multi-core CPU benchmark via sysbench (with Python fallback)."""
    sb = shutil.which('sysbench')
    vcpus = max(1, os.cpu_count() or 1)
    if sb:
        def _run_sb(threads):
            p = subprocess.run(
                [sb, 'cpu', '--cpu-max-prime=20000', '--time=4', f'--threads={threads}', 'run'],
                capture_output=True, text=True, timeout=20,
            )
            m = re.search(r'events per second:\s*([0-9]+(?:\.[0-9]+)?)', p.stdout)
            return round(float(m.group(1)), 2) if m else None
        try:
            single = _run_sb(1)
            multi = _run_sb(vcpus) if vcpus > 1 else single
            if single is not None:
                return {'single': single, 'multi': multi if multi is not None else single, 'tool': 'sysbench'}
        except Exception:
            pass
    # Lightweight pure-Python prime-counting fallback
    t0 = time.monotonic()
    events = 0
    while time.monotonic() - t0 < 1.5:
        cnt = 0
        for n in range(2, 2500):
            d = 2
            prime = True
            while d * d <= n:
                if n % d == 0:
                    prime = False
                    break
                d += 1
            if prime:
                cnt += 1
        events += 1
    dur = max(0.1, time.monotonic() - t0)
    s_rate = round(events / dur, 2)
    return {'single': s_rate, 'multi': round(s_rate * vcpus, 2), 'tool': 'python'}


def _bench_memory():
    """Run sequential memory read/write bandwidth benchmark in MiB/s."""
    sb = shutil.which('sysbench')
    if sb:
        def _run_mem(oper):
            p = subprocess.run(
                [sb, 'memory', '--memory-block-size=1M', '--memory-total-size=4G', f'--memory-oper={oper}', '--time=3', 'run'],
                capture_output=True, text=True, timeout=20,
            )
            m = re.search(r'\(([0-9]+(?:\.[0-9]+)?)\s*MiB/sec\)', p.stdout)
            return round(float(m.group(1)), 1) if m else None
        try:
            r = _run_mem('read')
            w = _run_mem('write')
            if r is not None or w is not None:
                return {'read_mibs': r, 'write_mibs': w, 'tool': 'sysbench'}
        except Exception:
            pass
    # Pure-Python chunk copy fallback (adaptive buffer size for 128 MiB - 512 MiB containers)
    headroom_kb = _bench_mem_headroom_kb()
    if _TINY_MEM_HOST or (0 < headroom_kb < 98304):
        chunk_mb = 1
    elif _LOW_MEM_HOST:
        chunk_mb = 2
    else:
        chunk_mb = 8
    chunk_bytes = chunk_mb * 1024 * 1024
    buf = bytearray(chunk_bytes)
    dst = bytearray(chunk_bytes)
    t0 = time.monotonic()
    iters = 0
    while time.monotonic() - t0 < 0.8:
        dst[:] = buf
        iters += 1
    w_mibs = round((iters * float(chunk_mb)) / max(0.05, time.monotonic() - t0), 1)
    t1 = time.monotonic()
    r_iters = 0
    while time.monotonic() - t1 < 0.8:
        _ = dst.find(b'\xff')
        r_iters += 1
    r_mibs = round((r_iters * float(chunk_mb)) / max(0.05, time.monotonic() - t1), 1)
    del buf, dst
    return {'read_mibs': r_mibs, 'write_mibs': w_mibs, 'tool': 'python'}


def _bench_preexec_oom_guard():
    """Create isolated process group, lower CPU priority and raise OOM sacrifice score."""
    try:
        os.setsid()
    except OSError:
        pass
    try:
        os.nice(15)
    except OSError:
        pass
    try:
        with open('/proc/self/oom_score_adj', 'w', encoding='ascii') as f:
            f.write('900')
    except OSError:
        pass


def _bench_mem_info_kb():
    """Return (mem_total_kb, headroom_kb) respecting container cgroup limits."""
    total_kb = 0
    avail_kb = 0
    try:
        for line in Path('/proc/meminfo').read_text(encoding='utf-8', errors='ignore').splitlines():
            parts = line.split()
            if len(parts) < 2 or not parts[1].isdigit():
                continue
            val = int(parts[1])
            if line.startswith('MemTotal:'):
                total_kb = val
            elif line.startswith(('MemAvailable:', 'SwapFree:')):
                avail_kb += val
    except OSError:
        pass
    cg_used, cg_limit = _cgroup_memory_bounds()
    if cg_limit is not None:
        cg_total_kb = cg_limit // 1024
        if total_kb == 0 or cg_total_kb < total_kb:
            total_kb = cg_total_kb
            if cg_used is not None:
                avail_kb = max(0, (cg_limit - cg_used) // 1024)
    return total_kb, avail_kb


def _bench_mem_headroom_kb():
    """Return total MemAvailable + SwapFree (including zram) in KiB."""
    return _bench_mem_info_kb()[1]


def _bench_pick_disk_dir():
    """Prefer real root disk directory over RAM tmpfs for accurate disk I/O measurements."""
    for cand in ('/var/lib/hop-agent', '/var/tmp'):
        try:
            if os.path.isdir(cand) and os.access(cand, os.W_OK):
                return cand
        except OSError:
            pass
    return None


def _bench_disk():
    """Run 4k/64k/512k/1m mixed randrw disk benchmark (MB/s & IOPS)."""
    fio = shutil.which('fio')
    blocks = ('4k', '64k', '512k', '1m')
    out = {}
    base_dir = _bench_pick_disk_dir()
    with tempfile.TemporaryDirectory(prefix='hop-bench-', dir=base_dir) as td:
        fpath = os.path.join(td, 'bench.dat')
        if fio:
            def _run_fio(bs, direct):
                cmd = [
                    fio, '--name=hop', f'--filename={fpath}', '--ioengine=psync',
                    '--rw=randrw', '--rwmixread=50', f'--direct={direct}', '--size=32M',
                    '--runtime=2', '--time_based', f'--bs={bs}', '--output-format=json',
                ]
                p = subprocess.run(
                    cmd, capture_output=True, text=True, timeout=25,
                    preexec_fn=_bench_preexec_oom_guard,
                )
                if p.returncode != 0 or not p.stdout.strip():
                    return None
                data = json.loads(p.stdout)
                job = (data.get('jobs') or [{}])[0]
                rd = job.get('read') or {}
                wr = job.get('write') or {}
                r_mbs = round(float(rd.get('bw_bytes', 0)) / 1_000_000.0, 2)
                w_mbs = round(float(wr.get('bw_bytes', 0)) / 1_000_000.0, 2)
                r_iops = round(float(rd.get('iops', 0)), 1)
                w_iops = round(float(wr.get('iops', 0)), 1)
                return {
                    'read_mbs': r_mbs,
                    'write_mbs': w_mbs,
                    'total_mbs': round(r_mbs + w_mbs, 2),
                    'read_iops': r_iops,
                    'write_iops': w_iops,
                    'total_iops': round(r_iops + w_iops, 1),
                }
            direct_flag = 1
            for bs in blocks:
                try:
                    res = _run_fio(bs, direct_flag)
                    if res is None and direct_flag == 1:
                        direct_flag = 0
                        res = _run_fio(bs, 0)
                    if res:
                        out[bs] = res
                except Exception:
                    pass
                finally:
                    try:
                        os.unlink(fpath)
                    except OSError:
                        pass
            if out:
                out['tool'] = 'fio'
                return out

        # Pure-Python fallback when fio is absent (chunked init avoids large contiguous RAM spikes)
        size_bytes = (2 if _TINY_MEM_HOST else (4 if _LOW_MEM_HOST else 16)) * 1024 * 1024
        try:
            st_vfs = os.statvfs(td)
            free_bytes = st_vfs.f_bavail * (st_vfs.f_frsize or st_vfs.f_bsize or 4096)
            if free_bytes < size_bytes * 4:
                return out
        except OSError:
            pass
        init_chunk = b'\x55' * 65536
        with open(fpath, 'wb') as f:
            for _ in range(size_bytes // len(init_chunk)):
                f.write(init_chunk)
            f.flush()
            os.fsync(f.fileno())
        fd = os.open(fpath, os.O_RDWR)
        try:
            for bs, bsize in (('4k', 4096), ('64k', 65536), ('512k', 524288), ('1m', 1048576)):
                chunk = b'\xaa' * bsize
                max_slot = max(1, size_bytes // bsize)
                t0 = time.monotonic()
                r_ops = w_ops = 0
                while time.monotonic() - t0 < 0.7:
                    off = random.randrange(max_slot) * bsize
                    os.pread(fd, bsize, off)
                    r_ops += 1
                    off2 = random.randrange(max_slot) * bsize
                    os.pwrite(fd, chunk, off2)
                    w_ops += 1
                os.fsync(fd)
                dur = max(0.05, time.monotonic() - t0)
                r_mbs = round((r_ops * bsize) / 1_000_000.0 / dur, 2)
                w_mbs = round((w_ops * bsize) / 1_000_000.0 / dur, 2)
                r_iops = round(r_ops / dur, 1)
                w_iops = round(w_ops / dur, 1)
                out[bs] = {
                    'read_mbs': r_mbs,
                    'write_mbs': w_mbs,
                    'total_mbs': round(r_mbs + w_mbs, 2),
                    'read_iops': r_iops,
                    'write_iops': w_iops,
                    'total_iops': round(r_iops + w_iops, 1),
                }
        finally:
            os.close(fd)
        out['tool'] = 'python'
        return out


def _bench_find_geekbench(major):
    """Locate an installed Geekbench 5 or 6 executable on the host."""
    for n in (f'geekbench{major}',):
        p = shutil.which(n)
        if p and os.access(p, os.X_OK):
            return p
    for cand in (
        f'/usr/local/bin/geekbench{major}',
        f'/opt/geekbench{major}/geekbench{major}',
        f'/opt/geekbench{major}/geekbench_x86_64',
    ):
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _bench_geekbench(major, force=False):
    """Run local Geekbench 5 or 6 with process-group cleanup, OOM-guard and memory thresholds."""
    gb = _bench_find_geekbench(major)
    if not gb:
        return None
    total_kb, headroom = _bench_mem_info_kb()
    # Geekbench 6 peaks ~2.2 GiB and thrashes slow disk swap on 1 GiB RAM hosts; require >= 1.8 GiB RAM.
    if major == 6 and total_kb > 0 and total_kb < (1_500_000 if force else 1_800_000):
        return None
    min_kb = 1_600_000 if major == 6 else 900_000
    if headroom > 0 and headroom < (min_kb // 2 if force else min_kb):
        return None
    proc = None
    try:
        proc = subprocess.Popen(
            [gb, '--cpu'],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            preexec_fn=_bench_preexec_oom_guard,
        )
        out, err = proc.communicate(timeout=540)
        txt = (out or '') + '\n' + (err or '')
        ms = re.search(r'Single-Core Score\s+(\d+)', txt)
        mm = re.search(r'Multi-Core Score\s+(\d+)', txt)
        if ms or mm:
            return {
                'single': float(ms.group(1)) if ms else None,
                'multi': float(mm.group(1)) if mm else None,
            }
    except subprocess.TimeoutExpired:
        if proc is not None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                try:
                    proc.kill()
                except OSError:
                    pass
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
    except Exception:
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
    return None


@_heavy()
def run_benchmark(send, cfg):
    payload = {'measured_at': int(time.time())}
    for key, measure in (
        ('sysbench', _bench_sysbench_cpu),
        ('memory', _bench_memory),
        ('disk', _bench_disk),
        ('geekbench5', lambda: _bench_geekbench(5, force=cfg['include_geekbench'])),
        ('geekbench6', lambda: _bench_geekbench(6, force=cfg['include_geekbench'])),
    ):
        result = measure()
        if result:
            payload[key] = result
    if len(payload) > 1:
        send('/api/agent/benchmarks', payload)


def _ripe_get(endpoint, params, max_bytes=4 * 1024 * 1024):
    qs = urllib.parse.urlencode(params)
    url = f'https://stat.ripe.net/data/{endpoint}/data.json?{qs}'
    req = urllib.request.Request(
        url,
        headers={'Accept': 'application/json', 'User-Agent': f'HopAgent/{VERSION}'},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(req, timeout=10.0) as resp:
        if resp.status != 200:
            return None
        raw = resp.read(max_bytes + 1)
    if len(raw) > max_bytes:
        return None
    obj = json.loads(raw.decode('utf-8', errors='replace'))
    if not isinstance(obj, dict) or obj.get('status', 'ok') != 'ok' or not isinstance(obj.get('data'), dict):
        return None
    return obj['data']


def _parse_asn(val):
    if type(val) is int and 0 < val < 4294967295:
        return val
    if isinstance(val, str) and re.fullmatch(r'(?:AS)?[0-9]{1,10}', val, re.I):
        n = int(re.sub(r'^AS', '', val, flags=re.I))
        return n if 0 < n < 4294967295 else None
    return None


def _parse_epoch(val):
    if type(val) is int and 0 <= val <= 2**40:
        return val
    if isinstance(val, str) and 10 <= len(val) <= 40:
        try:
            d = dt.datetime.fromisoformat(val.replace('Z', '+00:00'))
            if not d.tzinfo:
                d = d.replace(tzinfo=dt.timezone.utc)
            return int(d.timestamp())
        except (ValueError, OverflowError, OSError):
            return None
    return None


def _collect_bgp(ip_str, family):
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return None
    want_ver = 4 if family == 'ipv4' else 6
    if ip_obj.version != want_ver or not ip_obj.is_global:
        return None
    ni = _ripe_get('network-info', {'resource': str(ip_obj)})
    if not ni:
        return None
    raw_prefix = ni.get('prefix')
    try:
        net = ipaddress.ip_network(str(raw_prefix), strict=True)
    except ValueError:
        return None
    if net.version != want_ver or net.prefixlen == 0 or ip_obj not in net:
        return None
    raw_asns = ni.get('asns')
    if not isinstance(raw_asns, list):
        return None
    origins = sorted({a for x in raw_asns[:64] if (a := _parse_asn(x)) is not None})[:8]
    if not origins:
        return None
    host_route = net.prefixlen == net.max_prefixlen
    out = {
        'source': 'RIPEstat / RIS',
        'family': family,
        'status': 'partial',
        'prefix': None if host_route else str(net),
        'prefix_length': net.prefixlen,
        'origins': origins,
        'paths': [],
        'rpki': {},
        'observed_at': None,
        'collectors': [],
        'truncated': False,
        'warnings': ['host_prefix_redacted'] if host_route else [],
        'fetched_at': int(time.time()),
    }
    try:
        lg_cap = 262_144 if _TINY_MEM_HOST else (1024 * 1024 if _LOW_MEM_HOST else 4 * 1024 * 1024)
        lg = _ripe_get('looking-glass', {'resource': str(net)}, max_bytes=lg_cap)
        if lg is None and _LOW_MEM_HOST:
            out['truncated'] = True
            out['warnings'].append('looking_glass_capped_low_mem')
        elif lg and isinstance(lg.get('rrcs'), list):
            origin_set = set(origins)
            paths, seen, collectors = [], set(), set()
            latest = _parse_epoch(lg.get('latest_time')) or _parse_epoch(lg.get('lastest_time'))
            scanned = 0
            truncated = len(lg['rrcs']) > 128
            for rrc in lg['rrcs'][:128]:
                if not isinstance(rrc, dict):
                    continue
                col = rrc.get('rrc')
                if not isinstance(col, str) or not re.fullmatch(r'rrc[0-9]{2,3}', col, re.I):
                    continue
                col = col.lower()
                peers = rrc.get('peers')
                if not isinstance(peers, list):
                    continue
                for peer in peers:
                    if len(paths) >= 256 or scanned >= 4096:
                        truncated = True
                        break
                    scanned += 1
                    if not isinstance(peer, dict) or str(peer.get('prefix') or '') != str(net):
                        continue
                    raw_p = peer.get('as_path')
                    if isinstance(raw_p, str) and len(raw_p) <= 1024:
                        raw_p = raw_p.split()
                    if not isinstance(raw_p, list) or not 1 <= len(raw_p) <= 64:
                        continue
                    p = [_parse_asn(a) for a in raw_p]
                    if not all(p) or p[-1] not in origin_set:
                        continue
                    at = (_parse_epoch(peer.get('latest_time'))
                          or _parse_epoch(peer.get('lastest_time'))
                          or _parse_epoch(peer.get('last_updated')))
                    if at is not None and (latest is None or at > latest):
                        latest = at
                    key = (col, tuple(p))
                    if key not in seen:
                        seen.add(key)
                        collectors.add(col)
                        paths.append({'as_path': p, 'collector': col, 'observed_at': at})
                if truncated and len(paths) >= 256:
                    break
            out['paths'] = paths
            out['collectors'] = sorted(collectors)
            out['observed_at'] = latest
            out['truncated'] = truncated
            if paths:
                out['status'] = 'ok'
            else:
                out['warnings'].append('no_observed_paths')
    except Exception:
        out['warnings'].append('looking_glass_unavailable')

    for asn in origins:
        try:
            rv = _ripe_get('rpki-validation', {'resource': str(asn), 'prefix': str(net)})
            st = rv.get('status') if isinstance(rv, dict) else None
            out['rpki'][str(asn)] = st if st in ('valid', 'invalid_asn', 'invalid_length', 'unknown') else 'unavailable'
        except Exception:
            out['rpki'][str(asn)] = 'unavailable'
    if 'unavailable' in out['rpki'].values():
        out['warnings'].append('rpki_partial')
    return out


@_heavy()
def run_bgp(send, cfg):
    for family in ('ipv4', 'ipv6'):
        ip = _ipq_detect_public_ip(family)
        report = _collect_bgp(ip, family) if ip else None
        if report:
            send('/api/agent/bgp', {'family': family, 'report': report})


def _probe_icmp_target(host, allow_loopback=False, try_ipv6=True, probes=OBS_PROBES):
    """Resolve host (IP literal or domain) and run bounded ICMP ping probes per address family."""
    families = (('ipv4', socket.AF_INET), ('ipv6', socket.AF_INET6))
    chosen = {}
    lit_ip = None
    try:
        lit_ip = ipaddress.ip_address(host)
    except ValueError:
        lit_ip = None
    if lit_ip is not None:
        if _safe_target_ip(str(lit_ip), allow_loopback=allow_loopback):
            fam = socket.AF_INET6 if lit_ip.version == 6 else socket.AF_INET
            if fam == socket.AF_INET or try_ipv6:
                chosen[fam] = str(lit_ip)
    else:
        query_family = socket.AF_UNSPEC if try_ipv6 else socket.AF_INET
        try:
            records = socket.getaddrinfo(host, None, query_family, socket.SOCK_STREAM)
        except OSError:
            records = []
        for family, _, _, _, addr in records:
            if family in (socket.AF_INET, socket.AF_INET6) and family not in chosen:
                if _safe_target_ip(addr[0], allow_loopback=allow_loopback):
                    chosen[family] = addr[0]
    result = {}
    ips = {}
    cnt = max(1, min(6, int(probes)))
    for key, family in families:
        if (key == 'ipv6' and not try_ipv6) or family not in chosen:
            result[key] = {'status': 'unavailable', 'rtt_ms': None}
            continue
        ip_str = chosen[family]
        ips[key] = ip_str
        res = _icmp_ping_ip(ip_str, key, count=cnt, timeout=OBS_PROBE_TIMEOUT)
        if res and res.get('status') == 'ok' and res.get('rtt_ms') is not None:
            loss_pct = float(res.get('loss_pct', 0.0) or 0.0)
            lost = min(cnt - 1, max(0, int(round(cnt * loss_pct / 100.0))))
            result[key] = {
                'status': 'ok',
                'rtt_ms': round(float(res['rtt_ms']), 3),
                'sent': cnt,
                'lost': lost,
            }
        else:
            result[key] = {'status': 'failed', 'rtt_ms': None, 'sent': cnt, 'lost': cnt}
    return result, ips


def _measure_latency(target, try_ipv6, allow_loopback):
    if target.get('protocol') == 'icmp':
        return _probe_icmp_target(target['host'], allow_loopback=allow_loopback, try_ipv6=try_ipv6)[0]
    return _probe_tcp_target(target['host'], target['port'], allow_loopback=allow_loopback,
                             try_ipv6=try_ipv6, probes=OBS_PROBES)[0]


class LatencyRunner:
    """Measures the latency targets, each at its own interval."""

    def __init__(self, send, allow_loopback):
        self.send = send
        self.allow_loopback = allow_loopback
        self.background = Background('hop-latency', patience=PROBE_WATCHDOG_SECONDS)
        self.due = {}

    def poll(self, targets, interval, wait=False):
        if self.background.busy():
            return
        now = time.monotonic()
        due, batch = {}, []
        for target in targets[:MAX_OBS_TARGETS]:
            if target.get('protocol') != 'icmp' and not 1 <= target['port'] <= 65535:
                continue
            step = target.get('interval_sec') or interval
            at = self.due.get((target['id'], step), now)
            if at <= now + 0.75:
                batch.append(target)
                # Keep the rhythm unless a whole turn was missed.
                at = step + (at if now - at < step else now)
            due[target['id'], step] = at
        self.due = due
        if batch:
            self.background.start(self._measure, batch, wait=wait)

    def _measure(self, batch):
        measured_at = int(time.time())
        try_ipv6 = self.allow_loopback or detect_public_ipv6()
        jobs = {target['id']: functools.partial(_measure_latency, target, try_ipv6, self.allow_loopback) for target in batch}
        rows = [{'target_id': target_id, 'family': family, **sample, 'measured_at': measured_at}
                for target_id, samples in _run_all(jobs, workers=8 if _LOW_MEM_HOST else 32, timeout=50)
                for family, sample in samples.items()]
        if rows:
            self.send('/api/agent/observations', {'latencies': rows[:MAX_OBS_LATENCIES], 'traces': []}, attempts=1)


@_heavy()
def run_routes(geo, send, cfg):
    """Trace the way from here to Chinese carriers, and from machines inside China to here."""
    scope = cfg['trigger_filter']  # what a manual run is limited to
    targets = [t for t in cfg['trace_targets']
               if t['region'] in (scope.get('regions') or [t['region']]) and t['carrier'] in (scope.get('carriers') or [t['carrier']])]
    protocols = scope.get('protocols') or cfg['protocols']
    if cfg['include_outbound']:
        outbound = threading.Thread(target=_trace_outbound, args=(send, targets, geo.value), name='hop-outbound', daemon=True)
        outbound.start()
        if _LOW_MEM_HOST:
            outbound.join()
    nexttrace = _ensure_nexttrace()
    if not nexttrace and not (shutil.which('mtr') and _cap_net_raw_bounded()):
        return

    def trace(ip, port, family):
        traces = {}
        if nexttrace:
            # The ICMP pass also asks who runs each router; the TCP pass mostly meets the same ones.
            named = _run_nexttrace(nexttrace, ip, port, protocol='icmp', with_geo=True)
            traces['icmp'] = named
            if 'tcp' in protocols:
                traces['tcp'] = _run_nexttrace(nexttrace, ip, port, protocol='tcp')
                _merge_hop_geo(traces['tcp'], named)
        for protocol in protocols:
            if not traces.get(protocol):
                traces[protocol] = _run_mtr_trace(ip, port, family, protocol=protocol)
            if not traces[protocol]:
                time.sleep(1)
                traces[protocol] = _run_mtr_trace(ip, port, family, protocol=protocol)
        return {protocol: traces[protocol] for protocol in protocols if traces[protocol]}

    families = _families()
    own_networks = _self_networks(*public_ips().values())
    jobs = {(target['id'], family): functools.partial(trace, ip, target['port'], family)
            for target in targets for family, ip in (_resolve(target['host'], target['port'], families) or {}).items()}
    finished = []

    def report():
        _enrich_and_strip_hops([hop for trace in finished for hop in trace['hops']], self_nets=own_networks)
        send('/api/agent/observations', {'latencies': [], 'traces': finished})

    for (target_id, family), traces in _run_all(jobs, workers=1 if _LOW_MEM_HOST else 4 if nexttrace else 6, timeout=2400):
        finished += [{'target_id': target_id, 'direction': 'return', 'protocol': protocol, 'family': family,
                      'measured_at': int(time.time()), 'hops': hops} for protocol, hops in traces.items()]
        if len(finished) >= (2 if scope else 8):
            report()
            finished = []
    if finished:
        report()


PEER_PROBE_DEFAULT_TCP_PORTS = (443, 80, 22)
_PING_RTT_RE = re.compile(r'time[=<]\s*(\d+(?:\.\d+)?)\s*ms', re.I)
_PING_LOSS_RE = re.compile(r'(\d+(?:\.\d+)?)%\s*(?:packet\s+)?loss', re.I)


def _median_value(values):
    """Return the statistical median of a non-empty numeric sequence."""
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return float(ordered[mid])
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def _icmp_ping_ip(ip_addr, family, count=4, timeout=2.0):
    """Run bounded ICMP ping probes to a validated IP and return median RTT/loss or None."""
    if os.environ.get('HOP_TEST_FORCE_TCP_FALLBACK') == '1':
        return None
    if sys.platform == 'win32':
        cmd = ['ping', '-n', str(count), '-w', str(int(timeout * 1000)), '-6' if family == 'ipv6' else '-4', ip_addr]
    else:
        ping_bin = shutil.which('ping')
        if family == 'ipv6' and not ping_bin:
            ping_bin = shutil.which('ping6')
        if not ping_bin:
            return None
        if os.path.basename(ping_bin) == 'ping6':
            cmd = [ping_bin, '-n', '-c', str(count), '-i', '0.2', '-W', str(max(1, int(timeout))), ip_addr]
        else:
            flag = '-6' if family == 'ipv6' else '-4'
            cmd = [ping_bin, flag, '-n', '-c', str(count), '-i', '0.2', '-W', str(max(1, int(timeout))), ip_addr]
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=max(4.0, count * timeout + 2.0),
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    output = (proc.stdout or '') + '\n' + (proc.stderr or '')
    rtts = []
    for m in _PING_RTT_RE.finditer(output):
        try:
            val = float(m.group(1))
        except ValueError:
            continue
        if 0.0 <= val < 10000.0:
            rtts.append(val)
    if not rtts:
        return None
    loss_m = _PING_LOSS_RE.search(output)
    if loss_m:
        try:
            loss_pct = max(0.0, min(100.0, float(loss_m.group(1))))
        except ValueError:
            loss_pct = max(0.0, (count - len(rtts)) / count * 100.0)
    else:
        loss_pct = max(0.0, (count - len(rtts)) / count * 100.0)
    return {
        'status': 'ok',
        'rtt_ms': round(_median_value(rtts), 2),
        'loss_pct': round(loss_pct, 1),
        'method': 'icmp',
        'error': '',
    }


def _tcp_connect_once_ip(ip_addr, family, port, timeout=1.5):
    """Perform a single TCP connect to a literal IP and return RTT in ms or None."""
    af = socket.AF_INET6 if family == 'ipv6' else socket.AF_INET
    addr = (ip_addr, port, 0, 0) if family == 'ipv6' else (ip_addr, port)
    t0 = time.monotonic()
    try:
        with socket.socket(af, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(addr)
        rtt_ms = (time.monotonic() - t0) * 1000.0
        if rtt_ms >= OBS_RETRANSMIT_MS:
            return None
        return rtt_ms
    except OSError:
        return None


def _tcp_fallback_probe_ip(ip_addr, family, ports=PEER_PROBE_DEFAULT_TCP_PORTS, timeout=1.5):
    """Fallback to TCP connect probes across common ports when ICMP ping is blocked."""
    clean_ports = []
    for p in (ports or PEER_PROBE_DEFAULT_TCP_PORTS):
        if type(p) is int and 1 <= p <= 65535 and p not in clean_ports:
            clean_ports.append(p)
    if not clean_ports:
        clean_ports = list(PEER_PROBE_DEFAULT_TCP_PORTS)
    for port in clean_ports[:4]:
        first = _tcp_connect_once_ip(ip_addr, family, port, timeout=timeout)
        if first is None:
            continue
        rtts = [first]
        sent = 1
        for _ in range(2):
            time.sleep(0.15)
            sent += 1
            sample = _tcp_connect_once_ip(ip_addr, family, port, timeout=timeout)
            if sample is not None:
                rtts.append(sample)
        loss_pct = round((sent - len(rtts)) / sent * 100.0, 1)
        return {
            'status': 'ok',
            'rtt_ms': round(_median_value(rtts), 2),
            'loss_pct': loss_pct,
            'method': 'tcp',
            'error': '',
        }
    return {
        'status': 'failed',
        'rtt_ms': None,
        'loss_pct': 100.0,
        'method': '',
        'error': '目标禁 Ping 或常用端口不可达',
    }


def measure_peer_probe(ip_addr, family, tcp_ports=PEER_PROBE_DEFAULT_TCP_PORTS, allow_loopback=False):
    """Measure peer-to-peer RTT: ICMP ping first, automatic TCP fallback if ICMP fails."""
    if family not in ('ipv4', 'ipv6') or not isinstance(ip_addr, str) or not _safe_target_ip(ip_addr, allow_loopback=allow_loopback):
        return {'status': 'failed', 'rtt_ms': None, 'loss_pct': 100.0, 'method': '', 'error': '目标地址无效'}
    try:
        ip_obj = ipaddress.ip_address(ip_addr)
    except ValueError:
        return {'status': 'failed', 'rtt_ms': None, 'loss_pct': 100.0, 'method': '', 'error': '目标地址无效'}
    if (family == 'ipv4' and ip_obj.version != 4) or (family == 'ipv6' and ip_obj.version != 6):
        return {'status': 'failed', 'rtt_ms': None, 'loss_pct': 100.0, 'method': '', 'error': '地址族不匹配'}
    res = _icmp_ping_ip(str(ip_obj), family)
    if res is not None:
        return res
    return _tcp_fallback_probe_ip(str(ip_obj), family, ports=tcp_ports)


class PeerProbeRunner:
    """Measures the way to other machines when the panel asks for it."""

    def __init__(self, send, allow_loopback):
        self.send = send
        self.allow_loopback = allow_loopback
        self.running = set()

    def start(self, tasks, wait=False):
        # The panel repeats a task until its result arrives.
        tasks = {task['probe_id']: task for task in tasks[:12] if task['probe_id'] not in self.running}
        if tasks:
            self.running.update(tasks)
            Background('hop-peer-probe').start(self._measure, tasks, wait=wait)

    def _measure(self, tasks):
        try:
            jobs = {probe_id: functools.partial(measure_peer_probe, task['ip'], task['family'], task['tcp_ports'], self.allow_loopback)
                    for probe_id, task in tasks.items()}
            results = [{'probe_id': probe_id, 'dst_id': tasks[probe_id]['dst_id'], 'family': tasks[probe_id]['family'], **result}
                       for probe_id, result in _run_all(jobs, workers=4, timeout=18)]
            if results:
                self.send('/api/agent/peer-probe', {'results': results}, attempts=1)
        finally:
            self.running.difference_update(tasks)


def public_ips():
    """{family: address} this machine is reached at."""
    return {family: ip for family in _families() if (ip := _ipq_detect_public_ip(family))}


def heartbeat(url, token, metrics=None, extra=None, *, config_rev=None, include_meta=True):
    payload = {
        'agent_version': VERSION,
        'uptime_seconds': uptime_seconds(),
        'ipv6_configured': ipv6_configured(),
        **(extra or {}),
    }
    if include_meta:
        payload.update(hostname=socket.gethostname(), hardware=HARDWARE, os=OS_LABEL)
    if config_rev:
        payload['config_rev'] = config_rev
    if metrics is not None:
        payload['metrics'] = metrics.sample()
    result = post(url, '/api/agent/heartbeat', payload, token=token)
    if result.get('ok') is not True:
        raise AgentError('Server did not acknowledge the heartbeat.')
    return result


def _has_ping_tool(family):
    """Return True if an ICMP ping binary is available for the given family (4 or 6)."""
    if sys.platform == 'win32':
        return True
    if shutil.which('ping'):
        return True
    if family == 6 and shutil.which('ping6'):
        return True
    return False


def _probe_block_point(name, host, port, family, allow_loopback=False):
    """Measure one China carrier test point with 4 ICMP pings + 4 TCP handshakes."""
    af = socket.AF_INET6 if family == 6 else socket.AF_INET
    fam_str = 'ipv6' if family == 6 else 'ipv4'
    ip_str = ''
    try:
        lit = ipaddress.ip_address(host)
    except ValueError:
        lit = None
    if lit is not None:
        if lit.version == family and _safe_target_ip(str(lit), allow_loopback=allow_loopback):
            ip_str = str(lit)
    else:
        try:
            records = socket.getaddrinfo(host, port, af, socket.SOCK_STREAM, socket.IPPROTO_TCP)
        except OSError:
            records = []
        for rfam, _, _, _, addr in records:
            if rfam == af and _safe_target_ip(addr[0], allow_loopback=allow_loopback):
                ip_str = addr[0]
                break
    if not ip_str:
        return {
            'name': name,
            'ip': host,
            'port': port,
            'icmp_loss': 100 if _has_ping_tool(family) else None,
            'tcp_ok': 0,
            'tcp_total': BLOCK_PROBES,
        }
    if _has_ping_tool(family):
        ping_res = _icmp_ping_ip(ip_str, fam_str, count=BLOCK_PROBES, timeout=2.0)
        if ping_res and ping_res.get('status') == 'ok':
            icmp_loss = int(round(float(ping_res.get('loss_pct', 0.0))))
        else:
            icmp_loss = 100
    else:
        icmp_loss = None

    tcp_ok = 0
    for idx in range(BLOCK_PROBES):
        if idx:
            time.sleep(OBS_PROBE_GAP)
        rtt = _tcp_connect_once_ip(ip_str, fam_str, port, timeout=1.5)
        if rtt is not None:
            tcp_ok += 1
    return {
        'name': name,
        'ip': ip_str,
        'port': port,
        'icmp_loss': icmp_loss,
        'tcp_ok': tcp_ok,
        'tcp_total': BLOCK_PROBES,
    }


def run_block_check(allow_loopback, send, cfg):
    """Check from here whether Chinese carriers can be reached."""
    families = (4, 6) if allow_loopback or detect_public_ipv6() else (4,)
    jobs = {(family, index): functools.partial(_probe_block_point, point['name'], point['host'], point['port'], family, allow_loopback)
            for family in families for index, point in enumerate(cfg[f'targets_v{family}'])}
    results = dict(_run_all(jobs, workers=3 if _LOW_MEM_HOST else 8, timeout=35))
    reports = [{'family': family, 'targets': [results[key] for key in jobs if key[0] == family and key in results]}
               for family in families]
    reports = [report for report in reports if report['targets']]
    if reports:
        send('/api/agent/block-check', {'families': reports})


def _parse_agent_semver(val):
    if not isinstance(val, str):
        return (0, 0, 0)
    m = re.fullmatch(r'v?([0-9]{1,4})\.([0-9]{1,4})\.([0-9]{1,4})', val.strip(), re.I)
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _extract_source_version(raw_bytes, filename='<agent.py>'):
    compile(raw_bytes, filename, 'exec')
    tree = ast.parse(raw_bytes)
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'VERSION' for t in node.targets):
            val = ast.literal_eval(node.value)
            if isinstance(val, str) and _parse_agent_semver(val) > (0, 0, 0):
                return val.strip()
    return ''


class SelfUpgradeRunner:
    """In-place OTA self-upgrader triggered via authenticated HTTPS heartbeat with SHA-256 & AST verification."""
    def __init__(self, url, state_path):
        self.enabled = (sys.platform == 'linux' and isinstance(url, str) and url.startswith('https://'))
        self.state_path = Path(state_path)
        self._last_attempt_at = 0.0
        self._last_trigger = 0

    def maybe_upgrade(self, url, cfg):
        if not self.enabled or not isinstance(cfg, dict):
            return False
        target_ver = cfg.get('target_version')
        expected_sha = cfg.get('sha256')
        trigger_at = cfg.get('trigger_at', 0)
        if not isinstance(target_ver, str) or not isinstance(expected_sha, str) or type(trigger_at) is not int or trigger_at <= 0:
            return False
        expected_sha = expected_sha.strip().lower()
        if not re.fullmatch(r'[0-9a-f]{64}', expected_sha):
            return False
        if _parse_agent_semver(target_ver) <= _parse_agent_semver(VERSION):
            return False
        now_mono = time.monotonic()
        if trigger_at == self._last_trigger and (now_mono - self._last_attempt_at) < 60.0:
            return False
        self._last_trigger = trigger_at
        self._last_attempt_at = now_mono

        try:
            script_path = Path(__file__).resolve()
        except OSError:
            return False
        if not script_path.is_file() or script_path.is_symlink():
            return False
        script_dir = script_path.parent
        if not os.access(script_dir, os.W_OK):
            return False

        tmp_path = script_dir / f'.agent.py.ota.{os.getpid()}'
        try:
            req = urllib.request.Request(
                f'{url.rstrip("/")}/agent.py',
                headers={'Accept': 'text/plain', 'User-Agent': f'HopAgent/{VERSION}'},
            )
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
            with opener.open(req, timeout=25.0) as resp:
                if resp.status != 200:
                    return False
                raw = resp.read(524288 + 1)
            if not raw or len(raw) > 524288 or b'\x00' in raw:
                return False
            if hashlib.sha256(raw).hexdigest().lower() != expected_sha:
                return False
            parsed_ver = _extract_source_version(raw, str(script_path))
            if parsed_ver != target_ver or _parse_agent_semver(parsed_ver) <= _parse_agent_semver(VERSION):
                return False

            with open(tmp_path, 'wb') as f_out:
                f_out.write(raw)
                f_out.flush()
                os.fsync(f_out.fileno())
            os.chmod(tmp_path, 0o644)

            chk = subprocess.run(
                [sys.executable, '-B', str(tmp_path), '--help'],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10.0,
            )
            if chk.returncode != 0:
                return False

            try:
                bak_path = self.state_path.resolve().parent / 'agent.py.previous'
                shutil.copy2(script_path, bak_path)
            except Exception:
                pass

            os.replace(tmp_path, script_path)
            try:
                dir_fd = os.open(str(script_dir), os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass

            print(f'OTA upgraded Hop Agent v{VERSION} -> v{parsed_ver}; restarting in-place.', file=sys.stderr, flush=True)
            os.execv(sys.executable, [sys.executable, '-B', str(script_path), 'run', '--state', str(self.state_path)])
        except Exception as exc:
            print(f'OTA self-upgrade skipped ({exc}).', file=sys.stderr, flush=True)
            return False
        finally:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
        return False


_ANSI_ESCAPE_RE = re.compile(r'\x1b\[[0-9;]*[A-Za-z]')
_FWD_TOKEN_RE = re.compile(r'^[A-Za-z0-9_-]{12,128}$')


class ForwardEnrollRunner:
    """Safely execute one-time built-in forwarder SSH key & Realm enrollment in background."""

    def __init__(self, url, *, allow_loopback=None):
        self.allow_loopback = (
            bool(isinstance(url, str) and url.startswith('http://127.0.0.1'))
            if allow_loopback is None
            else bool(allow_loopback)
        )
        self._lock = threading.Lock()
        self._busy = False
        self._last_trigger = 0
        self._done_tokens = set()

    def maybe_run(self, url, agent_token, cfg):
        if not isinstance(cfg, dict):
            return False
        panel_url = str(cfg.get('panel_url') or '').strip().rstrip('/')
        enroll_tok = str(cfg.get('token') or '').strip()
        trigger_at = cfg.get('trigger_at', 0)
        if not panel_url or not enroll_tok or type(trigger_at) is not int or trigger_at <= 0:
            return False
        if not _FWD_TOKEN_RE.fullmatch(enroll_tok):
            return False
        valid_scheme = panel_url.startswith('https://') or (self.allow_loopback and panel_url.startswith('http://127.0.0.1'))
        if not valid_scheme or any(ch.isspace() or ord(ch) < 32 for ch in panel_url):
            return False
        with self._lock:
            if self._busy or trigger_at <= self._last_trigger or enroll_tok in self._done_tokens:
                return False
            self._busy = True
            self._last_trigger = trigger_at
        threading.Thread(
            target=self._execute,
            args=(url, agent_token, panel_url, enroll_tok, trigger_at),
            name='hop-forward-enroll',
            daemon=True,
        ).start()
        return True

    def _report(self, url, agent_token, enroll_tok, trigger_at, ok_flag, exit_code, detail):
        clean_det = _ANSI_ESCAPE_RE.sub('', str(detail or '')).strip()
        lines = [ln.strip() for ln in clean_det.splitlines() if ln.strip()]
        summary = ' | '.join(lines[-4:])[:360] if lines else ''
        try:
            post(
                url,
                '/api/agent/forward-enroll',
                {
                    'token': enroll_tok,
                    'trigger_at': trigger_at,
                    'ok': bool(ok_flag),
                    'exit_code': int(exit_code),
                    'detail': summary,
                },
                token=agent_token,
            )
        except Exception:
            pass

    def _execute(self, url, agent_token, panel_url, enroll_tok, trigger_at):
        try:
            if sys.platform != 'linux' and not self.allow_loopback:
                self._report(url, agent_token, enroll_tok, trigger_at, False, 1, '目标系统非 Linux，无法自动安装转发内核')
                return
            if hasattr(os, 'geteuid') and os.geteuid() != 0 and not self.allow_loopback:
                self._report(url, agent_token, enroll_tok, trigger_at, False, 1, '当前探针非 root 运行，请使用单行命令或 SSH 激活')
                return
            req = urllib.request.Request(
                f'{panel_url}/enroll.sh',
                headers={'Accept': 'text/plain', 'User-Agent': f'HopAgent/{VERSION}'},
            )
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
            with opener.open(req, timeout=25.0) as resp:
                if resp.status != 200:
                    self._report(url, agent_token, enroll_tok, trigger_at, False, resp.status, f'拉取转发脚本失败 (HTTP {resp.status})')
                    return
                raw = resp.read(262144 + 1)
            if not raw or len(raw) > 262144 or b'\x00' in raw or not raw.lstrip().startswith(b'#!/bin/sh'):
                self._report(url, agent_token, enroll_tok, trigger_at, False, 1, '转发安装脚本校验未通过')
                return
            shell_bin = '/bin/sh' if Path('/bin/sh').is_file() else (shutil.which('sh') or '/bin/sh')
            proc = subprocess.run(
                [shell_bin, '-s', '--', panel_url, enroll_tok],
                input=raw,
                capture_output=True,
                timeout=180.0,
            )
            out_txt = (proc.stdout or b'').decode('utf-8', errors='replace')
            err_txt = (proc.stderr or b'').decode('utf-8', errors='replace')
            combined = (out_txt + '\n' + err_txt).strip()
            ok_flag = proc.returncode == 0
            if ok_flag:
                with self._lock:
                    self._done_tokens.add(enroll_tok)
            self._report(url, agent_token, enroll_tok, trigger_at, ok_flag, proc.returncode, combined)
        except subprocess.TimeoutExpired:
            self._report(url, agent_token, enroll_tok, trigger_at, False, 124, '自动安装转发内核超时，请使用下方单行命令或 SSH 激活')
        except Exception as exc:
            self._report(url, agent_token, enroll_tok, trigger_at, False, 1, f'自动开启转发异常：{exc}')
        finally:
            with self._lock:
                self._busy = False


def run(path, once):
    if sys.platform == 'linux':
        threading.stack_size(512 * 1024)
    url, token = load_state(path)
    local = url.startswith('http://')  # only for a panel on this very machine, as in development
    send = functools.partial(deliver, url, token)
    metrics = HostMetrics() if sys.platform == 'linux' else None
    geo = Refresher('hop-geo', fetch_geo_info, keep=GEO_INTERVAL, retry=900)
    lookups = {'management_probe': Refresher('hop-panel-probe', functools.partial(probe_panel, url), keep=PROBE_INTERVAL, retry=PROBE_INTERVAL)}
    if not local:
        lookups['geo'] = geo
        lookups['public_ips'] = Refresher('hop-public-ip', public_ips, keep=1800, retry=120)
    latency = LatencyRunner(send, local)
    peers = PeerProbeRunner(send, local)
    checks = {
        'speed_config': Check('hop-speedtest', run_speedtests, send, delay=45),
        'ipquality_config': Check('hop-ipquality', run_ip_quality, send, delay=65),
        'bgp_config': Check('hop-bgp', run_bgp, send, delay=85),
        'block_config': Check('hop-block-check', functools.partial(run_block_check, local), send, delay=95,
                              on_request=True, patience=PROBE_WATCHDOG_SECONDS),
        'benchmark_config': Check('hop-benchmark', run_benchmark, send, delay=110),
    }
    routes, scoped_routes = (Check(name, functools.partial(run_routes, geo), send, delay=600, on_request=True)
                             for name in ('hop-route-trace', 'hop-route-scoped'))
    upgrade = SelfUpgradeRunner(url, path)
    enroll = ForwardEnrollRunner(url)

    def follow(config, tasks):
        """Start whatever is due by the panel's settings, and the one-time tasks that came with this answer."""
        if tasks.get('peer_probes'):
            peers.start(tasks['peer_probes'], wait=once)
        if config.get('targets'):
            latency.poll(config['targets'], config['probe_interval'], wait=once)
        if once:
            return
        if tasks.get('agent_upgrade'):
            upgrade.maybe_upgrade(url, tasks['agent_upgrade'])
        if tasks.get('forward_enroll'):
            enroll.maybe_run(url, token, tasks['forward_enroll'])
        for key, check in checks.items():
            if config.get(key):
                check.poll(config[key])
        plan = config.get('route_config') or {}
        if plan.get('trace_targets') and not local:
            if plan['trigger_filter']:
                # A manual run for some provinces or carriers does not wait for a full round to end.
                scoped_routes.poll({**plan, 'enabled': False})
                plan = {**plan, 'trigger_filter': {}, 'trigger_at': 0}
            if not plan['last_run_at']:
                # A new machine is traced once even when later runs are only on request.
                plan = {**plan, 'interval': plan['interval'] or TRACE_INTERVAL, 'stagger_sec': 0}
            routes.poll(plan)

    interval = INTERVAL
    delay = RETRY_MIN_DELAY
    config, revision, sent = {}, '', {}
    resync = True
    described_at, described_as = 0, None
    while True:
        started = time.monotonic()
        try:
            known = {key: lookup.current(wait=once) for key, lookup in lookups.items()}
            hostname = socket.gethostname()
            describe = resync or started - described_at >= 300 or hostname != described_as
            news = {key: value for key, value in known.items()
                    if value and (value is not sent.get(key) or describe and key != 'management_probe')}
            ack = heartbeat(url, token, metrics, news, config_rev=None if describe else revision, include_meta=describe)
            sent.update(news)
            if describe:
                resync = False
                described_at, described_as = started, hostname
            if ack.get('need_meta') is True:
                resync = True
            interval = ack.get('hb_interval')
            if type(interval) is not int or not 1 <= interval <= 60:
                interval = INTERVAL
            if 'targets' in ack:
                config, revision = ack, ack.get('rev', '')
            elif revision and ack.get('rev', revision) != revision:
                revision = ''
                resync = True
            try:
                follow(config, ack)
            except (AttributeError, LookupError, TypeError, ValueError) as err:
                # A mistake in the panel's settings must not take the heartbeat down too.
                print(f'Ignored invalid settings from the panel: {err!r}', file=sys.stderr, flush=True)
        except AgentError as err:
            resync = True
            if once or not err.retry:
                raise
            print(f'{err} Retrying in {delay}s.', file=sys.stderr, flush=True)
            time.sleep(delay)
            delay = min(MAX_BACKOFF, delay * 2)
        else:
            if once:
                print('Heartbeat accepted.')
                return
            delay = max(RETRY_MIN_DELAY, interval)
            time.sleep(max(0, interval - (time.monotonic() - started)))


def main():
    parser = argparse.ArgumentParser(description='Enroll a VPS and report local heartbeat metrics.')
    # Reject unknown arguments without echoing values (including a misplaced token).
    parser.error = lambda message: (parser.print_usage(sys.stderr), parser.exit(2, 'Invalid command or options. See --help.\n'))
    commands = parser.add_subparsers(dest='command', required=True)
    enroll = commands.add_parser('enroll', allow_abbrev=False)
    enroll.error = parser.error
    enroll.add_argument('--url', required=True)
    enroll.add_argument('--state', type=Path, required=True)
    enroll.add_argument('--token-stdin', action='store_true')
    run_cmd = commands.add_parser('run', allow_abbrev=False)
    run_cmd.error = parser.error
    run_cmd.add_argument('--state', type=Path, required=True)
    run_cmd.add_argument('--once', action='store_true')
    opts = parser.parse_args()
    try:
        if opts.command == 'enroll':
            url = base_url(opts.url)
            if os.path.lexists(opts.state):
                raise AgentError('State file already exists; choose a different path.')
            if not opts.state.parent.is_dir():
                raise AgentError('Create the state directory before enrollment.')
            result = post(url, '/api/agent/enroll', {'token': read_token(opts.token_stdin), 'hostname': socket.gethostname()})
            store_state(opts.state, {'url': url, 'id': check_id(result.get('id')), 'token': check_token(result.get('token'))})
            print('Enrollment saved.')
        else:
            run(opts.state, opts.once)
    except AgentError as err:
        print(err, file=sys.stderr)
        return 1
    except (OSError, ValueError):
        print('Local state or agent I/O operation failed.', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == '__main__':
    sys.exit(main())
