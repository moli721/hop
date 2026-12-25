import { useState } from "react";
import { ChevronDown, Plus, Settings2 } from "lucide-react";
import type { Node, SingBoxCipher, SingBoxProtocol, SingBoxUserInput } from "../api";
import { DateField } from "../components/DateField";
import { Flag } from "../components/Flag";
import { Banner, Modal } from "../components/Modal";
import { useNodeTask } from "../components/NodeTask";
import { defaultFamily, NodeAddressFields } from "../components/NodeAddressFields";
import { regionOf } from "../lib/region";

export interface ProtocolMeta {
  id: SingBoxProtocol;
  label: string;
  note: string;
}

export const PROTOCOLS: ProtocolMeta[] = [
  { id: "vless-reality", label: "VLESS + Reality", note: "借大站 TLS 握手，最常用" },
  { id: "hysteria2", label: "Hysteria2", note: "QUIC，弱网抗丢包" },
  { id: "ss2022", label: "SS2022", note: "轻量，无需证书" },
  { id: "anytls", label: "AnyTLS", note: "TLS 伪装，抗识别" },
  { id: "tuic", label: "TUIC", note: "QUIC，低延迟" },
  { id: "trojan", label: "Trojan", note: "TLS，客户端兼容好" },
  { id: "vmess", label: "VMess", note: "老牌，客户端最全" },
  { id: "vless-tls", label: "VLESS + TLS", note: "标准 TLS 加密" },
];

export function protocolMeta(id: SingBoxProtocol): ProtocolMeta {
  return PROTOCOLS.find((p) => p.id === id) ?? { id, label: id, note: "" };
}

/** The first few cover most needs; the rest wait behind a button. */
const COMMON_PROTOCOLS = 3;

const CIPHERS: Array<[SingBoxCipher, string]> = [
  ["2022-blake3-aes-128-gcm", "AES-128-GCM"],
  ["2022-blake3-aes-256-gcm", "AES-256-GCM"],
  ["2022-blake3-chacha20-poly1305", "ChaCha20-Poly1305"],
];

const GB = 1024 ** 3;
const QUOTA_PRESETS: Array<[number, string]> = [[0, "不限"], [50, "50 GB"], [100, "100 GB"], [200, "200 GB"], [500, "500 GB"], [1024, "1 TB"]];
const EXPIRY_PRESETS: Array<[number, string]> = [[0, "永久"], [30, "30 天"], [90, "90 天"], [365, "1 年"]];

export function toDateTimeLocal(date: Date): string {
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60000);
  return local.toISOString().slice(0, 16);
}

interface Props {
  nodes: Node[];
  input: SingBoxUserInput;
  onChange: (input: SingBoxUserInput) => void;
  onCreate: () => Promise<void>;
  onClose: () => void;
}

function problemWith(input: SingBoxUserInput): string {
  if (!input.name.trim() || !input.node_id) return "请输入节点名称并选择机器";
  if (!Number.isInteger(input.port) || input.port < 0 || input.port > 65535) return "端口必须是 0-65535 的整数";
  if (!Number.isFinite(input.quota_bytes) || input.quota_bytes < 0) return "请输入有效流量额度";
  if (![input.upload_limit_mbps, input.download_limit_mbps].every((value) => Number.isInteger(value) && value >= 0 && value <= 100000)) return "限速必须是 0-100000 的整数 Mbps";
  if (input.expires_at && !(new Date(input.expires_at).getTime() > Date.now())) return "请选择未来的过期时间，或留空表示永久";
  return "";
}

// Machine and protocol are picked from cards because both are "which one of a
// few", and seeing them side by side is the decision. Quota and expiry get
// one-tap presets with a field for anything else.
export function CreateNodeDialog({ nodes, input, onChange, onCreate, onClose }: Props) {
  const { running, run, panel } = useNodeTask(onClose);
  const [error, setError] = useState("");
  const [expiryDays, setExpiryDays] = useState<number | null>(input.expires_at ? null : 0);
  const [allProtocols, setAllProtocols] = useState(PROTOCOLS.findIndex((p) => p.id === input.protocol) >= COMMON_PROTOCOLS);
  const set = <K extends keyof SingBoxUserInput>(key: K, value: SingBoxUserInput[K]) => onChange({ ...input, [key]: value });
  const machine = nodes.find((node) => node.id === input.node_id);
  const quotaGB = input.quota_bytes / GB;

  function chooseExpiry(days: number) {
    setExpiryDays(days);
    set("expires_at", days === 0 ? "" : toDateTimeLocal(new Date(Date.now() + days * 86_400_000)));
  }

  function submit() {
    const problem = problemWith(input);
    setError(problem);
    if (problem) return;
    const name = input.name.trim();
    run({ kind: "create", running: `正在创建「${name}」`, note: `正在 ${machine?.name ?? "机器"} 上写入配置，启动服务。这台机器第一次创建节点时要先装 sing-box，会多花几十秒`, finished: `「${name}」创建好了` }, onCreate)
      .catch((cause) => setError(cause instanceof Error ? cause.message : String(cause)));
  }

  const limits = [
    input.port ? `端口 ${input.port}` : "自动端口",
    input.upload_limit_mbps || input.download_limit_mbps ? `限速 ↑${input.upload_limit_mbps || "∞"} ↓${input.download_limit_mbps || "∞"} Mbps` : "不限速",
  ].join(" · ");

  return <>
    <Modal title="创建节点" subtitle="选好机器和协议，面板会在机器上部署一个独立的 sing-box 服务。" size="wide" covered={running} onClose={onClose}>
      <form
        className="dialog-form"
        onSubmit={(event) => {
          event.preventDefault();
          submit();
        }}
      >
        {error && <Banner kind="err">{error}</Banner>}

        <label>
          节点名称
          <input value={input.name} onChange={(e) => set("name", e.target.value)} placeholder="给谁用，例如 Alice 或 家里电视" required autoFocus />
        </label>

        <div className="field">
          <span className="field-label">部署到哪台机器</span>
          <div className="choice-grid machines" role="radiogroup" aria-label="部署机器">
            {nodes.map((node) => {
              const code = regionOf(node.name);
              return (
                <button
                  key={node.id}
                  type="button"
                  role="radio"
                  aria-checked={input.node_id === node.id}
                  className={input.node_id === node.id ? "active" : ""}
                  onClick={() => set("node_id", node.id)}
                >
                  <span className="choice-flag">{code ? <Flag code={code} /> : null}</span>
                  <span className="choice-name">{node.name}</span>
                  <i className={`choice-dot ${node.status}`} title={node.status === "online" ? "在线" : node.status === "offline" ? "离线" : "状态未知"} />
                </button>
              );
            })}
          </div>
          <NodeAddressFields
            node={machine}
            value={{ address_family: input.address_family ?? defaultFamily(machine), public_host: input.public_host, public_port: input.public_port }}
            onChange={(change) => onChange({ ...input, ...change })}
          />
        </div>

        <div className="field">
          <span className="field-label">协议</span>
          <div className="choice-grid protocols" role="radiogroup" aria-label="协议">
            {PROTOCOLS.slice(0, allProtocols ? undefined : COMMON_PROTOCOLS).map((p) => (
              <button
                key={p.id}
                type="button"
                role="radio"
                aria-checked={input.protocol === p.id}
                className={input.protocol === p.id ? "active" : ""}
                onClick={() => set("protocol", p.id)}
              >
                <span>
                  <strong>{p.label}</strong>
                  <small>{p.note}</small>
                </span>
              </button>
            ))}
          </div>
          {!allProtocols && <button type="button" className="btn sm ghost more-protocols" onClick={() => setAllProtocols(true)}><ChevronDown size={14} />其他 {PROTOCOLS.length - COMMON_PROTOCOLS} 种协议</button>}
          {input.protocol === "ss2022" && (
            <div className="inline-choice">
              <span>加密方法</span>
              <div className="segmented labels" role="radiogroup" aria-label="SS2022 加密方法">
                {CIPHERS.map(([value, label]) => (
                  <button key={value} type="button" role="radio" aria-checked={input.cipher === value} className={input.cipher === value ? "active" : ""} onClick={() => set("cipher", value)}>
                    {label}
                  </button>
                ))}
              </div>
            </div>
          )}
          {input.protocol === "anytls" && <p className="field-hint">SNI 固定为 developer.apple.com。</p>}
        </div>

        <div className="field">
          <span className="field-label">流量额度 <small>每个周期，上行 + 下行合计</small></span>
          <div className="preset-row">
            {QUOTA_PRESETS.map(([gb, label]) => (
              <button key={gb} type="button" className={quotaGB === gb ? "active" : ""} onClick={() => set("quota_bytes", gb * GB)}>
                {label}
              </button>
            ))}
            <label className="preset-custom">
              <input
                type="number"
                min={0}
                step="any"
                aria-label="自定义额度（GB）"
                placeholder="自定义"
                value={QUOTA_PRESETS.some(([gb]) => gb === quotaGB) ? "" : quotaGB}
                onChange={(e) => set("quota_bytes", e.target.value === "" ? 0 : Number(e.target.value) * GB)}
              />
              <span>GB</span>
            </label>
          </div>
        </div>

        <div className="field">
          <span className="field-label">连接有效期</span>
          <div className="preset-row">
            {EXPIRY_PRESETS.map(([days, label]) => (
              <button key={days} type="button" className={expiryDays === days ? "active" : ""} onClick={() => chooseExpiry(days)}>
                {label}
              </button>
            ))}
            <div className="preset-date">
              <DateField
                withTime
                aria-label="自定义到期时间"
                placeholder="自定义日期"
                min={toDateTimeLocal(new Date()).slice(0, 10)}
                value={input.expires_at ?? ""}
                onChange={(value) => {
                  setExpiryDays(value ? null : 0);
                  set("expires_at", value);
                }}
              />
            </div>
          </div>
        </div>

        <details className="advanced">
          <summary>
            <Settings2 size={15} />
            端口与限速
            <span className="advanced-summary">{limits}</span>
          </summary>
          <div className="advanced-grid">
            <label>
              端口
              <input type="number" min={0} max={65535} placeholder="自动分配" value={input.port || ""} onChange={(e) => set("port", e.target.value === "" ? 0 : Number(e.target.value))} />
            </label>
            <label>
              上行限速（Mbps）
              <input type="number" min={0} max={100000} placeholder="不限" value={input.upload_limit_mbps || ""} onChange={(e) => set("upload_limit_mbps", e.target.value === "" ? 0 : Number(e.target.value))} />
            </label>
            <label>
              下行限速（Mbps）
              <input type="number" min={0} max={100000} placeholder="不限" value={input.download_limit_mbps || ""} onChange={(e) => set("download_limit_mbps", e.target.value === "" ? 0 : Number(e.target.value))} />
            </label>
          </div>
        </details>

        <div className="modal-actions">
          <button type="button" className="btn ghost" onClick={onClose}>
            取消
          </button>
          <button className="btn primary" disabled={!input.name || !input.node_id}>
            <Plus size={15} />
            创建并部署
          </button>
        </div>
      </form>
    </Modal>
    {panel}
  </>;
}
