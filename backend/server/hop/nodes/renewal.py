"""Expiry dates and automatic renewal."""
from __future__ import annotations

import calendar
import datetime
import re

from hop.errors import Problem


BEIJING_TZ = datetime.timezone(datetime.timedelta(hours=8))
AUTO_RENEW_GRACE_SECONDS = 86400
RENEW_CYCLE_MONTHS: dict[str, int] = {
    'monthly': 1,
    'quarterly': 3,
    'semiannual': 6,
    'annual': 12,
    'biennial': 24,
    'triennial': 36,
}


def validate_expires_at(value: object) -> str:
    """Validate optional node expiry date ('', 'permanent', or 'YYYY-MM-DD')."""
    if value is None:
        return ''
    if not isinstance(value, str):
        raise Problem(400, 'expires_at 格式错误')
    cleaned = value.strip()
    if not cleaned:
        return ''
    if cleaned.lower() == 'permanent':
        return 'permanent'
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', cleaned):
        raise Problem(400, '到期时间格式错误，需为 YYYY-MM-DD 或 permanent')
    try:
        parsed = datetime.date.fromisoformat(cleaned)
    except ValueError:
        raise Problem(400, '到期时间日期无效') from None
    return parsed.isoformat()


def validate_auto_renew(value: object) -> bool:
    """Validate optional auto_renew boolean flag."""
    if value is None:
        return False
    if type(value) is not bool:
        raise Problem(400, 'auto_renew 格式错误')
    return value


def validate_renew_cycle(value: object) -> str:
    """Validate optional renew_cycle value ('' for follow price, or explicit cycle key)."""
    if value is None:
        return ''
    if not isinstance(value, str):
        raise Problem(400, 'renew_cycle 格式错误')
    cleaned = value.strip().lower()
    if not cleaned or cleaned == 'auto':
        return ''
    if cleaned not in RENEW_CYCLE_MONTHS:
        raise Problem(400, 'renew_cycle 周期不支持')
    return cleaned


def expiry_fields(
    body: dict, expires_at: str = '', auto_renew: bool = False, renew_cycle: str = '',
) -> tuple[str, bool, str]:
    """Validate the expiry settings in `body`; what it leaves out keeps the given value."""
    if 'expires_at' in body:
        expires_at = validate_expires_at(body['expires_at'])
    if 'auto_renew' in body:
        auto_renew = validate_auto_renew(body['auto_renew'])
    if 'renew_cycle' in body:
        renew_cycle = validate_renew_cycle(body['renew_cycle'])
    # Only a machine with an expiry date can renew, and only a renewing one has a cycle.
    auto_renew = bool(auto_renew) and expires_at not in ('', 'permanent')
    return expires_at, auto_renew, renew_cycle if auto_renew else ''


def infer_price_months(price: str) -> int | None:
    """Infer billing period in months from a formatted price string, or None if absent."""
    text_val = (price or '').strip().lower()
    if not text_val or re.search(r'(?:^|[\s/])(?:免费|free|一次性|永久|买断|once|lifetime)(?:$|[\s/])', text_val):
        return None
    if re.search(r'(?:^|[\s/])(?:3\s*年|三年|3\s*yr|triennial)(?:$|\s)', text_val):
        return 36
    if re.search(r'(?:^|[\s/])(?:2\s*年|两年|二年|2\s*yr|biennial)(?:$|\s)', text_val):
        return 24
    if re.search(r'(?:^|[\s/])(?:半年|半年度|semiannual|half[\s-]?year)(?:$|\s)', text_val):
        return 6
    if re.search(r'(?:^|[\s/])(?:季|季度|每季|quarter|quarterly)(?:$|\s)', text_val):
        return 3
    if re.search(r'(?:^|[\s/])(?:年|每年|yr|year|annual|yearly)(?:$|\s)', text_val):
        return 12
    if re.search(r'(?:^|[\s/])(?:月|每月|mo|month|monthly)(?:$|\s)', text_val):
        return 1
    return None


def resolve_renew_months(renew_cycle: str, price: str) -> int:
    """Resolve effective renewal interval in months from explicit cycle or price text."""
    if renew_cycle in RENEW_CYCLE_MONTHS:
        return RENEW_CYCLE_MONTHS[renew_cycle]
    return infer_price_months(price) or 1


def add_months_date(base: datetime.date, months: int) -> datetime.date:
    """Add calendar months safely, clamping day-of-month to the target month's end."""
    total_months = (base.year * 12 + (base.month - 1)) + months
    year, month0 = divmod(total_months, 12)
    month = month0 + 1
    last_day = calendar.monthrange(year, month)[1]
    return datetime.date(year, month, min(base.day, last_day))


def compute_auto_renew_date(
    expires_at: str,
    auto_renew: bool | int,
    renew_cycle: str,
    price: str,
    now_ts: int,
) -> str | None:
    """Compute rolled-forward expiry date after expiry day + 24h grace if node stays online."""
    if not auto_renew or not expires_at or expires_at == 'permanent':
        return None
    try:
        base_date = datetime.date.fromisoformat(expires_at)
    except ValueError:
        return None
    bj_now = datetime.datetime.fromtimestamp(now_ts, BEIJING_TZ)
    expiry_end = datetime.datetime(
        base_date.year, base_date.month, base_date.day, tzinfo=BEIJING_TZ
    ) + datetime.timedelta(days=1)
    if bj_now < expiry_end + datetime.timedelta(seconds=AUTO_RENEW_GRACE_SECONDS):
        return None
    today_bj = bj_now.date()
    months = resolve_renew_months(renew_cycle or '', price or '')
    step = 1
    next_date = add_months_date(base_date, months)
    while next_date <= today_bj and step < 240:
        step += 1
        next_date = add_months_date(base_date, months * step)
    return next_date.isoformat()
