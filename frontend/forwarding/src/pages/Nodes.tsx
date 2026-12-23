import { useEffect, useId, useState } from "react";
import {
  api,
  ApiError,
  type Node,
  type NodeAgent,
  type NodeInput,
  type NodeMetrics,
  type ProbeResult,
  ipv6DialAddress,
} from "../api";
import {
  Activity,
  ArrowDown,
  ArrowUp,
  ChevronDown,
  Cpu,
  Gauge,
  Hash,
  KeyRound,
  MemoryStick,
  Network,
  Pencil,
  Server,
  type LucideIcon,
} from "lucide-react";
import { CopyIconButton } from "../components/CopyButton";
import { Flag } from "../components/Flag";
import { MetricBar } from "../components/MetricBar";
import { MetricRing } from "../components/MetricRing";
import { formatBytes, formatRate, formatUptime, percentOf } from "../lib/format";
import { memCaveat } from "../lib/metrics";
import { NumberField } from "../components/NumberField";
import { Banner, Modal } from "../components/Modal";
import { ActionButton } from "../components/ActionButton";
import { Card } from "../components/Card";
import { EmptyState, NO_MACHINES } from "../components/EmptyState";
import { ListToolbar } from "../components/ListToolbar";
import { PageHeader } from "../components/PageHeader";
import { useLayoutView, ViewSwitch } from "../components/ViewSwitch";
import { Drawer } from "../components/Drawer";
import { ChoiceGroup, DrawerActions, FormBlock, SwitchField } from "../components/DrawerForm";
import { regionOf, toneOf } from "../lib/region";

function v6Title(n: Node): string {
  return n.ipv6_entry
    ? "手填的 IPv6 入口：服务商把这个地址转进本机的 IPv4，链路按 IPv4 监听"
    : "探测到的公网 IPv6 地址，可作为链路的 IPv6 入口";
}

// 和服务端判定 agent 掉线的窗口一致：超过它，SSH 采样就接手了。
const AGENT_FRESH_MS = 15_000;

function agentTag(m: NodeMetrics | undefined, agent: NodeAgent | undefined) {
  if (agent?.upgrade_error) {
    return <span className="tag warn" title={`自动升级失败：${agent.upgrade_error}`}>agent 待重装</span>;
  }
  if (m?.source !== "agent" || Date.now() - Date.parse(m.collected_at) > AGENT_FRESH_MS) return null;
  const version = agent?.version ? `agent ${agent.version}，` : "";
  return <span className="tag ok" title={`${version}数据每 3 秒推送`}>实时</span>;
}

function statusTag(n: Node) {
  const tone = n.status === "online" ? "ok" : n.status === "offline" ? "err" : "";
  const label = n.status === "online" ? "在线" : n.status === "offline" ? "离线" : "未知";
  return <span className={`pill ${tone}`}><i />{label}</span>;
}

function MachineBadge({ name }: { name: string }) {
  const code = regionOf(name);
  return (
    <span className={`machine-badge tone-${toneOf(code)}`} title={code ?? undefined} aria-hidden>
      {code ? <>{code}<Flag code={code} /></> : <Server size={17} />}
    </span>
  );
}

function SummaryFigure({ icon: Icon, tone, label, value, note }: { icon: LucideIcon; tone: string; label: string; value: string; note?: string }) {
  return (
    <div className={`tone-${tone}`}>
      <i><Icon size={16} /></i>
      <dt>{label}</dt>
      <dd>{value}{note && <small>{note}</small>}</dd>
    </div>
  );
}

function udpTag(n: Node) {
  if (n.skip_udp_probe) return <span className="tag">已跳过</span>;
  if (n.udp_capable === null) {
    return (
      <span className="tag" title="尚未测出结果，不等于不通">
        未知
      </span>
    );
  }
  return n.udp_capable ? <span className="tag ok">通</span> : <span className="tag err">不通</span>;
}

function systemCell(n: Node) {
  if (!n.arch) return <span className="tag warn">未探测</span>;
  return (
    <span className="muted">
      {n.os_id}/{n.arch} · {n.init_system} · realm {n.realm_version || "未装"}
    </span>
  );
}

function ratioText(used: number | null, total: number | null) {
  if (used === null || total === null) return <span className="muted">—</span>;
  return `${formatBytes(used)} / ${formatBytes(total)}`;
}

export function Nodes() {
  const detailsPrefix = useId();
  const [expandedDetails, setExpandedDetails] = useState<Record<number, boolean>>({});
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [nodes, setNodes] = useState<Node[]>([]);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [editing, setEditing] = useState<Node | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [probe, setProbe] = useState<{ node: string; result: ProbeResult } | null>(null);
  const [metrics, setMetrics] = useState<Record<string, NodeMetrics>>({});
  const [agents, setAgents] = useState<Record<string, NodeAgent>>({});
  const [view, chooseView] = useLayoutView("hop-forwarding-nodes-view", "list");

  const fail = (err: unknown) =>
    setError(err instanceof ApiError ? err.message : "请求失败");

  const viaName = (n: Node) =>
    n.via_node_id ? nodes.find((x) => x.id === n.via_node_id)?.name ?? n.via_node_id : "直连";

  function nodeActions(n: Node, iconOnly: boolean) {
    const probing = busyId === n.id;
    return (
      <div className="machine-actions">
        <ActionButton iconOnly={iconOnly} label={probing ? "探测中…" : "探测"} icon={Activity} className={probing ? "is-busy" : ""} disabled={probing} onClick={() => void runProbe(n)} />
        <ActionButton iconOnly={iconOnly} label="编辑" icon={Pencil} onClick={() => setEditing(n)} />
      </div>
    );
  }

  async function load() {
    const [list, snapshot, installed] = await Promise.all([api.listNodes(), api.metrics(), api.agents()]);
    setNodes(list ?? []);
    setMetrics(snapshot ?? {});
    setAgents(installed ?? {});
  }

  useEffect(() => {
    load().catch(fail);
  }, []);

  // 后台每 10 秒采一次资源并据此判定在线，有 agent 时 3 秒。取失败不弹横幅：一次
  // 轮询失败会把用户正在做的事盖掉，而屏幕上的旧数字仍然是对的。
  const pollEvery = Object.keys(agents).length > 0 ? 3000 : 10000;
  useEffect(() => {
    const timer = setInterval(() => void load().catch(() => {}), pollEvery);
    return () => clearInterval(timer);
  }, [pollEvery]);

  async function runProbe(node: Node) {
    setBusyId(node.id);
    setError("");
    setNotice("");
    try {
      const result = await api.probeNode(node.id);
      setProbe({ node: node.name, result });
      await load();
    } catch (err) {
      fail(err);
    } finally {
      setBusyId(null);
    }
  }

  const query = search.trim().toLowerCase();
  const searchedNodes = nodes.filter((node) => `${node.name} ${node.host} ${node.os_id} ${node.arch}`.toLowerCase().includes(query));
  const shownNodes = searchedNodes.filter((node) => statusFilter === "all" || node.status === statusFilter);
  const unknownCount = searchedNodes.filter((n) => n.status === "unknown").length;
  const shownCount = shownNodes.length;
  const totalCount = nodes.length;

  // 汇总只算量到了的机器：没读数的机器不是空闲，把它当 0 平均进去会把数字拉低。
  const readings = shownNodes.map((n) => metrics[n.id]).filter((m): m is NodeMetrics => !!m);
  const cpuReadings = readings.map((m) => m.cpu_percent).filter((v): v is number => v !== null);
  const memUsed = readings.reduce((sum, m) => sum + (m.mem_used ?? 0), 0);
  const memTotal = readings.reduce((sum, m) => sum + (m.mem_total ?? 0), 0);
  const netRate = readings.reduce((sum, m) => sum + (m.net_rx_rate ?? 0) + (m.net_tx_rate ?? 0), 0);
  const onlineCount = shownNodes.filter((n) => n.status === "online").length;

  return (
    <div className="management-page machines-management">
      <PageHeader
        title="机器"
        actions={nodes.length > 0 && <ViewSwitch view={view} onChange={chooseView} />}
      />

      {error && <Banner kind="err">{error}</Banner>}
      {notice && <Banner kind="ok">{notice}</Banner>}

      <ListToolbar
        search={search}
        onSearch={setSearch}
        searchLabel="搜索机器"
        placeholder="搜索机器名称、地址或系统…"
        filterLabel="筛选机器状态"
        filter={statusFilter}
        onFilter={setStatusFilter}
        filters={[
          { value: "all", label: "全部", count: searchedNodes.length },
          { value: "online", label: "在线", count: searchedNodes.filter((n) => n.status === "online").length, tone: "ok" },
          { value: "offline", label: "离线", count: searchedNodes.filter((n) => n.status === "offline").length, tone: "err" },
          ...(unknownCount > 0 || statusFilter === "unknown" ? [{ value: "unknown", label: "未知", count: unknownCount, tone: "warn" as const }] : []),
        ]}
      />
      {shownCount > 0 && (
        <dl className="stat-strip">
          <SummaryFigure icon={Server} tone="lime" label="在线" value={`${onlineCount}`} note={`/ ${shownCount} 台`} />
          <SummaryFigure icon={Cpu} tone="sky" label="平均 CPU" value={cpuReadings.length ? `${Math.round(cpuReadings.reduce((a, b) => a + b, 0) / cpuReadings.length)}%` : "—"} note={cpuReadings.length ? `${cpuReadings.length} 台有读数` : undefined} />
          <SummaryFigure icon={MemoryStick} tone="lilac" label="内存占用" value={memTotal ? formatBytes(memUsed) : "—"} note={memTotal ? `/ ${formatBytes(memTotal)}` : undefined} />
          <SummaryFigure icon={Gauge} tone="peach" label="实时网速 · 入 + 出" value={readings.length ? formatRate(netRate) : "—"} />
        </dl>
      )}
      {totalCount > 0 && shownCount === 0 && <Card><p className="muted">没有符合筛选条件的机器。</p></Card>}
      {totalCount === 0 ? (
        <Card>
          <EmptyState
            icon={<Server size={22} />}
            title={NO_MACHINES}
          />
        </Card>
      ) : view === "list" ? (
        // One floating row per machine; its connection details fold out
        // underneath, inside the same row.
        <div className="lane-list machine-lanes" role="list" aria-label="机器列表">
          <div className="lane-head" aria-hidden="true"><span>机器</span><span>状态</span><span>CPU</span><span>内存</span><span>磁盘</span><span>操作</span></div>
            {shownNodes.map((n) => {
              const m = metrics[n.id];
              const caveat = memCaveat(m);
              const sshAddress = `${n.ssh_user}@${n.host.includes(":") ? `[${n.host}]` : n.host}:${n.ssh_port}`;
              const ipv6 = ipv6DialAddress(n);
              return (
                <div role="listitem" key={n.id} className={`lane-row machine-lane tone-${toneOf(regionOf(n.name))}`} data-details-expanded={!!expandedDetails[n.id]}>
                  <div className="machine-resource-row">
                    <div className="machine-identity-cell">
                      <div className="machine-list-identity">
                        <MachineBadge name={n.name} />
                        <div><div className="machine-list-name"><strong>{n.name}</strong><button type="button" className="machine-detail-toggle" aria-expanded={!!expandedDetails[n.id]} aria-controls={`${detailsPrefix}-${n.id}`} aria-label={`${expandedDetails[n.id] ? "收起" : "展开"} ${n.name} 连接详情`} title="连接详情" onClick={() => setExpandedDetails((current) => ({ ...current, [n.id]: !current[n.id] }))}><ChevronDown size={15} /></button></div><div className="machine-list-system">{systemCell(n)}</div>{m?.container && <span className="tag" title={caveat ?? "运行在容器里"}>{m.container}</span>}</div>
                      </div>
                    </div>
                    <div className="machine-list-status">{statusTag(n)}{agentTag(m, agents[n.id])}</div>
                    <div className="machine-list-resource machine-list-cpu"><MetricBar label="CPU" percent={m?.cpu_percent ?? null} detail={m?.cores ? `${m.cores} 核` : undefined} caveat={caveat} /></div>
                    <div className="machine-list-resource machine-list-memory"><MetricBar label="内存" percent={percentOf(m?.mem_used ?? null, m?.mem_total ?? null)} detail={ratioText(m?.mem_used ?? null, m?.mem_total ?? null)} caveat={caveat} /></div>
                    <div className="machine-list-resource machine-list-disk"><MetricBar label="磁盘" percent={percentOf(m?.disk_used ?? null, m?.disk_total ?? null)} detail={ratioText(m?.disk_used ?? null, m?.disk_total ?? null)} /></div>
                    <div className="machine-list-actions">{nodeActions(n, true)}</div>
                  </div>
                  <div id={`${detailsPrefix}-${n.id}`} className="machine-address-row" hidden={!expandedDetails[n.id]}>
                    <div className="machine-addresses">
                      <span className="machine-address"><span className="machine-address-label">SSH</span><code>{sshAddress}</code><CopyIconButton text={sshAddress} title="复制 SSH 地址" /></span>
                      {ipv6 && <span className="machine-address" title={v6Title(n)}><span className="machine-address-label">IPv6</span><code>{ipv6}</code><CopyIconButton text={ipv6} title="复制 IPv6 地址" />{n.ipv6_entry && <span className="tag">映射</span>}</span>}
                    </div>
                    <div className="machine-address-meta"><span>端口池 <code>{n.port_start}–{n.port_end}</code></span><span>UDP {udpTag(n)}</span><span>跳板 <strong>{viaName(n)}</strong></span></div>
                  </div>
                </div>
              );
            })}
        </div>
      ) : (
        <div className={`node-grid${view === "compact" ? " dense" : ""}`}>
          {shownNodes.map((n, cardIndex) => {
            const m = metrics[n.id];
            const caveat = memCaveat(m);
            const sshAddress = `${n.ssh_user}@${n.host.includes(":") ? `[${n.host}]` : n.host}:${n.ssh_port}`;
            const ipv6 = ipv6DialAddress(n);
            return (
              <Card index={cardIndex} key={n.id} className={`machine-card tone-${toneOf(regionOf(n.name))}`}>
                <div className="machine-card-head">
                  <MachineBadge name={n.name} />
                  <div className="machine-card-title">
                    <h2>{n.name}</h2>
                    <div className="machine-card-system" title={[m?.cpu_model, m?.kernel].filter(Boolean).join(" · ") || undefined}>{systemCell(n)}</div>
                  </div>
                  <div className="machine-card-status">
                    {statusTag(n)}
                    {agentTag(m, agents[n.id])}
                    {m?.container && <span className="tag" title={caveat ?? "运行在容器里"}>{m.container}</span>}
                  </div>
                </div>

                <div className="machine-rings">
                  <MetricRing label="CPU" percent={m?.cpu_percent ?? null} detail={m?.cores ? `${m.cores} 核` : undefined} caveat={caveat} />
                  <MetricRing label="内存" percent={percentOf(m?.mem_used ?? null, m?.mem_total ?? null)} detail={ratioText(m?.mem_used ?? null, m?.mem_total ?? null)} caveat={caveat} />
                  <MetricRing label="磁盘" percent={percentOf(m?.disk_used ?? null, m?.disk_total ?? null)} detail={ratioText(m?.disk_used ?? null, m?.disk_total ?? null)} />
                  {m?.swap_total ? <MetricRing label="交换" percent={percentOf(m.swap_used, m.swap_total)} detail={ratioText(m.swap_used, m.swap_total)} /> : null}
                </div>

                <dl className="leader-rows">
                  <div><dt>网速</dt><dd>{m?.net_rx_rate !== null && m?.net_rx_rate !== undefined ? <><ArrowDown size={11} />{formatRate(m.net_rx_rate)} <ArrowUp size={11} />{formatRate(m.net_tx_rate ?? 0)}</> : "—"}</dd></div>
                  <div><dt>累计</dt><dd>{m?.net_rx_bytes !== null && m?.net_rx_bytes !== undefined ? `↓ ${formatBytes(m.net_rx_bytes)} ／ ↑ ${formatBytes(m.net_tx_bytes ?? 0)}` : "—"}</dd></div>
                  <div><dt>负载</dt><dd>{m?.load1 !== null && m?.load1 !== undefined ? `${m.load1.toFixed(2)} / ${m.load5?.toFixed(2) ?? "—"} / ${m.load15?.toFixed(2) ?? "—"}` : "—"}</dd></div>
                  <div><dt>开机</dt><dd>{m?.uptime_sec ? formatUptime(m.uptime_sec) : "—"}</dd></div>
                </dl>

                <div className="machine-chips">
                  <span className="machine-chip"><b>SSH</b><code>{sshAddress}</code><CopyIconButton text={sshAddress} title="复制 SSH 地址" /></span>
                  {ipv6 && <span className="machine-chip" title={v6Title(n)}><b>IPv6</b><code>{ipv6}</code>{n.ipv6_entry && <span className="tag">映射</span>}<CopyIconButton text={ipv6} title="复制 IPv6 地址" /></span>}
                  <span className="machine-chip"><b>端口池</b><code>{n.port_start}–{n.port_end}</code></span>
                  <span className="machine-chip"><b>UDP</b>{udpTag(n)}</span>
                  <span className="machine-chip"><b>跳板</b>{viaName(n)}</span>
                </div>

                {nodeActions(n, false)}
              </Card>
            );
          })}
        </div>
      )}

      {editing && (
        <NodeForm
          nodes={nodes}
          node={editing}
          onClose={() => setEditing(null)}
          onSaved={async () => {
            setEditing(null);
            setNotice(`机器 ${editing.name} 已更新`);
            await load().catch(fail);
          }}
        />
      )}

      {probe && (
        <Modal title={`探测结果 · ${probe.node}`} onClose={() => setProbe(null)}>
          <table>
            <tbody>
              <tr>
                <td className="muted">主机名</td>
                <td className="mono">{probe.result.facts.Hostname}</td>
              </tr>
              <tr>
                <td className="muted">系统 / 架构</td>
                <td className="mono">
                  {probe.result.facts.OSID} / {probe.result.facts.Arch}
                </td>
              </tr>
              <tr>
                <td className="muted">init</td>
                <td className="mono">{probe.result.facts.InitSystem}</td>
              </tr>
              <tr>
                <td className="muted">realm</td>
                <td className="mono">{probe.result.facts.RealmVersion || "未安装"}</td>
              </tr>
            </tbody>
          </table>

          <h2 style={{ marginTop: 18 }}>UDP 穿透</h2>
          {probe.result.udp?.Supported === true && (
            <Banner kind="ok">UDP 可穿透（探测方式：{probe.result.udp.Method}）</Banner>
          )}
          {probe.result.udp?.Supported === false && (
            <Banner kind="err">
              UDP 被丢弃，该节点不能承载 tcp+udp 链路。{probe.result.udp.Detail}
            </Banner>
          )}
          {(!probe.result.udp || probe.result.udp.Supported === null) && (
            <Banner kind="warn">
              UDP 能力未知，保留原值。
              {probe.result.udp ? `原因：${probe.result.udp.Detail}` : ""}
            </Banner>
          )}
        </Modal>
      )}
    </div>
  );
}

interface NodeFormProps {
  nodes: Node[];
  node: Node;
  onClose: () => void;
  onSaved: () => Promise<void>;
}

function NodeForm({ nodes, node, onClose, onSaved }: NodeFormProps) {
  const [form, setForm] = useState<NodeInput>({
    host: node.host,
    ssh_port: node.ssh_port,
    ssh_user: node.ssh_user,
    auth_type: node.auth_type,
    secret: "",
    via_node_id: node.via_node_id,
    port_start: node.port_start,
    port_end: node.port_end,
    skip_udp_probe: node.skip_udp_probe,
    ipv6_entry: node.ipv6_entry,
  });
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState("");

  const set = <K extends keyof NodeInput>(key: K, value: NodeInput[K]) =>
    setForm((f) => ({ ...f, [key]: value }));

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setFormError("");
    setBusy(true);
    try {
      await api.updateNode(node.id, form);
      await onSaved();
    } catch (err) {
      setFormError(err instanceof Error ? err.message : "请求失败");
      setBusy(false);
    }
  }

  return (
    <Drawer
      title={`编辑机器 · ${node.name}`}
      subtitle="面板通过 SSH 登录这台机器，下发并管理转发。"
      onClose={onClose}
    >
      {formError && <Banner kind="err">{formError}</Banner>}
      <form className="drawer-form" onSubmit={submit}>
        <FormBlock title="连接地址" icon={Server}>
          <div className="grid2 address-pair">
            <label>
              主机地址
              <input className="mono" value={form.host} onChange={(e) => set("host", e.target.value)} required />
            </label>
            <label>
              SSH 端口
              <NumberField
                value={form.ssh_port}
                onChange={(v) => set("ssh_port", v)}
                required
              />
            </label>
          </div>
        </FormBlock>

        <FormBlock title="登录凭据" icon={KeyRound} note="密码或私钥不回显，留空表示不修改。">
          <label>
            登录用户
            <input
              value={form.ssh_user}
              onChange={(e) => set("ssh_user", e.target.value)}
              required
            />
          </label>
          <ChoiceGroup
            label="认证方式"
            value={form.auth_type}
            options={[
              { value: "password", label: "密码" },
              { value: "key", label: "私钥" },
            ]}
            onChange={(v) => set("auth_type", v)}
          />
          <label>
            {form.auth_type === "key" ? "私钥内容（PEM）" : "密码"}
            <input
              type={form.auth_type === "key" ? "text" : "password"}
              value={form.secret}
              onChange={(e) => set("secret", e.target.value)}
              placeholder="留空表示不修改"
            />
          </label>
        </FormBlock>

        <FormBlock title="端口池" icon={Hash} note="自动分配池内空闲端口；NAT 机器仅填写实际映射端口。">
          <div className="grid2">
            <label>
              起始
              <NumberField
                value={form.port_start}
                onChange={(v) => set("port_start", v)}
                required
              />
            </label>
            <label>
              结束
              <NumberField
                value={form.port_end}
                onChange={(v) => set("port_end", v)}
                required
              />
            </label>
          </div>
        </FormBlock>

        <FormBlock title="网络" icon={Network}>
          <label>
            跳板节点
            <select
              value={form.via_node_id ?? ""}
              onChange={(e) => set("via_node_id", e.target.value ? Number(e.target.value) : null)}
            >
              <option value="">直连（无需跳板）</option>
              {nodes
                .filter((n) => n.id !== node.id)
                .map((n) => (
                  <option key={n.id} value={n.id}>
                    {n.name}
                  </option>
                ))}
            </select>
          </label>
          <p className="hint">仅内网机器需要跳板。</p>

          <label>
            IPv6 入口地址（选填）
            <input
              value={form.ipv6_entry}
              onChange={(e) => set("ipv6_entry", e.target.value)}
              placeholder={node.ipv6_address ? `已探测到 ${node.ipv6_address}，无需填写` : "例如 2400:c620:22:282::10"}
              className="mono"
            />
          </label>
          <p className="hint">仅填写服务商映射到本机 IPv4 的公网 IPv6 入口。原生 IPv6 留空。</p>

          <SwitchField
            label="跳过 UDP 检测"
            note="不使用 UDP 链路时可跳过。"
            checked={form.skip_udp_probe}
            onChange={(on) => set("skip_udp_probe", on)}
          />
        </FormBlock>

        <DrawerActions busy={busy} onCancel={onClose} />
      </form>
    </Drawer>
  );
}
