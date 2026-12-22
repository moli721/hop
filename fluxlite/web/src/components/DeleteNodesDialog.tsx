import { useEffect, useRef, useState } from "react";
import type { Node, SingBoxUser } from "../api";
import { DeletionImpact } from "./DeletionImpact";
import { Banner, Modal } from "./Modal";
import { useNodeTask } from "./NodeTask";

interface Props {
  users: SingBoxUser[];
  nodes: Node[];
  onDelete: (users: SingBoxUser[]) => Promise<string | void>;
  onClose: () => void;
}

export function DeleteNodesDialog({ users, nodes, onDelete, onClose }: Props) {
  const { running, run, panel } = useNodeTask(onClose);
  const [error, setError] = useState("");
  const cancel = useRef<HTMLButtonElement>(null);
  const only = users.length === 1 ? users[0] : null;
  const names = users.slice(0, 4).map((user) => user.name).join("、");

  // A stray Enter must not delete anything.
  useEffect(() => { cancel.current?.focus(); }, []);

  function submit() {
    setError("");
    run(only
      ? { kind: "delete", running: `正在删除「${only.name}」`, note: `正在停止 ${only.node_name ?? "机器"} 上的服务，清掉它的配置`, finished: `「${only.name}」已删除` }
      : { kind: "delete", running: `正在删除 ${users.length} 个节点`, note: "正在逐个停止服务，清掉它们的配置", finished: `${users.length} 个节点已删除` },
    () => onDelete(users)).catch((cause) => setError(cause instanceof Error ? cause.message : String(cause)));
  }

  return <>
    <Modal
      title={only ? `删除「${only.name}」？` : `删除 ${users.length} 个节点？`}
      subtitle={only ? undefined : `${names}${users.length > 4 ? " 等" : ""}`}
      covered={running}
      onClose={onClose}
    >
      {error && <Banner kind="err">{error}</Banner>}
      <div className="modal-body">
        <p>将停止并删除{only ? "它" : "这些节点"}在机器上的服务和配置，此操作不可撤销。</p>
        <DeletionImpact users={users} nodes={nodes} />
      </div>
      <div className="modal-actions">
        <button ref={cancel} type="button" className="btn ghost" onClick={onClose}>取消</button>
        <button type="button" className="btn destructive" onClick={submit}>{only ? "确认删除" : "确认全部删除"}</button>
      </div>
    </Modal>
    {panel}
  </>;
}
