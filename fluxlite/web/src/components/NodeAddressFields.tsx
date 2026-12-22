import { useState } from "react";
import type { AddressFamily, Node, NodeAddress } from "../api";

const FAMILIES: Array<[AddressFamily, string]> = [["ipv4", "IPv4 节点"], ["ipv6", "IPv6 节点"], ["dual", "双栈 (v4 + v6)"]];

/** A machine that only has IPv6 can only be entered over IPv6. */
export function defaultFamily(node: Node | undefined): AddressFamily {
  return node && !node.resolved_ipv4 && node.resolved_ipv6 ? "ipv6" : "ipv4";
}

function shorten(address: string): string {
  return address.length <= 24 ? address : `${address.slice(0, 11)}…${address.slice(-9)}`;
}

function hintOf(family: AddressFamily, reachable: boolean): { text: string; tone?: "warn" | "ok" } {
  if (family === "ipv6" && !reachable) return { text: "提示：当前机器暂未检测到公网 IPv6，请换选带 IPv6 的机器或展开下方填写映射公网 IPv6 / 域名。", tone: "warn" };
  if (family === "ipv6") return { text: "客户端连接与订阅链接将直接使用 [IPv6]:端口（服务端双栈监听并支持 IPv4 / IPv6 目标访问）。", tone: "ok" };
  if (family === "dual") return { text: "导出支持一键切换 IPv4 / IPv6；加入客户端订阅时将自动生成 IPv4 与 IPv6 两条节点。", tone: "ok" };
  return { text: "默认使用机器公网 IPv4 作为连接入口；NAT 机器可展开下方分别指定公网地址与外部映射端口。" };
}

interface Props {
  node: Node | undefined;
  value: NodeAddress;
  onChange: (change: Partial<NodeAddress>) => void;
  className?: string;
}

/** Where clients connect: the machine's own address, or one mapped to it by a NAT provider. */
export function NodeAddressFields({ node, value, onChange, className = "" }: Props) {
  const [customised] = useState(Boolean(value.public_host || value.public_port));
  const v4 = node?.resolved_ipv4 || node?.host || "";
  const v6 = node?.resolved_ipv6 || "";
  const custom = value.public_host.trim();
  const preview = (family: AddressFamily) => {
    if (family === "dual") return v4 && v6 ? "订阅同时输出 v4 + v6" : "需机器具备双栈或域名";
    if (custom && value.address_family === family) return shorten(custom);
    if (family === "ipv4") return v4 ? shorten(v4) : "无公网 IPv4";
    return v6 ? shorten(v6) : "无公网 IPv6";
  };
  const hint = hintOf(value.address_family, Boolean(v6 || custom));

  return (
    <div className={`hop-family-box ${className}`}>
      <span className="field-label">入口地址族</span>
      <div className="hop-family-grid" role="radiogroup" aria-label="入口地址族">
        {FAMILIES.map(([family, label]) => (
          <button
            key={family}
            type="button"
            role="radio"
            aria-checked={value.address_family === family}
            className={`hop-fam-btn${value.address_family === family ? " active" : ""}`}
            onClick={() => onChange({ address_family: family })}
          >
            <strong>{label}</strong>
            <small className="hop-fam-sub">{preview(family)}</small>
          </button>
        ))}
      </div>
      <p className="hop-fam-hint" data-tone={hint.tone}>{hint.text}</p>
      <details className="hop-nat-details" open={customised}>
        <summary>自定义公网入口 / NAT 外部端口（直连无需填写）</summary>
        <div className="hop-nat-grid">
          <label>
            公网入口地址（IPv6 / IPv4 / 域名）
            <input value={value.public_host} placeholder="留空自动使用所选机器的公网 IP" autoComplete="off" spellCheck={false} onChange={(e) => onChange({ public_host: e.target.value })} />
          </label>
          <label>
            外部公网端口（NAT 映射）
            <input type="number" min={1} max={65535} value={value.public_port || ""} placeholder="留空与本机监听端口一致" onChange={(e) => onChange({ public_port: Number(e.target.value) })} />
          </label>
        </div>
      </details>
    </div>
  );
}

/** Marks a node whose entry is not simply its machine's IPv4 address and port. */
export function AddressBadge({ family = "ipv4", port, publicPort = 0 }: { family?: AddressFamily; port: number; publicPort?: number }) {
  const mapped = publicPort > 0 && publicPort !== port;
  if (family === "ipv4") return mapped ? <span className="family-badge nat">NAT :{publicPort}</span> : null;
  return <span className={`family-badge ${family}`}>{family === "dual" ? "双栈" : "IPv6"}{mapped && ` · 外:${publicPort}`}</span>;
}
