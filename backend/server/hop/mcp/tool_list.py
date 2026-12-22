"""Every tool an assistant can see, with its description and arguments."""
from __future__ import annotations

from typing import Any


def _hints(*, read_only: bool = False, destructive: bool = False, open_world: bool = False) -> dict[str, bool]:
    return {
        'readOnlyHint': read_only, 'destructiveHint': destructive, 'idempotentHint': read_only, 'openWorldHint': open_world,
    }


READS = _hints(read_only=True)
CHANGES = _hints()
MAY_DELETE = _hints(destructive=True)
OPEN_WORLD = _hints(open_world=True)


def _tool(
    name: str, tier: str, hints: dict[str, bool], description: str, arguments: dict[str, Any], *, required: tuple[str, ...] = (),
) -> dict[str, Any]:
    """`tier` is the right a key needs: read, write or ssh. McpRuntime answers hop_x in its method _tool_x."""
    schema: dict[str, Any] = {'type': 'object'}
    if required:
        schema['required'] = list(required)
    schema |= {'properties': arguments, 'additionalProperties': False}
    return {'name': name, 'tier': tier, 'description': description, 'annotations': hints, 'inputSchema': schema}


def _argument(kind: str, description: str, **limits: Any) -> dict[str, Any]:
    given = {name: limit for name, limit in limits.items() if limit is not None}
    return {'type': kind, **given, 'description': description}


def _text(description: str, longest: int | None = None) -> dict[str, Any]:
    return _argument('string', description, maxLength=longest)


def _choice(description: str, options: list[str]) -> dict[str, Any]:
    return _argument('string', description, enum=options)


def _flag(description: str) -> dict[str, Any]:
    return _argument('boolean', description)


def _integer(description: str, least: int | None = None, most: int | None = None) -> dict[str, Any]:
    return _argument('integer', description, minimum=least, maximum=most)


def _number(description: str, least: int) -> dict[str, Any]:
    return _argument('number', description, minimum=least)


def _object(description: str) -> dict[str, Any]:
    return _argument('object', description)


def _list(description: str, kind: str, most: int) -> dict[str, Any]:
    return _argument('array', description, items={'type': kind}, maxItems=most)


def _ids(description: str, most: int) -> dict[str, Any]:
    return _argument('array', description, items={'type': 'integer', 'minimum': 1}, maxItems=most)


TOOLS = (
    _tool(
        'hop_cluster_overview', 'read', READS,
        '获取全集群机器健康总览、全局带宽/流量 KPI、配额告警状态及转发服务绑定清单（支持按分组、在线状态、关键词筛选）。',
        {
            'group': _text('按机器分组名称筛选（如 香港、日本）'),
            'status': _choice('按探针在线状态筛选，默认 all', ['all', 'online', 'offline', 'pending']),
            'published_only': _flag('是否仅返回前台已公开机器，默认 false'),
            'keyword': _text('按名称、服务商、地区、主机名或 IP 模糊搜索'),
            'include_forwarder': _flag('是否附带内置转发服务节点状态，默认 true'),
        },
    ),
    _tool(
        'hop_node_detail', 'read', READS,
        '查询单台机器的完整详情：硬件规格、系统负载、历史遥测曲线、流量计费配额、IP 质量/BGP/封锁/跑分摘要及转发绑定信息。',
        {
            'node_id': _integer('机器 ID（与 name 二选一）', 1),
            'name': _text('机器名称精确或唯一子串匹配（与 node_id 二选一）'),
            'history_hours': _integer('附带最近多少小时的 CPU/内存/带宽采样，默认 6', 1, 72),
        },
    ),
    _tool(
        'hop_latency_query', 'read', READS,
        '查询单机国内三网/国际/自定义探测的分时与晚高峰（20:00–01:00）延迟丢包统计、多机同省份横向对比或全网节点互测矩阵。',
        {
            'mode': _choice(
                '查询模式：single 单机明细、compare 多机同省对比、matrix 省份与节点互测矩阵，默认 single',
                ['single', 'compare', 'matrix'],
            ),
            'node_id': _integer('single 模式机器 ID', 1),
            'name': _text('single 模式机器名称'),
            'node_ids': _ids('compare 或 matrix 模式的目标机器 ID 列表', 16),
            'region': _text('国内省份名称筛选（如 广东、上海、北京、四川）'),
            'carrier': _choice('国内运营商筛选', ['电信', '联通', '移动', '教育网']),
            'range': _choice('统计时间窗口，默认 24h', ['1h', 'live', '4h', '6h', '24h', '7d', '30d']),
            'family': _choice('地址族，默认 ipv4', ['ipv4', 'ipv6']),
            'scope': _choice('single 模式探测范围，默认 cn', ['all', 'cn', 'intl', 'custom']),
            'include_points': _flag('是否返回原始时序采样点数组，默认 false（仅返回统计与晚高峰指标以节省上下文）'),
        },
    ),
    _tool(
        'hop_speed_route_query', 'read', READS,
        '查询单机国内三网单线程上下行测速结果、去程/回程路由线路识别（如 CN2 GIA / AS9929 / CMIN2）及历史路由跳变记录。',
        {
            'node_id': _integer('机器 ID', 1),
            'name': _text('机器名称'),
            'family': _choice('地址族，默认 all', ['all', 'ipv4', 'ipv6']),
            'include_speed': _flag('是否包含单线程测速，默认 true'),
            'include_routes': _flag('是否包含去回程路由，默认 true'),
            'include_hops': _flag('是否展开完整逐跳 ASN/RTT 列表，默认 false'),
            'region': _text('按省份过滤'),
            'carrier': _text('按运营商过滤（电信/联通/移动/教育网）'),
            'direction': _choice('路由方向：return 回程、outbound 去程，默认 all', ['all', 'return', 'outbound']),
            'changes_limit': _integer('返回最近路由变更条数，默认 20', 0, 100),
        },
    ),
    _tool(
        'hop_ip_health_query', 'read', READS,
        '查询单机或全集群 IP 健康状态：流媒体与 AI 服务（Netflix/Disney+/ChatGPT/Claude 等）解锁情况、欺诈风险分、BGP RPKI 状态及 6 级封锁检测。',
        {
            'node_id': _integer('机器 ID（不传则巡检全集群）', 1),
            'name': _text('机器名称（不传则巡检全集群）'),
            'family': _choice('地址族，默认 all', ['all', 'ipv4', 'ipv6']),
            'only_abnormal': _flag('全集群巡检模式下是否仅返回存在封锁或高风险异常的机器，默认 false'),
        },
    ),
    _tool(
        'hop_traffic_quota_report', 'read', READS,
        '生成永久每日流量账本报表、各机器计费周期流量配额消耗排行、即将到期续费提醒及全集群折算月均成本（CNY）。',
        {
            'days': _integer('统计最近天数，默认 30', 7, 365),
            'node_id': _integer('可选单台机器 ID 筛选每日明细', 1),
            'expiring_within_days': _integer('筛选多少天内即将到期的机器，默认 30', 1, 365),
        },
    ),
    _tool(
        'hop_recommend_nodes', 'read', READS,
        '基于实时三网/晚高峰延迟、丢包率、精品回程线路、单线程测速、流媒体/AI 解锁、封锁状态与剩余流量智能评分并推荐最优机器。',
        {
            'scenario': _choice(
                '选机场景：cn_relay 国内直连/落地、streaming_ai 流媒体与 AI 解锁、transit_entry 转发中转入口、cost_effective 高性价比，默认 cn_relay',
                ['cn_relay', 'streaming_ai', 'transit_entry', 'cost_effective'],
            ),
            'target_province': _text('目标国内省份（如 广东、上海、四川）'),
            'carrier': _choice('目标运营商', ['电信', '联通', '移动', '教育网']),
            'family': _choice('地址族，默认 ipv4', ['ipv4', 'ipv6']),
            'require_unlock': _list('必须支持解锁的流媒体或 AI 名称关键词列表（如 ["Netflix", "ChatGPT"]）', 'string', 16),
            'min_remaining_gb': _number('最低剩余配额流量（GiB）', 0),
            'require_forwarder_ready': _flag('是否仅推荐已接入且在线的转发服务机器，默认 false'),
            'top_k': _integer('返回前 K 台推荐，默认 5', 1, 20),
        },
    ),
    _tool(
        'hop_forwarder_routes_query', 'read', READS,
        '查询内置转发服务的所有单跳/多跳 Realm 转发链路、各跳端口运行状态、链路流量消耗、在线活跃客户端及异步编排器状态。',
        {
            'route_id': _integer('可选指定单条转发链路 ID', 1),
            'keyword': _text('按链路名称、目标地址或跳点机器名搜索'),
            'enabled_only': _flag('是否仅返回启用中的链路，默认 false'),
            'include_traffic': _flag('是否附带链路累计流量，默认 true'),
            'include_online_ips': _flag('是否附带当前在线客户端 IP 统计，默认 false'),
        },
    ),
    _tool(
        'hop_forwarder_singbox_query', 'read', READS,
        '查询受控机器上的 sing-box 代理节点（VLESS-Reality/Hysteria2/SS2022/AnyTLS/TUIC 等）、流量配额、分享链接及扫描外部实例。',
        {
            'user_id': _integer('可选指定单个代理节点 ID', 1),
            'node_id': _integer('按探针机器 ID 过滤', 1),
            'forwarder_node_id': _integer('按转发服务节点 ID 过滤', 1),
            'include_export': _flag('是否导出节点连接 URI 与客户端配置（自动剥离二维码图片），默认 false'),
            'address_family': _choice('导出链接使用的入口地址族，默认 ipv4', ['ipv4', 'ipv6']),
            'scan_unmanaged': _flag('是否扫描指定机器上未纳管的外部 sing-box 实例，默认 false'),
        },
    ),
    _tool(
        'hop_forwarder_subscriptions_query', 'read', READS,
        '查询客户端聚合订阅列表、公开订阅分享短链（/sub/<token>）、可编排候选代理节点池及 Clash/Sing-box/Base64 配置预览。',
        {
            'subscription_id': _integer('可选指定单个订阅 ID', 1),
            'include_links': _flag('是否获取公开订阅短链 URL，默认 true'),
            'include_candidates': _flag('是否返回全部可编排候选代理节点，默认 false'),
            'preview_format': _choice('可选预览订阅渲染内容格式，默认 none', ['none', 'clash', 'base64', 'shadowrocket', 'loon', 'qx']),
        },
    ),
    _tool(
        'hop_audit_alerts_query', 'read', READS,
        '查询管理后台安全与运维审计日志、告警通知投递历史、待执行定时检测任务，以及转发服务操作与流量审计记录。',
        {
            'include_audit': _flag('包含探针后台审计日志，默认 true'),
            'include_alerts': _flag('包含告警通知投递记录，默认 true'),
            'include_scheduled_tasks': _flag('包含定时检测预约任务，默认 true'),
            'include_forwarder_audit': _flag('包含转发服务审计日志，默认 false'),
            'include_traffic_audit': _flag('包含转发连接审计明细，默认 false'),
            'action_filter': _text('按审计动作名或前缀筛选（如 mcp_）'),
            'node_id': _integer('按机器 ID 过滤', 1),
            'limit': _integer('返回条数上限，默认 50', 1, 200),
        },
    ),
    _tool(
        'hop_node_manage', 'write', MAY_DELETE,
        '管理探针机器档案：新增机器、修改元数据/到期自动续费/检测模块与高频探测配置、上下架展示、批量分组、远程升级 Agent 或删除机器。',
        {
            'action': _choice('操作类型', ['create', 'update', 'set_published', 'batch_group', 'upgrade_agent', 'delete']),
            'node_id': _integer('单台目标机器 ID', 1),
            'node_ids': _ids('批量操作目标机器 ID 列表', 500),
            'name': _text('机器名称', 100),
            'provider': _text('服务商名称', 100),
            'location': _text('展示地区', 100),
            'specs': _text('硬件规格备注', 180),
            'price': _text('价格与计费周期文本（如 $4.99/月、¥199/年）', 70),
            'group_name': _text('自定义分组名称（空串恢复按地区自动归组）', 80),
            'expires_at': _text('到期日期 YYYY-MM-DD、permanent 或空串'),
            'auto_renew': _flag('是否开启到期自动续期顺延'),
            'renew_cycle': _text('续费周期：auto / monthly / quarterly / semiannual / annual / biennial / triennial'),
            'published': _flag('set_published 时的目标公开状态'),
            'tests_config': _object('单机探针检测开关配置（ipquality IP 质量、bgp BGP/RPKI、block 封锁检测、benchmark 性能跑分；延迟、测速与去回程路由追踪统一由延迟任务与质量检测配置）'),
            'also_delete_forwarder': _flag('删除机器时是否同步从转发服务移除，默认 true'),
            'force_forwarder': _flag('远端不可达时是否强制移除转发节点，默认 false'),
            'confirm': _flag('action=delete 时必须显式传 true 确认删除'),
        },
        required=('action',),
    ),
    _tool(
        'hop_traffic_calibrate', 'write', CHANGES,
        '设置或校准单机流量配额与计费策略：调整月流量限额（GiB）、单双向计费模式、月度重置日、预警阈值、校准当前已用流量或立即重置周期。',
        {
            'node_id': _integer('机器 ID（与 name 二选一）', 1),
            'name': _text('机器名称（与 node_id 二选一）'),
            'limit_gb': _number('周期流量限额（GiB），0 表示关闭限额', 0),
            'limit_bytes': _integer('精确字节数限额（可选替代 limit_gb）', 0),
            'mode': _choice('计费口径：sum 上下行总和、max 双向取大值、out 仅出站上行', ['sum', 'max', 'out']),
            'reset_mode': _choice('重置方式：auto 跟随到期日、day 指定每月固定日、never 不自动重置', ['auto', 'day', 'never']),
            'reset_day': _integer('每月固定重置日（1–31）', 1, 31),
            'warn_pct': _integer('告警阈值百分比（如 85）', 1, 100),
            'set_used_gb': _number('将当前周期已用流量精准校准为指定 GiB', 0),
            'reset_cycle_now': _flag('立即清零当前周期已用流量并解除超额停测保护'),
        },
    ),
    _tool(
        'hop_probe_trigger', 'write', CHANGES,
        '即时触发单机或批量检测（测速/路由追踪/IP 质量/BGP/封锁/性能基准）、发起节点间实时互测、预约定时检测任务或增删改自定义 TCP/ICMP 监测目标。',
        {
            'action': _choice(
                '探测编排动作',
                ['trigger_now', 'peer_probe', 'schedule', 'cancel_schedule', 'create_custom_target', 'update_custom_target', 'delete_custom_target'],
            ),
            'kind': _choice('trigger_now 或 schedule 时的检测类型', ['speedtest', 'route', 'ipquality', 'bgp', 'block', 'benchmark']),
            'node_ids': _ids('目标机器 ID 列表', 256),
            'include_geekbench': _flag('触发 benchmark 时是否包含 Geekbench，默认 false'),
            'route_options': _object('路由追踪可选范围过滤：{"regions":["广东"],"carriers":["电信"],"protocols":["tcp"]}'),
            'run_at': _integer('schedule 预约执行的 Unix 秒级时间戳'),
            'task_id': _integer('cancel_schedule 要取消的预约任务 ID', 1),
            'pairs': _list('peer_probe 互测机器对列表，每项形如 {"src_id":1,"dst_id":2,"family":"ipv4"}', 'object', 8),
            'force': _flag('peer_probe 是否跳过短期缓存强制重测'),
            'target_id': _integer('更新或删除自定义探测目标的 ID', 1),
            'target_config': _object('自定义探测目标配置：{"name":"广州电信","protocol":"tcp","target":"example.com:443","interval_sec":60,"node_ids":[1,2]}'),
        },
        required=('action',),
    ),
    _tool(
        'hop_forwarder_route_manage', 'write', MAY_DELETE,
        '编排单跳或多跳级联 Realm 转发链路：创建/修改链路并自动串行下发远端、启停、手动重下发、末跳抓包验证或毫秒级异步秒删（支持直接传探针 monitor_node_ids）。',
        {
            'action': _choice('转发链路编排动作', ['create', 'update', 'start', 'stop', 'apply', 'verify', 'delete']),
            'route_id': _integer('目标链路 ID（除 create 外必填）', 1),
            'name': _text('转发链路名称', 100),
            'monitor_node_ids': _ids('按顺序排列的探针机器 ID 列表 [入口, 中转..., 出口]（自动映射为转发节点 ID）', 16),
            'forwarder_node_ids': _ids('按顺序排列的转发服务节点 ID 列表（与 monitor_node_ids 二选一）', 16),
            'target': _text('最终落地目标地址 host:port 或 [ipv6]:port', 256),
            'protocol': _choice('转发协议，默认 tcp+udp', ['tcp+udp', 'tcp']),
            'entry_port': _integer('入口监听端口（0 或不传表示从机器端口池自动分配）', 0, 65535),
            'listen_ipv6': _flag('入口是否启用 IPv6 监听，默认 false'),
            'enabled': _flag('是否启用链路，默认 true'),
            'quota_gb': _number('可选月流量配额（GiB）', 0),
            'quota_bytes': _integer('可选精确字节配额', 0),
            'quota_reset_day': _integer('流量配额每月重置日（1–28）', 1, 28),
            'wait_apply': _flag('create/update 后是否等待远端自动下发完成并返回真实生效状态（最长 30 秒），默认 true'),
            'confirm': _flag('action=delete 时必须显式传 true 确认删除'),
        },
        required=('action',),
    ),
    _tool(
        'hop_forwarder_singbox_manage', 'write', MAY_DELETE,
        '在受控节点上部署与管理 sing-box 代理实例（VLESS-Reality/Hysteria2/SS2022/AnyTLS/TUIC/Trojan 等）：创建、限速/配额更新、换端口、启停、流量加包、重置流量或卸载。',
        {
            'action': _choice(
                '代理节点管理动作',
                ['create', 'update', 'change_port', 'start', 'stop', 'top_up', 'reset_traffic', 'set_expiry', 'delete'],
            ),
            'user_id': _integer('代理节点 ID（除 create 外必填）', 1),
            'node_id': _integer('create 时指定探针机器 ID', 1),
            'forwarder_node_id': _integer('create 时指定转发服务节点 ID', 1),
            'name': _text('代理节点名称', 100),
            'protocol': _choice('create 时的代理协议', ['vless-reality', 'hysteria2', 'ss2022', 'anytls', 'tuic', 'trojan', 'vmess', 'vless-tls']),
            'port': _integer('监听端口（create 传 0 自动分配）', 0, 65535),
            'cipher': _text('ss2022 可选加密套件'),
            'quota_gb': _number('流量配额或加包大小（GiB）', 0),
            'quota_bytes': _integer('精确字节配额或加包字节数', 0),
            'period_days': _integer('流量重置周期天数', 1, 3650),
            'access_days': _integer('create 时有效天数（0 不过期）', 0, 3650),
            'expires_at': _text('RFC3339 到期时间字符串'),
            'upload_limit_mbps': _integer('上行限速 Mbps（0 不限速）', 0),
            'download_limit_mbps': _integer('下行限速 Mbps（0 不限速）', 0),
            'enabled': _flag('update 时是否启用'),
            'confirm': _flag('action=delete 时必须显式传 true 确认删除'),
        },
        required=('action',),
    ),
    _tool(
        'hop_forwarder_subscription_manage', 'write', MAY_DELETE,
        '创建、更新、重置短链令牌或删除客户端聚合订阅组（支持一键生成 Clash / Sing-box / Surge / Shadowrocket 通用 /sub/<token> 订阅地址）。',
        {
            'action': _choice('订阅管理动作', ['create', 'update', 'reset_token', 'delete']),
            'subscription_id': _integer('目标订阅 ID（除 create 外必填）', 1),
            'name': _text('订阅名称', 100),
            'user_ids': _ids('包含的 sing-box 代理节点 user_id 列表', 100),
            'info_nodes': _flag('是否在订阅顶部生成剩余流量/到期信息提示节点'),
            'confirm': _flag('action=delete 时必须显式传 true 确认删除'),
        },
        required=('action',),
    ),
    _tool(
        'hop_ssh_exec', 'ssh', OPEN_WORLD,
        '在受控节点上执行非交互式 SSH 诊断或运维命令（如 systemctl status、journalctl、ss、ip、mtr、curl、docker ps 等）。受独立「允许节点 SSH」开关、高危毁灭性命令护栏与全量审计日志保护。',
        {
            'node_id': _integer('探针机器 ID（与 forwarder_node_id / node_name 三选一）', 1),
            'forwarder_node_id': _integer('转发服务节点 ID', 1),
            'node_name': _text('机器名称精确或子串匹配'),
            'command': _text('要执行的非交互式 Shell 命令', 16384),
            'timeout_sec': _integer('命令超时秒数（3–120），默认 30', 3, 120),
            'max_output_bytes': _integer('最大捕获输出字节数，默认 65536', 1024, 262144),
        },
        required=('command',),
    ),
)
