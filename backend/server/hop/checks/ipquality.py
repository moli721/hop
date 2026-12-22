"""Allowlist decoder for Hop Agent and offline xykt/IPQuality JSON reports."""
import datetime as dt
import re

from hop.schema import read_setting, write_setting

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
    out = {}
    for key, limit in (('timezone', 60), ('as_domain', 80), ('rir', 24)):
        if value := label(ex.get(key), limit):
            out[key] = value
    if type(ex.get('anycast')) is bool:
        out['anycast'] = ex['anycast']
    reports = ex.get('total_reports')
    if type(reports) is int and 0 <= reports <= 1000000:
        out['total_reports'] = reports
    raw_hits = ex.get('blacklist_hits')
    hits = {}
    for item in raw_hits[:24] if isinstance(raw_hits, list) else ():
        name = label(obj(item).get('name'), 32)
        if name and type(item.get('listed')) is bool:
            hits.setdefault(name, item['listed'])
    if hits:
        out['blacklist_hits'] = [{'name': name, 'listed': listed} for name, listed in hits.items()]
    return out


def load_ipq_config(conn):
    """Load IP quality schedule and optional free API keys from app_settings."""
    raw = read_setting(conn, IPQ_SETTINGS_KEY)
    interval = raw.get('interval')
    if type(interval) is not int or (interval != 0 and not 3600 <= interval <= 604800):
        interval = DEFAULT_IPQ_INTERVAL
    keys = {k: obj(raw.get('keys')).get(k) for k in IPQ_API_KEY_NAMES}
    return {
        'enabled': bool(raw.get('enabled', True)),
        'interval': interval,
        'keys': {k: v.strip() if isinstance(v, str) and len(v.strip()) <= 160 else '' for k, v in keys.items()},
    }


def validate_and_merge_ipq_config(body, existing):
    """Validate admin IP quality settings update and preserve untouched keys."""
    interval = body.get('interval', existing['interval'])
    if type(interval) is not int or interval not in (0, 21600, 43200, 86400, 259200, 604800):
        raise ValueError('检测周期仅支持 6h / 12h / 24h / 3天 / 7天 / 手动')
    keys = dict(existing['keys'])
    cleared = body.get('clear_keys')
    for k in cleared if isinstance(cleared, list) else ():
        if k in IPQ_API_KEY_NAMES:
            keys[k] = ''
    for k, v in obj(body.get('keys')).items():
        if k not in IPQ_API_KEY_NAMES or v is None:
            continue
        if not isinstance(v, str):
            raise ValueError(f'{k} API Key 格式错误')
        v = v.strip()
        if len(v) > 160 or any(ord(c) < 33 or ord(c) > 126 for c in v):
            raise ValueError(f'{k} API Key 包含非法字符或过长')
        keys[k] = v or keys[k]
    return {'enabled': bool(body.get('enabled', existing['enabled'])), 'interval': interval, 'keys': keys}


def save_ipq_config(conn, cfg):
    write_setting(conn, IPQ_SETTINGS_KEY, cfg)


def mask_ipq_config(cfg):
    """Return admin-safe view of IP quality config with masked API keys."""
    masked = {}
    for k, val in cfg['keys'].items():
        preview = val[:4] + '****' + val[-4:] if len(val) >= 10 else '****'
        masked[k] = {'configured': bool(val), 'preview': preview if val else ''}
    return {**cfg, 'keys': masked}


def _normalize_geo_sources(geo_raw, factor_cc):
    """Normalize per-provider geolocation comparison entries."""
    out = {}
    for k in PROVIDERS:
        item = obj(geo_raw).get(k)
        if not isinstance(item, dict):
            item = {'country': item}
        cc = country(item.get('Country') or item.get('country'))
        city = label(item.get('City') or item.get('city'), 60)
        if not cc and not city:
            cc = obj(factor_cc).get(k)
        if cc or city:
            out[k] = {'country': cc, 'city': city}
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
    mail = obj(report.get('Mail'))
    factors = obj(report.get('Factor'))

    asn_raw = str(info.get('ASN', '')).upper().removeprefix('AS').strip()
    asn = int(asn_raw) if re.fullmatch(r'\d{1,10}', asn_raw) and 1 <= int(asn_raw) <= 4294967295 else None

    src_name = 'HopAgent' if head.get('Source') == 'HopAgent' else 'IPQuality'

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

    platforms = {k: label(obj(report.get('Platform')).get(k), 40) for k in PLATFORMS}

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
        'platform_regions': {k: region for k, region in platforms.items() if region},
        'geo_sources': geo_sources,
        'extra': _normalize_extra(report.get('Extra')),
        'mail': allowed(mail, MAIL, status),
        'dns_blacklist': allowed(
            obj(mail.get('DNSBlacklist')),
            ('Total', 'Clean', 'Marked', 'Blacklisted'),
            lambda v: v if type(v) is int and 0 <= v <= 100000 else None,
        ),
    }
