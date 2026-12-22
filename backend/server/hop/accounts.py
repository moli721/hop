"""The administrator account: passwords, tokens and login limits."""
from __future__ import annotations

import hashlib
import hmac
import math
import re
import secrets
import sqlite3
import time
from pathlib import Path

from hop.audit import audit
from hop.errors import Problem
from hop.failure_limit import FailureLimit
from hop.schema import ADMIN_SCHEMA, SCHEMA, ensure_audit_columns


TOKEN_RE = re.compile(r'[A-Za-z0-9_-]{43}\Z')
ADMIN_USER_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{2,31}\Z')
PW_UPPER = 'ABCDEFGHJKLMNPQRSTUVWXYZ'
PW_LOWER = 'abcdefghijkmnopqrstuvwxyz'
PW_DIGITS = '23456789'
PW_ALL = PW_UPPER + PW_LOWER + PW_DIGITS
LOGIN_RATE_MAX_ATTEMPTS = 10
LOGIN_GLOBAL_MAX_ATTEMPTS = 30
SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SESSION_SECONDS = 8*3600


def secret():
    return secrets.token_urlsafe(32)


def digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def generate_admin_password(length: int = 16) -> str:
    """Generate a high-entropy, visually unambiguous random password for admin login."""
    length = max(12, int(length))
    chars = (
        [secrets.choice(PW_UPPER) for _ in range(3)]
        + [secrets.choice(PW_LOWER) for _ in range(3)]
        + [secrets.choice(PW_DIGITS) for _ in range(3)]
        + [secrets.choice(PW_ALL) for _ in range(length - 9)]
    )
    secrets.SystemRandom().shuffle(chars)
    return ''.join(chars)


def hash_password(password: str) -> str:
    """Derive a salted scrypt password hash string."""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode('utf-8'),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )
    return f'scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${dk.hex()}'


def verify_password(password: str, stored: str) -> bool:
    """Constant-time verification of a password against a stored scrypt hash."""
    if not isinstance(password, str) or not isinstance(stored, str):
        return False
    parts = stored.split('$')
    if len(parts) != 6 or parts[0] != 'scrypt':
        return False
    try:
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = bytes.fromhex(parts[4])
        expected = bytes.fromhex(parts[5])
        if n <= 0 or r <= 0 or p <= 0 or not salt or not expected:
            return False
        actual = hashlib.scrypt(
            password.encode('utf-8'), salt=salt, n=n, r=r, p=p, dklen=len(expected)
        )
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


DUMMY_PASSWORD_HASH = hash_password('hop-dummy-password-timing-guard')


class LoginLimit(FailureLimit):
    ip_max = LOGIN_RATE_MAX_ATTEMPTS
    total_max = LOGIN_GLOBAL_MAX_ATTEMPTS
    alert_ip = 5
    alert_total = 12
    ip_refusal = '尝试次数过多，请 {} 秒后再试'
    total_refusal = '系统登录保护已触发，请 {} 秒后再试'
    action = 'login_failed'
    failure = '失败'
    event = 'admin_login_bruteforce'
    title = '⚠️ 管理后台连续登录失败告警'
    advice = '系统已自动启用限流防爆破保护。若非本人操作，请检查管理端口访问情况。'
    whole_seconds = staticmethod(math.floor)


def validate_admin_username(raw: object) -> str:
    """Validate and normalize an administrator username."""
    if not isinstance(raw, str):
        raise Problem(400, '账号格式错误')
    cleaned = raw.strip()
    if not ADMIN_USER_RE.fullmatch(cleaned):
        raise Problem(400, '账号须为 3-32 位字母、数字、点、下划线或横线，且以字母或数字开头')
    return cleaned


def validate_admin_password(raw: object, *, label: str = '新密码') -> str:
    """Validate an administrator password length and content."""
    if not isinstance(raw, str):
        raise Problem(400, f'{label}格式错误')
    if len(raw) < 8 or len(raw) > 128:
        raise Problem(400, f'{label}长度须为 8-128 位')
    if not raw.strip():
        raise Problem(400, f'{label}不能全为空格')
    return raw


def summarize_user_agent(ua: str) -> str:
    """Condense a raw HTTP User-Agent string into a concise browser/OS label."""
    s = (ua or '').strip()
    if not s:
        return '未知设备'
    low = s.lower()
    if 'curl/' in low or 'python-urllib' in low or 'python-requests' in low or 'httpx' in low:
        return '命令行 / API 客户端'
    browser = '浏览器'
    if 'edg/' in low or 'edga/' in low or 'edgios/' in low:
        browser = 'Edge'
    elif 'opr/' in low or 'opera' in low:
        browser = 'Opera'
    elif 'firefox/' in low or 'fxios/' in low:
        browser = 'Firefox'
    elif 'chrome/' in low or 'crios/' in low:
        browser = 'Chrome'
    elif 'safari/' in low:
        browser = 'Safari'
    os_name = ''
    if 'windows' in low:
        os_name = 'Windows'
    elif 'iphone' in low or 'ipad' in low or 'ios' in low:
        os_name = 'iOS'
    elif 'mac os x' in low or 'macintosh' in low:
        os_name = 'macOS'
    elif 'android' in low:
        os_name = 'Android'
    elif 'linux' in low:
        os_name = 'Linux'
    return f'{browser} · {os_name}' if os_name else browser


def ensure_admin_account(
    c: sqlite3.Connection,
    username: str = 'admin',
    password: str | None = None,
    *,
    must_change: bool | None = None,
) -> tuple[str, str | None]:
    """Ensure the singleton admin account exists; generate a random password on first setup."""
    existing = c.execute('SELECT username FROM admin_accounts WHERE id=1').fetchone()
    if existing:
        return existing['username'], None
    uname = validate_admin_username(username or 'admin')
    generated = password is None or password == ''
    plain = generate_admin_password(16) if generated else validate_admin_password(password, label='初始密码')
    flag = 1 if (must_change if must_change is not None else generated) else 0
    now = int(time.time())
    c.execute(
        'INSERT INTO admin_accounts(id,username,display_name,password_hash,must_change_password,created_at,updated_at) '
        'VALUES(1,?,?,?,?,?,?)',
        (uname, '管理员', hash_password(plain), flag, now, now),
    )
    return uname, plain


def reset_admin_password_in_db(
    db_path: Path,
    *,
    username: str | None = None,
    password: str | None = None,
    must_change: bool = False,
) -> tuple[str, str, bool]:
    """Reset (or initialize) the admin password directly in SQLite and revoke all sessions."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(db_path), timeout=15)
    c.row_factory = sqlite3.Row
    try:
        c.execute('PRAGMA journal_mode=WAL')
        c.executescript(SCHEMA + ADMIN_SCHEMA)
        c.execute('BEGIN IMMEDIATE')
        ensure_audit_columns(c)
        existing = c.execute('SELECT username FROM admin_accounts WHERE id=1').fetchone()
        plain = generate_admin_password(16) if (password is None or password == '') else validate_admin_password(password, label='密码')
        now = int(time.time())
        created = existing is None
        if existing is None:
            uname = validate_admin_username(username or 'admin')
            c.execute(
                'INSERT INTO admin_accounts(id,username,display_name,password_hash,must_change_password,created_at,updated_at) '
                'VALUES(1,?,?,?,?,?,?)',
                (uname, '管理员', hash_password(plain), 1 if must_change else 0, now, now),
            )
            audit(c, 'admin_init')
        else:
            uname = validate_admin_username(username) if username else existing['username']
            c.execute(
                'UPDATE admin_accounts SET username=?, password_hash=?, must_change_password=?, updated_at=? WHERE id=1',
                (uname, hash_password(plain), 1 if must_change else 0, now),
            )
            c.execute('DELETE FROM admin_sessions')
            audit(c, 'admin_password_reset_cli')
        c.commit()
        return uname, plain, created
    finally:
        c.close()
