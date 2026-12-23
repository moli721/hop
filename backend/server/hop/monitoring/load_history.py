"""Several of a machine's readings as one: what the load charts draw and the history keeps."""
from __future__ import annotations

from statistics import fmean

_JUMPY = ('cpu_percent', 'cpu_iowait_percent', 'cpu_steal_percent', 'rx_bytes_per_second', 'tx_bytes_per_second')
_BYTES = ('memory_used_bytes', 'root_disk_used_bytes')


def summarize(readings: list[dict]) -> dict:
    """The average of each value, and under `peak` the highest of those that jump about."""
    out, peak = dict(readings[-1]), {}
    for key in (*_JUMPY, *_BYTES, 'load_1'):
        values = [r[key] for r in readings if r.get(key) is not None]
        if values:
            out[key] = round(fmean(values), None if key in _BYTES else 3)
            if key in _JUMPY:
                peak[key] = max(values)
    out['peak'] = peak
    return out


def per_minute(points: list[dict]) -> list[dict]:
    """One sample a minute out of the readings kept in memory, oldest first."""
    minutes: dict[int, list[dict]] = {}
    for p in points:
        if p['metrics'] is not None:
            minutes.setdefault(p['seen_at'] // 60 * 60, []).append(p['metrics'])
    return [
        {'seen_at': at, 'metrics_at': at, 'management_probe_at': None,
         'metrics': summarize(readings), 'management_probe': None}
        for at, readings in minutes.items()
    ]
