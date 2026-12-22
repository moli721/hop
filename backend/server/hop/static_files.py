"""The pages and scripts served from memory."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import NamedTuple

from hop.paths import ADMIN_DIR, ADMIN_SCRIPTS, RESET_PASSWORD_COMMAND, STATIC_FILES


class StaticFiles(NamedTuple):
    files: dict[str, bytes]
    versions: dict[str, str]  # of the admin's script and styles
    bundle: dict[str, tuple[bytes, str]]  # the public site's scripts and styles, with their type


def load_static_files(public_url: str, admin_url: str) -> StaticFiles:
    """Read every file once; everything is keyed by the address it is served at."""
    files = {url: file.read_bytes() for url, file in STATIC_FILES.items()}
    files['/admin.js'] = b'\n'.join((ADMIN_DIR / 'js' / f'{name}.js').read_bytes() for name in ADMIN_SCRIPTS)
    # Browsers may keep the admin's script and styles for good; the page itself,
    # which is never cached, always names the current version.
    versions = {url: hashlib.sha256(files[url]).hexdigest()[:12] for url in ('/admin.js', '/admin.css')}
    admin = files['/admin'].replace(b'__HOP_RESET_CMD__', RESET_PASSWORD_COMMAND.encode())
    for url, version in versions.items():
        admin = admin.replace(f'"{url}"'.encode(), f'"{url}?v={version}"'.encode())

    bundle: dict[str, tuple[bytes, str]] = {}
    site = os.environ.get('HOP_SERVE_PUBLIC_DIR', '').strip()
    if site and (Path(site) / 'index.html').is_file():
        files['/'] = (Path(site) / 'index.html').read_bytes()
        kinds = {'.css': 'text/css', '.js': 'text/javascript'}
        for file in (Path(site) / 'assets').glob('*'):
            if file.is_file() and not file.is_symlink():
                bundle[f'/assets/{file.name}'] = (file.read_bytes(), kinds.get(file.suffix, 'application/octet-stream'))

    if admin_url != public_url:
        admin = admin.replace(b'data-public-front href="/"', f'data-public-front href="{public_url}/"'.encode())
        # A separate admin address stays private: the public page drops its way into the admin.
        files['/'] = files['/'].replace(b'data-live-admin href="/admin"', b'data-live-admin hidden')
    files['/admin'] = admin
    return StaticFiles(files, versions, bundle)
