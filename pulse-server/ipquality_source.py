"""Allowlist decoder for Pulse Agent and offline xykt/IPQuality JSON reports."""
import datetime as dt
import json
import re

PROVIDERS = (
    'MaxMind',
    'IP2LOCATION',
    'IP2Location',
    'SCAMALYTICS',
    'Scamalytics',
    'ipapi',
    'ip-api',
    'AbuseIPDB',
    'IPQS',
    'DBIP',
    'IPinfo',
    'ipregistry',
    'IPregistry',
    'ipdata',
    'IPWHOIS',
    'ProxyCheck',
    'Cloudflare',
)
MEDIA = (
    'TikTok',
    'DisneyPlus',
    'Netflix',
    'Youtube',
    'YouTube',
    'AmazonPrimeVideo',
    'Reddit',
    'ChatGPT',
    'Claude',
    'Gemini',
    'GoogleSearch',
    'Spotify',
)
LOCAL_MEDIA_KEYS = (
    'CoupangPlay',
    'TVING',
    'Hulu',
    'Max',
    'ParamountPlus',
    'Peacock',
    'Abema',
    'DMM',
    'TVer',
    'NicoNico',
    'Viu',
    'MyTVSuper',
    'Bahamut',
    'KKTV',
    'meWATCH',
    'BBCiPlayer',
    'ITVX',
    'Bilibili',
    'DAZN',
    'Hotstar',
)
PLATFORMS = (
    'YouTube',
    'iQIYI',
    'Bing',
    'Apple',
    'GooglePlay',
    'Steam',
    'NetflixCDN',
)
MAIL = (
    'Port25',
    'Gmail',
    'Outlook',
    'Yahoo',
    'Apple',
    'QQ',
    'MailRU',
    'AOL',
    'GMX',
    'MailCOM',
    '163',
    'Sohu',
    'Sina',
)
FACTORS = ('Proxy', 'Tor', 'VPN', 'Server', 'Abuser', 'Robot', 'CountryCode')

_IPV4_RE = re.compile(r'\d{1,3}(?:\.\d{1,3}){3}')
_URL_RE = re.compile(r'https?://|://', re.I)
_SAFE_LABEL_RE = re.compile(r"^[\w .,&()+'’/\-·]+$")
IPQ_API_KEY_NAMES = ('abuseipdb', 'ip2location', 'ipapi_is')
DEFAULT_IPQ_INTERVAL = 604800
IPQ_SETTINGS_KEY = 'ipquality_config'


def obj(v):
    """Return v if it is a dict, otherwise an empty dict."""
    return v if isinstance(v, dict) else {}


def label(v, max_length=100):
    """Sanitize a short descriptive string while rejecting IP addresses and URLs."""
    if not isinstance(v, str):
        return None
    v = v.strip()
    if not v or len(v) > max_length or v.lower() in ('null', 'unknown', 'n/a', 'none'):
        return None
    if _IPV4_RE.search(v) or _URL_RE.search(v) or ':' in v:
        return None
    if not _SAFE_LABEL_RE.fullmatch(v):
        return None
    return v


def country(v):
    """Return normalized ISO-3166 alpha-2 country code or None."""
    return v.upper() if isinstance(v, str) and re.fullmatch('[A-Za-z]{2}', v.strip()) else None


def status(v):
    """Return strict boolean value or None."""
    return v if type(v) is bool else None


def score(v):
    """Normalize a numeric or percentage risk score."""
    if isinstance(v, str):
        s = v.strip()
        if not re.fullmatch(r'\d{1,3}(?:\.\d{1,6})?%?', s):
            return None
        unit = '%' if s.endswith('%') else None
        number = float(s.rstrip('%'))
    elif type(v) in (int, float) and 0 <= v <= 1000:
        number = v
        unit = None
    else:
        return None
    return {'value': number, 'unit': unit} if number <= 1000 else None


def _normalize_extra(extra_raw):
    """Normalize supplementary report metadata and named DNSBL hits."""
    ex = obj(extra_raw)
    if not ex:
        return {}
    out = {}
    tz = label(ex.get('timezone'), 60)
    if tz:
        out['timezone'] = tz
    dom = label(ex.get('as_domain'), 80)
    if dom:
        out['as_domain'] = dom
    rir = label(ex.get('rir'), 24)
    if rir:
        out['rir'] = rir
    if type(ex.get('anycast')) is bool:
        out['anycast'] = ex['anycast']
    tr = ex.get('total_reports')
    if type(tr) is int and 0 <= tr <= 1000000:
        out['total_reports'] = tr
    hits_raw = ex.get('blacklist_hits')
    if isinstance(hits_raw, list):
        hits = []
        seen = set()
        for item in hits_raw[:24]:
            if not isinstance(item, dict):
                continue
            name = label(item.get('name'), 32)
            listed = item.get('listed')
            if name and type(listed) is bool and name not in seen:
                seen.add(name)
                hits.append({'name': name, 'listed': listed})
        if hits:
            out['blacklist_hits'] = hits
    return out


def load_ipq_config(conn):
    """Load IP quality schedule and optional free API keys from app_settings."""
    default = {
        'enabled': True,
        'interval': DEFAULT_IPQ_INTERVAL,
        'keys': {k: '' for k in IPQ_API_KEY_NAMES},
    }
    row = conn.execute('SELECT value FROM app_settings WHERE key=?', (IPQ_SETTINGS_KEY,)).fetchone()
    if not row:
        return default
    try:
        raw = json.loads(row['value'])
    except ValueError:
        return default
    if not isinstance(raw, dict):
        return default
    interval = raw.get('interval', DEFAULT_IPQ_INTERVAL)
    if type(interval) is not int or (interval != 0 and not 3600 <= interval <= 604800):
        interval = DEFAULT_IPQ_INTERVAL
    keys_raw = raw.get('keys') if isinstance(raw.get('keys'), dict) else {}
    keys = {}
    for k in IPQ_API_KEY_NAMES:
        v = keys_raw.get(k, '')
        keys[k] = v.strip() if isinstance(v, str) and len(v.strip()) <= 160 else ''
    return {
        'enabled': bool(raw.get('enabled', True)),
        'interval': interval,
        'keys': keys,
    }


def validate_and_merge_ipq_config(body, existing):
    """Validate admin IP quality settings update and preserve untouched keys."""
    if not isinstance(body, dict):
        raise ValueError('配置载荷无效')
    interval = body.get('interval', existing.get('interval', DEFAULT_IPQ_INTERVAL))
    if type(interval) is not int or interval not in (0, 21600, 43200, 86400, 259200, 604800):
        raise ValueError('检测周期仅支持 6h / 12h / 24h / 3天 / 7天 / 手动')
    enabled = bool(body.get('enabled', existing.get('enabled', True)))
    keys = dict(existing.get('keys') or {k: '' for k in IPQ_API_KEY_NAMES})
    clear_list = body.get('clear_keys') if isinstance(body.get('clear_keys'), list) else []
    for k in clear_list:
        if k in IPQ_API_KEY_NAMES:
            keys[k] = ''
    incoming_keys = body.get('keys')
    if isinstance(incoming_keys, dict):
        for k in IPQ_API_KEY_NAMES:
            if k not in incoming_keys:
                continue
            v = incoming_keys[k]
            if v is None:
                continue
            if not isinstance(v, str):
                raise ValueError(f'{k} API Key 格式错误')
            s = v.strip()
            if not s:
                continue
            if len(s) > 160 or any(ord(c) < 33 or ord(c) > 126 for c in s):
                raise ValueError(f'{k} API Key 包含非法字符或过长')
            keys[k] = s
    return {'enabled': enabled, 'interval': interval, 'keys': keys}


def save_ipq_config(conn, cfg):
    """Persist IP quality configuration into app_settings."""
    conn.execute(
        'INSERT INTO app_settings(key, value) VALUES(?, ?) '
        'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
        (IPQ_SETTINGS_KEY, json.dumps(cfg, ensure_ascii=False, allow_nan=False)),
    )


def mask_ipq_config(cfg):
    """Return admin-safe view of IP quality config with masked API keys."""
    masked = {}
    for k in IPQ_API_KEY_NAMES:
        val = (cfg.get('keys') or {}).get(k, '')
        if not val:
            masked[k] = {'configured': False, 'preview': ''}
        else:
            prev = val[:4] + '****' + val[-4:] if len(val) >= 10 else '****'
            masked[k] = {'configured': True, 'preview': prev}
    return {
        'enabled': bool(cfg.get('enabled', True)),
        'interval': cfg.get('interval', DEFAULT_IPQ_INTERVAL),
        'keys': masked,
    }


def _normalize_geo_sources(geo_raw, factor_cc):
    """Normalize per-provider geolocation comparison entries."""
    out = {}
    if isinstance(geo_raw, dict):
        for k in PROVIDERS:
            if k not in geo_raw:
                continue
            item = geo_raw[k]
            if isinstance(item, dict):
                cc = country(item.get('Country') or item.get('country'))
                city = label(item.get('City') or item.get('city'), 60)
                if cc or city:
                    out[k] = {'country': cc, 'city': city}
            elif isinstance(item, str):
                cc = country(item)
                if cc:
                    out[k] = {'country': cc, 'city': None}
    if isinstance(factor_cc, dict):
        for k in PROVIDERS:
            if k in out or k not in factor_cc:
                continue
            cc = country(factor_cc.get(k))
            if cc:
                out[k] = {'country': cc, 'city': None}
    return out


def normalize_ipquality(report, family):
    """Validate and allowlist-normalize an IP quality JSON report."""
    if family not in ('ipv4', 'ipv6') or not isinstance(report, dict):
        raise ValueError('请选择 IPv4 或 IPv6 的单份报告')
    head = obj(report.get('Head'))
    info = obj(report.get('Info'))
    if not head or not info:
        raise ValueError('需要包含 Head 和 Info 的 IPQuality JSON')
    when = head.get('Time')
    try:
        if not isinstance(when, str) or len(when) > 64:
            raise ValueError()
        date = dt.datetime.fromisoformat(
            when.removesuffix(' UTC') + '+00:00'
            if when.endswith(' UTC')
            else when.replace('Z', '+00:00')
        )
        if date.tzinfo is None or not 2000 <= date.year <= 2100:
            raise ValueError()
        stamp = int(date.timestamp())
    except (ValueError, OverflowError, OSError):
        raise ValueError('报告时间需带明确时区') from None

    ip = head.get('IP')
    if isinstance(ip, str) and (
        (':' in ip and family != 'ipv6')
        or ('.' in ip and ':' not in ip and family != 'ipv4')
    ):
        raise ValueError('报告地址族与选择项不匹配')

    def allowed(source, names, fn):
        return {k: fn(source[k]) for k in names if k in source}

    typ = obj(report.get('Type'))
    media = obj(report.get('Media'))
    local_media_raw = obj(report.get('LocalMedia'))
    platform_raw = obj(report.get('Platform'))
    mail = obj(report.get('Mail'))
    factors = obj(report.get('Factor'))

    asn_raw = str(info.get('ASN', '')).upper().removeprefix('AS').strip()
    asn = int(asn_raw) if re.fullmatch(r'\d{1,10}', asn_raw) and 1 <= int(asn_raw) <= 4294967295 else None

    src_name = 'PulseAgent' if head.get('Source') == 'PulseAgent' else 'IPQuality'

    local_media = {}
    for k in LOCAL_MEDIA_KEYS:
        v = local_media_raw.get(k)
        if not isinstance(v, dict):
            continue
        st = label(v.get('Status'), 24)
        if not st:
            continue
        local_media[k] = {
            'name': label(v.get('Name'), 40) or k,
            'status': st,
            'country': country(v.get('Region')),
            'type': label(v.get('Type'), 32),
        }

    platform_regions = {}
    for k in PLATFORMS:
        val = label(platform_raw.get(k), 40)
        if val:
            platform_regions[k] = val

    factor_norm = {
        k: allowed(obj(factors.get(k)), PROVIDERS, country if k == 'CountryCode' else status)
        for k in FACTORS
        if k in factors
    }
    geo_sources = _normalize_geo_sources(report.get('Geo'), factor_norm.get('CountryCode'))

    return {
        'source': src_name,
        'family': family,
        'measured_at': stamp,
        'version': label(head.get('Version'), 40),
        'info': {
            'asn': asn,
            'organization': label(info.get('Organization')),
            'country': country(obj(info.get('Region')).get('Code')),
            'registered_country': country(obj(info.get('RegisteredRegion')).get('Code')),
            'city': label(obj(info.get('City')).get('Name')),
            'ip_type': label(info.get('Type')),
        },
        'scores': allowed(obj(report.get('Score')), PROVIDERS, score),
        'factors': factor_norm,
        'usage_types': allowed(obj(typ.get('Usage')), PROVIDERS, label),
        'company_types': allowed(obj(typ.get('Company')), PROVIDERS, label),
        'media': {
            k: {
                'status': label(v.get('Status'), 24),
                'country': country(v.get('Region')),
                'type': label(v.get('Type'), 32),
            }
            for k in MEDIA
            if isinstance((v := media.get(k)), dict)
        },
        'local_media': local_media,
        'platform_regions': platform_regions,
        'geo_sources': geo_sources,
        'extra': _normalize_extra(report.get('Extra')),
        'mail': allowed(mail, MAIL, status),
        'dns_blacklist': allowed(
            obj(mail.get('DNSBlacklist')),
            ('Total', 'Clean', 'Marked', 'Blacklisted'),
            lambda v: v if type(v) is int and 0 <= v <= 100000 else None,
        ),
    }


if __name__ == '__main__':
    import argparse
    import json

    parser = argparse.ArgumentParser()
    parser.add_argument('file')
    parser.add_argument('--family', choices=('ipv4', 'ipv6'), required=True)
    args = parser.parse_args()
    with open(args.file, 'rb') as f:
        buf = f.read(131073)
    if len(buf) > 131072:
        raise SystemExit('报告超过 128 KiB')
    print(json.dumps(normalize_ipquality(json.loads(buf), args.family), ensure_ascii=False, indent=2))
