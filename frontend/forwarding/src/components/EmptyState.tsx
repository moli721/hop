import type { ReactNode } from "react";
import { place } from "../place";
import { Mascot } from "./Mascot";

/** The Mini App cannot add machines, so there it only says where to. */
export const NO_MACHINES = "还没有开启转发的机器，请在后台的「机器」里接入";
export const needMachineText = (next: string) => place.telegram ? NO_MACHINES : `先在机器列表添加机器并开启转发，再来${next}。`;

export function MachinesButton() {
  if (place.telegram) return null;
  return <button type="button" className="btn primary" onClick={() => place.openView("nodes")}>前往机器列表添加 / 开启转发</button>;
}

interface Props {
  icon: ReactNode;
  title: string;
  desc?: string;
  action?: ReactNode;
}

export function EmptyState({ icon, title, desc, action }: Props) {
  return (
    <div className="empty-state">
      <div className="empty-state-art">
        <Mascot size={92} />
        <span className="empty-state-icon">{icon}</span>
      </div>
      <div className="empty-state-title">{title}</div>
      {desc && <div className="empty-state-desc">{desc}</div>}
      {action && <div style={{ marginTop: 10 }}>{action}</div>}
    </div>
  );
}
