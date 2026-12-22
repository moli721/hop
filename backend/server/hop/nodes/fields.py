"""Checks and clean-up of what machines and forms send about a machine."""
from __future__ import annotations

import ipaddress
import json
import math

from hop.checks.bgp import public_address
from hop.errors import Problem


def _validate_agent_public_ip(raw, family: str, *, allow_loopback: bool = False) -> str | None:
    """Validate an agent-reported unicast IP for the requested family."""
    if raw is None or raw == '':
        return None
    if not isinstance(raw, str) or len(raw) > 64:
        raise Problem(400, f'public_ips.{family} 格式错误')
    raw = raw.strip()
    if not raw:
        return None
    want_ver = 4 if family == 'ipv4' else 6
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        raise Problem(400, f'public_ips.{family} 不是有效 IP 地址') from None
    if ip.version != want_ver:
        raise Problem(400, f'public_ips.{family} 地址族不匹配')
    if allow_loopback and ip.is_loopback:
        return str(ip)
    try:
        return str(public_address(str(ip)))
    except ValueError:
        raise Problem(400, f'public_ips.{family} 必须为公网单播地址') from None


def public_ips_value(body: dict, *, allow_loopback: bool = False) -> tuple[str | None, str | None, bool]:
    """Extract optional agent-reported public IPv4/IPv6 addresses from heartbeat."""
    raw = body.get('public_ips')
    if raw is None:
        return None, None, False
    if not isinstance(raw, dict):
        raise Problem(400, 'public_ips 格式错误')
    v4 = _validate_agent_public_ip(raw.get('ipv4'), 'ipv4', allow_loopback=allow_loopback)
    v6 = _validate_agent_public_ip(raw.get('ipv6'), 'ipv6', allow_loopback=allow_loopback)
    return v4, v6, True


def text(body, key, limit, required=False):
    value = body.get(key, '')
    if not isinstance(value,str) or len(value)>limit or any(ord(ch)<32 for ch in value):
        raise Problem(400, f'{key} 格式错误，最多 {limit} 字符')
    value = value.strip()
    if required and not value:
        raise Problem(400,f'{key} 必填')
    return value


def node_fields(body):
    return [text(body,k,length,required) for k,length,required in [('name',100,True),('provider',100,False),('location',100,False),('specs',180,False),('price',70,False),('group_name',80,False)]]


def hardware_summary(hw):
    parts=[]
    if hw.get('vcpu'): parts.append(f"{hw['vcpu']} vCPU")
    if hw.get('memory_bytes'): parts.append(f"{hw['memory_bytes']/2**30:.1f} GiB RAM")
    if hw.get('root_disk_bytes'): parts.append(f"{hw['root_disk_bytes']/2**30:.1f} GiB root")
    if hw.get('cpu_model'): parts.append(hw['cpu_model'])
    return ' · '.join(parts)


COUNTRY_GROUP_NAMES: dict[str, str] = {
    'US': '美国', 'JP': '日本', 'HK': '香港', 'TW': '台湾', 'SG': '新加坡', 'KR': '韩国',
    'GB': '英国', 'DE': '德国', 'FR': '法国', 'NL': '荷兰', 'CA': '加拿大', 'AU': '澳大利亚',
    'CN': '中国大陆', 'MO': '澳门', 'MY': '马来西亚', 'TH': '泰国', 'VN': '越南', 'ID': '印度尼西亚',
    'PH': '菲律宾', 'IN': '印度', 'RU': '俄罗斯', 'CH': '瑞士', 'IT': '意大利', 'ES': '西班牙',
    'SE': '瑞典', 'FI': '芬兰', 'NO': '挪威', 'DK': '丹麦', 'PL': '波兰', 'AT': '奥地利',
    'IE': '爱尔兰', 'LU': '卢森堡', 'BE': '比利时', 'CZ': '捷克', 'RO': '罗马尼亚', 'BG': '保加利亚',
    'TR': '土耳其', 'AE': '阿联酋', 'IL': '以色列', 'ZA': '南非', 'BR': '巴西', 'MX': '墨西哥',
    'AR': '阿根廷', 'CL': '智利', 'NZ': '新西兰', 'UA': '乌克兰', 'KZ': '哈萨克斯坦', 'PT': '葡萄牙',
    'GR': '希腊', 'HU': '匈牙利', 'SK': '斯洛伐克', 'LV': '拉脱维亚', 'LT': '立陶宛', 'EE': '爱沙尼亚',
    'IS': '冰岛', 'KH': '柬埔寨', 'PK': '巴基斯坦', 'BD': '孟加拉国', 'SA': '沙特阿拉伯', 'EG': '埃及',
}


def auto_group_from_geo(geo: dict | None, location: str = '') -> str:
    """Derive a country/region group name from redacted Agent geo metadata."""
    if isinstance(geo, dict):
        cc = (geo.get('country_code') or '').strip().upper()
        if cc in COUNTRY_GROUP_NAMES:
            return COUNTRY_GROUP_NAMES[cc]
        country = (geo.get('country') or '').strip()
        if country:
            return country[:80]
        if len(cc) == 2 and cc.isalpha():
            return cc
    loc = (location or '').strip().upper()
    if len(loc) == 2 and loc in COUNTRY_GROUP_NAMES:
        return COUNTRY_GROUP_NAMES[loc]
    return ''


def geo_summary(geo):
    if not isinstance(geo, dict): return ''
    cc = (geo.get('country_code') or '').strip().upper()
    city = (geo.get('city') or '').strip()
    if cc and city: return f'{cc} · {city}'
    return city or cc


def geo_value(body):
    g=body.get('geo')
    if g is None: return None
    if not isinstance(g,dict): raise Problem(400,'geo 格式错误')
    cc=text(g,'country_code',2).upper()
    if len(cc)!=2 or not cc.isalpha(): raise Problem(400,'geo.country_code 格式错误')
    lat=g.get('lat'); lon=g.get('lon')
    if type(lat) not in (int,float) or not math.isfinite(lat) or not -90<=lat<=90: raise Problem(400,'geo.lat 格式错误')
    if type(lon) not in (int,float) or not math.isfinite(lon) or not -180<=lon<=180: raise Problem(400,'geo.lon 格式错误')
    out={'country_code':cc,'country':text(g,'country',60),'region':text(g,'region',60),'city':text(g,'city',60),'lat':round(float(lat),4),'lon':round(float(lon),4)}
    return json.dumps(out,ensure_ascii=False)


def hardware_value(body):
    hw=body.get('hardware')
    if hw is None: return None
    if not isinstance(hw,dict): raise Problem(400,'hardware 格式错误')
    out={}
    for k,max_value in [('vcpu',65536),('memory_bytes',2**60),('root_disk_bytes',2**60)]:
        v=hw.get(k)
        if v is None: continue
        if type(v) is not int or not 1<=v<=max_value: raise Problem(400,f'{k} 格式错误')
        out[k]=v
    for k,limit in [('cpu_model',150),('arch',32)]:
        if hw.get(k) is not None:
            v=text(hw,k,limit)
            if v: out[k]=v
    return json.dumps(out,ensure_ascii=False) if out else None


def telemetry_data(row):
    return {k:json.loads(row[col]) if row[col] is not None else None for k,col in [('metrics','metrics_json'),('management_probe','management_probe_json')]}


def bounded_num(value, limit, integer=False):
    if value is None: return None
    if type(value) not in ((int,) if integer else (int,float)) or not 0<=value<=limit or (type(value) is float and not math.isfinite(value)):
        raise Problem(400,'观测数值无效')
    return value


def telemetry_value(body):
    m=body.get('metrics'); p=body.get('management_probe')
    if m is not None:
        if not isinstance(m,dict): raise Problem(400,'metrics 格式错误')
        size_keys=('memory_used_bytes','memory_total_bytes','root_disk_used_bytes','root_disk_total_bytes')
        m_out={k:bounded_num(m.get(k),2**60,True) for k in size_keys}
        m_out['cpu_percent']=bounded_num(m.get('cpu_percent'),100)
        for k in ('cpu_iowait_percent','cpu_steal_percent'):
            if k in m: m_out[k]=bounded_num(m.get(k),100)
        if 'load_1' in m:
            m_out['load_1']=bounded_num(m.get('load_1'),65536)
        for k in ('rx_bytes_per_second','tx_bytes_per_second'): m_out[k]=bounded_num(m.get(k),2**60)
        for used,total in zip(size_keys[::2],size_keys[1::2]):
            if m_out[used] is not None and (m_out[total] is None or m_out[used]>m_out[total]): raise Problem(400,'已用容量与总量不符')
        m=json.dumps(m_out,allow_nan=False)
    if p is not None:
        if not isinstance(p,dict): raise Problem(400,'management_probe 格式错误')
        p_out={}
        for k in ('ipv4','ipv6'):
            v=p.get(k)
            if not isinstance(v,dict) or v.get('status') not in ('ok','failed','unavailable'): raise Problem(400,'管理站连接状态无效')
            rtt=bounded_num(v.get('rtt_ms'),60000)
            if (v['status']=='ok') != (rtt is not None): raise Problem(400,'管理站连接延迟与状态不符')
            p_out[k]={'status':v['status'],'rtt_ms':rtt}
        p=json.dumps(p_out,allow_nan=False)
    return m,p
