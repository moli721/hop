"""The pages and scripts served from memory."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import NamedTuple

from hop.paths import ADMIN_DIR, ADMIN_SCRIPTS, FORWARDING_DIST, KEEP_FOCUS_SCRIPT, RESET_PASSWORD_COMMAND, STATIC_FILES

FORWARDING_SCRIPT = '/forwarding/forwarding.js'
_BUNDLE_KINDS = {
    '.css': 'text/css; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.svg': 'image/svg+xml',
    '.png': 'image/png', '.webp': 'image/webp', '.woff2': 'font/woff2',
}


class StaticFiles(NamedTuple):
    files: dict[str, bytes]
    versions: dict[str, str]  # of the admin's scripts and styles
    bundle: dict[str, tuple[bytes, str]]  # what the page builds named after its content, with its type


def _bundle(directory: Path, address: str) -> dict[str, tuple[bytes, str]]:
    return {
        f'{address}/{file.name}': (file.read_bytes(), _BUNDLE_KINDS.get(file.suffix, 'application/octet-stream'))
        for file in directory.glob('*') if file.is_file() and not file.is_symlink()
    }


def load_static_files(public_url: str, admin_url: str) -> StaticFiles:
    """Read every file once; everything is keyed by the address it is served at."""
    files = {url: file.read_bytes() for url, file in STATIC_FILES.items()}
    files['/admin.js'] = b'\n'.join(
        file.read_bytes() for file in (*(ADMIN_DIR / 'js' / f'{name}.js' for name in ADMIN_SCRIPTS), KEEP_FOCUS_SCRIPT))
    # Without a build of the forwarding pages everything else still works.
    bundle = _bundle(FORWARDING_DIST / 'assets', '/forwarding/assets')
    for url, name in ((FORWARDING_SCRIPT, 'forwarding.js'), ('/telegram', 'telegram.html')):
        if (FORWARDING_DIST / name).is_file():
            files[url] = (FORWARDING_DIST / name).read_bytes()
    # Browsers may keep the admin's scripts and styles for good; the page itself,
    # which is never cached, always names the current version.
    versions = {url: hashlib.sha256(files[url]).hexdigest()[:12]
                for url in ('/admin.js', '/admin.css', FORWARDING_SCRIPT) if url in files}
    admin = files['/admin'].replace(b'__HOP_RESET_CMD__', RESET_PASSWORD_COMMAND.encode())
    for url in ('/admin.js', '/admin.css'):
        admin = admin.replace(f'"{url}"'.encode(), f'"{url}?v={versions[url]}"'.encode())
    admin = admin.replace(b'__HOP_FORWARDING_JS__',
                          f'{FORWARDING_SCRIPT}?v={versions.get(FORWARDING_SCRIPT, "")}'.encode())

    site = os.environ.get('HOP_SERVE_PUBLIC_DIR', '').strip()
    if site and (Path(site) / 'index.html').is_file():
        files['/'] = (Path(site) / 'index.html').read_bytes()
        bundle.update(_bundle(Path(site) / 'assets', '/assets'))

    if admin_url != public_url:
        admin = admin.replace(b'data-public-front href="/"', f'data-public-front href="{public_url}/"'.encode())
        # A separate admin address stays private: the public page drops its way into the admin.
        files['/'] = files['/'].replace(b'data-live-admin href="/admin"', b'data-live-admin hidden')
    files['/admin'] = admin
    return StaticFiles(files, versions, bundle)
