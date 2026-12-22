import { useState } from "react";
import { createPortal } from "react-dom";
import { api, notifyPulse, type Node, type NodeBatchAction, type SingBoxUser } from "../api";
import { toDateTimeLocal } from "../pages/SingBoxCreate";
import { DateField } from "./DateField";
import { DeletionImpact } from "./DeletionImpact";
import { Banner, Modal } from "./Modal";

const GB = 1024 ** 3;

type Kind = "expiry" | "top_up" | "reduce" | "reset" | "delete";
type Mode = "extend" | "date" | "permanent" | "reduce" | "set_quota";

const TITLES: Record<Kind, string> = {
  expiry: "批量修改连接有效期",
  top_up: "批量增加本周期流量额度",
  reduce: "批量减少或重设流量额度",
  reset: "确认批量清零已用流量？",
  delete: "确认批量删除代理节点？",
};

const EXPIRY_MODES: Array<[Mode, string]> = [["extend", "顺延 / 增减天数"], ["date", "统一指定到期日"], ["permanent", "统一设为永久"]];
const REDUCE_MODES: Array<[Mode, string]> = [["reduce", "减少本周期额度 (-GB)"], ["set_quota", "统一重设每周期额度"]];
const DAY_PRESETS: Array<[string, string]> = [["7", "+7 天"], ["30", "+30 天"], ["90", "+90 天"], ["180", "+180 天"], ["365", "+1 年"], ["-7", "-7 天"], ["-30", "-30 天"]];
const GB_PRESETS: Array<[string, string]> = [["50", "50 GB"], ["100", "100 GB"], ["200", "200 GB"], ["500", "500 GB"], ["1024", "1 TB"]];

async function runBatch(ids: number[], action: NodeBatchAction, verb: string) {
  const result = await api.batchSingBoxUsers(ids, action);
  const reason = (text: string | undefined) => (text ? `（${text}）` : "");
  const parts = [`成功 ${result.succeeded_count} 个`];
  if (result.skipped_count > 0) parts.push(`跳过 ${result.skipped_count} 个${reason(result.skipped[0]?.reason)}`);
  if (result.failed_count > 0) parts.push(`失败 ${result.failed_count} 个${reason(result.failed[0]?.error)}`);
  notifyPulse(result.failed_count > 0 ? "warn" : "info", `${verb}完成：${parts.join("，")}。`);
}

interface BarProps {
  selected: SingBoxUser[];
  nodes: Node[];
  /** Nodes the current search and filter show. */
  visibleIds: number[];
  onSelect: (ids: number[]) => void;
  onExit: () => void;
  onDone: (action: NodeBatchAction["action"]) => Promise<void>;
}

export function NodeBatchBar({ selected, nodes, visibleIds, onSelect, onExit, onDone }: BarProps) {
  const [dialog, setDialog] = useState<Kind | null>(null);
  const [busy, setBusy] = useState(false);
  const ids = selected.map((user) => user.id);
  const allSelected = visibleIds.length > 0 && visibleIds.every((id) => ids.includes(id));
  const hiddenIds = ids.filter((id) => !visibleIds.includes(id));

  async function runNow(action: NodeBatchAction, verb: string) {
    setBusy(true);
    try {
      await runBatch(ids, action, verb);
      await onDone(action.action);
    } catch (err) {
      notifyPulse("error", err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  // Portal out of animated page containers: fixed must use the viewport.
  return createPortal(
    <>
      <div className="hop-batch-bar" role="toolbar" aria-label="代理节点批量操作">
        <div className="hop-bar-left">
          <strong className="hop-bar-count">已选 {ids.length} 个节点</strong>
          <button className="btn sm ghost" disabled={visibleIds.length === 0} onClick={() => onSelect(allSelected ? hiddenIds : [...hiddenIds, ...visibleIds])}>{allSelected ? "取消全选" : `全选当前 (${visibleIds.length})`}</button>
          <button className="btn sm ghost" disabled={visibleIds.length === 0} onClick={() => onSelect([...hiddenIds, ...visibleIds.filter((id) => !ids.includes(id))])}>反选</button>
          <button className="btn sm ghost" onClick={onExit}>退出批量</button>
        </div>
        <fieldset className="hop-bar-actions" disabled={ids.length === 0 || busy}>
          <button className="btn sm" onClick={() => setDialog("expiry")}>批量延期</button>
          <button className="btn sm" onClick={() => setDialog("top_up")}>批量加量</button>
          <button className="btn sm" onClick={() => setDialog("reduce")}>批量减量</button>
          <button className="btn sm" onClick={() => setDialog("reset")}>清零流量</button>
          <button className="btn sm" onClick={() => void runNow({ action: "enable" }, "批量开启节点")}>批量开启</button>
          <button className="btn sm" onClick={() => void runNow({ action: "disable" }, "批量关闭节点")}>批量关闭</button>
          <button className="btn sm hop-danger-btn" onClick={() => setDialog("delete")}>一键删除</button>
        </fieldset>
      </div>
      {dialog && ids.length > 0 && <BatchDialog kind={dialog} selected={selected} nodes={nodes} onClose={() => setDialog(null)} onDone={onDone} />}
    </>,
    document.body,
  );
}

interface DialogProps {
  kind: Kind;
  selected: SingBoxUser[];
  nodes: Node[];
  onClose: () => void;
  onDone: (action: NodeBatchAction["action"]) => Promise<void>;
}

function BatchDialog({ kind, selected, nodes, onClose, onDone }: DialogProps) {
  const [mode, setMode] = useState<Mode>(kind === "reduce" ? "reduce" : "extend");
  const [days, setDays] = useState("30");
  const [includePermanent, setIncludePermanent] = useState(false);
  const [expiryAt, setExpiryAt] = useState(() => toDateTimeLocal(new Date(Date.now() + 30 * 86_400_000)));
  const [gb, setGB] = useState("100");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const names = selected.slice(0, 4).map((user) => user.name).join("、");

  /** The request this dialog describes, or what is wrong with its input. */
  function plan(): [NodeBatchAction, string] | string {
    if (kind === "delete") return [{ action: "delete" }, "批量删除节点"];
    if (kind === "reset") return [{ action: "reset_usage" }, "批量清零已用流量"];
    if (kind === "expiry") {
      if (mode === "permanent") return [{ action: "set_expiry", permanent: true }, "批量设为永久有效"];
      if (mode === "date") {
        const at = new Date(expiryAt);
        if (!(at.getTime() > Date.now())) return "请选择未来的到期时间";
        return [{ action: "set_expiry", expires_at: at.toISOString() }, "批量设置到期时间"];
      }
      const delta = Number(days);
      if (!Number.isFinite(delta) || delta === 0 || Math.abs(delta) > 3650) return "请输入 -3650 到 +3650 之间的非零天数";
      return [{ action: "extend_expiry", days_delta: delta, apply_to_permanent: includePermanent }, delta > 0 ? `批量顺延 ${delta} 天` : `批量缩短 ${-delta} 天`];
    }
    const amount = gb.trim() === "" ? NaN : Number(gb);
    const bytes = Math.round(amount * GB);
    if (mode === "set_quota") {
      if (!(amount >= 0)) return "请输入大于或等于 0 的周期总额度（0 表示不限流量）";
      return [{ action: "set_quota", bytes }, amount === 0 ? "批量设为不限流量" : `批量重设周期额度为 ${amount} GB`];
    }
    if (!(amount > 0)) return kind === "top_up" ? "请输入大于 0 的流量额度（GB）" : "请输入大于 0 的扣减额度（GB）";
    return kind === "top_up" ? [{ action: "top_up", bytes }, `批量加量 ${amount} GB`] : [{ action: "reduce_quota", bytes }, `批量减量 ${amount} GB`];
  }

  async function submit() {
    const planned = plan();
    if (typeof planned === "string") {
      setError(planned);
      return;
    }
    setBusy(true);
    setError("");
    try {
      await runBatch(selected.map((user) => user.id), ...planned);
      onClose();
      await onDone(planned[0].action);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setBusy(false);
    }
  }

  function modes(options: Array<[Mode, string]>) {
    return (
      <div className="field">
        <div className="segmented labels" role="radiogroup" aria-label="修改方式">
          {options.map(([value, label]) => (
            <button key={value} type="button" role="radio" aria-checked={mode === value} className={mode === value ? "active" : ""} onClick={() => { setMode(value); setError(""); }}>{label}</button>
          ))}
        </div>
      </div>
    );
  }

  function amountField(label: string, unit: string, presets: Array<[string, string]>, value: string, onChange: (value: string) => void) {
    return (
      <div className="field">
        <span className="field-label">{label}</span>
        <div className="preset-row">
          {presets.map(([preset, text]) => (
            <button key={preset} type="button" className={value === preset ? "active" : ""} onClick={() => onChange(preset)}>{text}</button>
          ))}
          <label className="preset-custom">
            <input type="number" step="any" aria-label={label} value={value} onChange={(e) => onChange(e.target.value)} />
            <span>{unit}</span>
          </label>
        </div>
      </div>
    );
  }

  return (
    <Modal
      title={TITLES[kind]}
      subtitle={`目标对象：${names}${selected.length > 4 ? ` 等 ${selected.length} 个节点` : `（共 ${selected.length} 个节点）`}`}
      onClose={() => { if (!busy) onClose(); }}
    >
      <form className="dialog-form" onSubmit={(event) => { event.preventDefault(); void submit(); }}>
        {error && <Banner kind="err">{error}</Banner>}
        {kind === "delete" && <>
          <p>将停止并删除所选节点在各机器上的服务和配置，此操作不可撤销。</p>
          <DeletionImpact users={selected} nodes={nodes} />
        </>}
        {kind === "reset" && <p>将清零所选节点本周期的已用流量（额度和到期时间不变；因流量用尽停下的节点会重新开启，手动关闭的保持关闭）。</p>}
        {kind === "expiry" && <>
          {modes(EXPIRY_MODES)}
          {mode === "extend" && <>
            {amountField("增减天数（正数顺延，负数缩短）", "天", DAY_PRESETS, days, setDays)}
            <label className="hop-check-row">
              <input type="checkbox" checked={includePermanent} onChange={(e) => setIncludePermanent(e.target.checked)} />
              <span>同时对当前「永久」节点生效（从现在起计算到期日）</span>
            </label>
            <p className="field-hint">未过期节点在原到期时间上叠加；已过期节点从当前时间顺延并自动恢复启动。</p>
          </>}
          {mode === "date" && <label>新的到期日期与时间<DateField withTime aria-label="新的到期日期与时间" value={expiryAt} onChange={setExpiryAt} min={toDateTimeLocal(new Date()).slice(0, 10)} /></label>}
          {mode === "permanent" && <p className="field-hint">将所选节点统一设为永久有效（之前因过期自动停机的节点将自动恢复启动）。</p>}
        </>}
        {kind === "top_up" && <>
          {amountField("每个节点增加额度", "GB", [["10", "10 GB"], ...GB_PRESETS], gb, setGB)}
          <p className="field-hint">因流量耗尽暂停的节点在加量后将自动恢复启动；不限流量节点将自动跳过。</p>
        </>}
        {kind === "reduce" && <>
          {modes(REDUCE_MODES)}
          {mode === "set_quota"
            ? amountField("每周期额度（填 0 为不限流量）", "GB", [["0", "不限流量"], ...GB_PRESETS], gb, setGB)
            : amountField("每个节点减少额度", "GB", [["10", "10 GB"], ...GB_PRESETS], gb, setGB)}
          <p className="field-hint">{mode === "set_quota"
            ? "改写所选节点的每周期额度，本周期的临时加量不受影响；改后不能低于本周期已用流量。"
            : "扣减本周期可用额度（若扣减后低于已用流量或原为不限额度，将安全跳过并提示）。"}</p>
        </>}
        <div className="modal-actions">
          <button type="button" className="btn ghost" disabled={busy} onClick={onClose}>取消</button>
          <button className={`btn ${kind === "delete" ? "hop-danger-btn" : "primary"}`} disabled={busy}>{busy ? "执行中…" : kind === "delete" ? "确认全部删除" : "确认执行"}</button>
        </div>
      </form>
    </Modal>
  );
}
