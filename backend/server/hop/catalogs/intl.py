"""Built-in public international latency target catalog (AWS 36 dual-stack regions, Websites, CDN, Telegram)."""
from __future__ import annotations

from hop.catalogs.targets import sync_targets
from hop.monitoring.observations import MAX_TARGETS, validate_target

CONTINENT_ORDER: tuple[str, ...] = (
    '亚洲',
    '北美',
    '欧洲',
    '大洋洲 · 中东 · 非洲 · 南美',
)

# 36 official AWS Regions verified reachable on both IPv4 & IPv6 via s3.dualstack.<region> (TCP 443).
# Tuple: (continent, country_code, city_cn, aws_region_code, host)
AWS_REGION_SPECS: tuple[tuple[str, str, str, str, str], ...] = (
    # 亚洲 (13)
    ('亚洲', 'HK', '香港', 'ap-east-1', 's3.dualstack.ap-east-1.amazonaws.com'),
    ('亚洲', 'TW', '台北', 'ap-east-2', 's3.dualstack.ap-east-2.amazonaws.com'),
    ('亚洲', 'JP', '东京', 'ap-northeast-1', 's3.dualstack.ap-northeast-1.amazonaws.com'),
    ('亚洲', 'JP', '大阪', 'ap-northeast-3', 's3.dualstack.ap-northeast-3.amazonaws.com'),
    ('亚洲', 'KR', '首尔', 'ap-northeast-2', 's3.dualstack.ap-northeast-2.amazonaws.com'),
    ('亚洲', 'CN', '北京', 'cn-north-1', 's3.dualstack.cn-north-1.amazonaws.com.cn'),
    ('亚洲', 'CN', '宁夏', 'cn-northwest-1', 's3.dualstack.cn-northwest-1.amazonaws.com.cn'),
    ('亚洲', 'SG', '新加坡', 'ap-southeast-1', 's3.dualstack.ap-southeast-1.amazonaws.com'),
    ('亚洲', 'MY', '吉隆坡', 'ap-southeast-5', 's3.dualstack.ap-southeast-5.amazonaws.com'),
    ('亚洲', 'TH', '曼谷', 'ap-southeast-7', 's3.dualstack.ap-southeast-7.amazonaws.com'),
    ('亚洲', 'ID', '雅加达', 'ap-southeast-3', 's3.dualstack.ap-southeast-3.amazonaws.com'),
    ('亚洲', 'IN', '孟买', 'ap-south-1', 's3.dualstack.ap-south-1.amazonaws.com'),
    ('亚洲', 'IN', '海得拉巴', 'ap-south-2', 's3.dualstack.ap-south-2.amazonaws.com'),
    # 北美 (7)
    ('北美', 'US', '旧金山', 'us-west-1', 's3.dualstack.us-west-1.amazonaws.com'),
    ('北美', 'US', '波特兰', 'us-west-2', 's3.dualstack.us-west-2.amazonaws.com'),
    ('北美', 'CA', '卡尔加里', 'ca-west-1', 's3.dualstack.ca-west-1.amazonaws.com'),
    ('北美', 'CA', '蒙特利尔', 'ca-central-1', 's3.dualstack.ca-central-1.amazonaws.com'),
    ('北美', 'US', '哥伦布', 'us-east-2', 's3.dualstack.us-east-2.amazonaws.com'),
    ('北美', 'US', '阿什本', 'us-east-1', 's3.dualstack.us-east-1.amazonaws.com'),
    ('北美', 'MX', '克雷塔罗', 'mx-central-1', 's3.dualstack.mx-central-1.amazonaws.com'),
    # 欧洲 (9)
    ('欧洲', 'GB', '伦敦', 'eu-west-2', 's3.dualstack.eu-west-2.amazonaws.com'),
    ('欧洲', 'IE', '都柏林', 'eu-west-1', 's3.dualstack.eu-west-1.amazonaws.com'),
    ('欧洲', 'FR', '巴黎', 'eu-west-3', 's3.dualstack.eu-west-3.amazonaws.com'),
    ('欧洲', 'DE', '法兰克福', 'eu-central-1', 's3.dualstack.eu-central-1.amazonaws.com'),
    ('欧洲', 'DE', '柏林', 'eusc-de-east-1', 's3.dualstack.eusc-de-east-1.amazonaws.eu'),
    ('欧洲', 'CH', '苏黎世', 'eu-central-2', 's3.dualstack.eu-central-2.amazonaws.com'),
    ('欧洲', 'IT', '米兰', 'eu-south-1', 's3.dualstack.eu-south-1.amazonaws.com'),
    ('欧洲', 'ES', '萨拉戈萨', 'eu-south-2', 's3.dualstack.eu-south-2.amazonaws.com'),
    ('欧洲', 'SE', '斯德哥尔摩', 'eu-north-1', 's3.dualstack.eu-north-1.amazonaws.com'),
    # 大洋洲 · 中东 · 非洲 · 南美 (7)
    ('大洋洲 · 中东 · 非洲 · 南美', 'AU', '悉尼', 'ap-southeast-2', 's3.dualstack.ap-southeast-2.amazonaws.com'),
    ('大洋洲 · 中东 · 非洲 · 南美', 'AU', '墨尔本', 'ap-southeast-4', 's3.dualstack.ap-southeast-4.amazonaws.com'),
    ('大洋洲 · 中东 · 非洲 · 南美', 'NZ', '奥克兰', 'ap-southeast-6', 's3.dualstack.ap-southeast-6.amazonaws.com'),
    ('大洋洲 · 中东 · 非洲 · 南美', 'IL', '特拉维夫', 'il-central-1', 's3.dualstack.il-central-1.amazonaws.com'),
    ('大洋洲 · 中东 · 非洲 · 南美', 'AE', '迪拜', 'me-central-1', 's3.dualstack.me-central-1.amazonaws.com'),
    ('大洋洲 · 中东 · 非洲 · 南美', 'ZA', '开普敦', 'af-south-1', 's3.dualstack.af-south-1.amazonaws.com'),
    ('大洋洲 · 中东 · 非洲 · 南美', 'BR', '圣保罗', 'sa-east-1', 's3.dualstack.sa-east-1.amazonaws.com'),
)

# Tuple: (group, sub_label, country_code, name, host, port)
OTHER_INTL_SPECS: tuple[tuple[str, str, str, str, str, int], ...] = (
    # 网站 (12)
    ('网站', '搜索 / AI', 'US', 'Google', 'www.google.com', 443),
    ('网站', '搜索 / AI', 'US', 'OpenAI', 'api.openai.com', 443),
    ('网站', '搜索 / AI', 'US', 'Claude', 'claude.ai', 443),
    ('网站', '开发与内容', 'US', 'GitHub', 'github.com', 443),
    ('网站', '开发与内容', 'US', 'Wikipedia', 'www.wikipedia.org', 443),
    ('网站', '开发与内容', 'US', 'Apple', 'www.apple.com', 443),
    ('网站', '流媒体与社交', 'US', 'YouTube', 'www.youtube.com', 443),
    ('网站', '流媒体与社交', 'US', 'Netflix', 'www.netflix.com', 443),
    ('网站', '流媒体与社交', 'SE', 'Spotify', 'open.spotify.com', 443),
    ('网站', '流媒体与社交', 'US', 'X', 'x.com', 443),
    ('网站', '流媒体与社交', 'US', 'Reddit', 'www.reddit.com', 443),
    ('网站', '流媒体与社交', 'US', 'Discord', 'discord.com', 443),
    # CDN (8)
    ('CDN', '全球边缘网络', 'US', 'Cloudflare', 'one.one.one.one', 443),
    ('CDN', '全球边缘网络', 'US', 'CloudFront', 'aws.amazon.com', 443),
    ('CDN', '全球边缘网络', 'US', 'Fastly', 'www.fastly.com', 443),
    ('CDN', '全球边缘网络', 'US', 'Akamai', 'www.akamai.com', 443),
    ('CDN', '全球边缘网络', 'US', 'Google CDN', 'dl.google.com', 443),
    ('CDN', '全球边缘网络', 'US', 'jsDelivr', 'cdn.jsdelivr.net', 443),
    ('CDN', '全球边缘网络', 'SI', 'BunnyCDN', 'bunny.net', 443),
    ('CDN', '全球边缘网络', 'LU', 'Gcore', 'gcore.com', 443),
    # Telegram 官方 5 大原生双栈数据中心
    ('Telegram', '官方数据中心', 'US', 'DC1 迈阿密', 'pluto.web.telegram.org', 443),
    ('Telegram', '官方数据中心', 'NL', 'DC2 阿姆斯特丹', 'venus.web.telegram.org', 443),
    ('Telegram', '官方数据中心', 'US', 'DC3 迈阿密', 'aurora.web.telegram.org', 443),
    ('Telegram', '官方数据中心', 'NL', 'DC4 阿姆斯特丹', 'vesta.web.telegram.org', 443),
    ('Telegram', '官方数据中心', 'SG', 'DC5 新加坡', 'flora.web.telegram.org', 443),
)

_META_BY_HOST = {
    **{host: (continent, cc, code) for continent, cc, _, code, host in AWS_REGION_SPECS},
    **{host: (label, cc, '') for _, label, cc, _, host, _ in OTHER_INTL_SPECS},
}


def intl_target_meta(host: str, region: str = '') -> dict[str, str]:
    """Return display metadata (continent, country ISO-2, AWS region code) for an international target."""
    continent, country, code = _META_BY_HOST.get(host.lower(), (region, '', ''))
    return {'continent': continent, 'country': country, 'region_code': code}


def builtin_intl_targets(groups: tuple[str, ...] | None = None) -> list[dict]:
    """Return validated built-in public international targets (AWS + Websites + CDN + Telegram)."""
    specs = [
        *(('AWS', continent, city, host, 443) for continent, _, city, _, host in AWS_REGION_SPECS),
        *((group, label, name, host, port) for group, label, _, name, host, port in OTHER_INTL_SPECS),
    ]
    return [
        validate_target({
            'name': name, 'category': 'intl', 'region': region, 'carrier': group, 'host': host, 'port': port,
        })
        for group, region, name, host, port in specs if not groups or group in groups
    ]


def sync_intl_targets(conn, targets: list[dict], *, now: int | None = None) -> dict[str, int]:
    """Idempotently upsert built-in international targets without overwriting unrelated user entries."""
    by_name: dict[tuple[str, str], dict] = {}
    by_host: dict[str, dict] = {}
    for row in conn.execute("SELECT * FROM observation_targets WHERE category='intl' ORDER BY id"):
        by_name.setdefault((row['carrier'], row['name']), row)
        by_host.setdefault(row['host'].lower(), row)
    return sync_targets(
        conn, targets,
        lambda t: by_name.get((t['carrier'], t['name'])) or by_host.get(t['host'].lower()),
        f'观测端点总数将超出上限 {MAX_TARGETS}，请先清理无用端点', now,
    )
