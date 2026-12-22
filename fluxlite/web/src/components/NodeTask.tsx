import { useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties } from "react";
import { createPortal } from "react-dom";
import { X } from "lucide-react";
import { notifyPulse } from "../api";

export interface NodeTask {
  kind: "create" | "delete";
  running: string;
  note: string;
  finished: string;
}

const FINISH_MS = 1250;
const LEAVE_MS = 180;

/** Runs a node operation behind its animation. Closing the panel early does not stop the work:
 *  the outcome then arrives as a notice. `work` may return what went wrong with part of it. */
export function useNodeTask(onClose: () => void) {
  const [task, setTask] = useState<(NodeTask & { done: boolean }) | null>(null);
  const watching = useRef(true);
  useEffect(() => {
    watching.current = true;
    return () => { watching.current = false; };
  }, []);

  /** Rejects when the work failed with the panel still open, for the form underneath to show. */
  async function run(next: NodeTask, work: () => Promise<string | void>) {
    setTask({ ...next, done: false });
    try {
      const problem = await work();
      if (problem) {
        notifyPulse("warn", problem);
        if (watching.current) onClose();
      } else if (watching.current) setTask({ ...next, done: true });
      else notifyPulse("info", `${next.finished}。`);
    } catch (cause) {
      if (watching.current) {
        setTask(null);
        throw cause;
      }
      notifyPulse("error", cause instanceof Error ? cause.message : String(cause));
    }
  }

  return { running: task !== null, run, panel: task && <NodeTaskPanel task={task} done={task.done} onClose={onClose} /> };
}

function NodeTaskPanel({ task, done, onClose }: { task: NodeTask; done: boolean; onClose: () => void }) {
  const [phase, setPhase] = useState<"running" | "finished" | "leaving">("running");
  const titleId = useId();
  const panel = useRef<HTMLDivElement>(null);

  // The form's dialog stays mounted, unseen, underneath: this panel starts at its size and draws in.
  useLayoutEffect(() => {
    const el = panel.current!;
    el.focus({ preventScroll: true });
    const form = document.querySelector<HTMLElement>(".modal-backdrop.is-covered .modal");
    if (!form || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const size = (box: HTMLElement) => ({ width: `${box.offsetWidth}px`, height: `${box.offsetHeight}px`, maxWidth: "none" });
    el.animate([size(form), size(el)], { duration: 460, easing: "cubic-bezier(0.22, 1, 0.36, 1)" });
  }, []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  // The finish is drawn from the pose a loop ends in, so the current one plays out first.
  useEffect(() => {
    if (!done) return;
    const loop = panel.current?.querySelector(".nt-beat")?.getAnimations()[0];
    const length = Number(loop?.effect?.getComputedTiming().duration ?? 0);
    const wait = length > 1 ? length - (Number(loop?.currentTime ?? 0) % length) : 0;
    const timers = [
      window.setTimeout(() => setPhase("finished"), wait),
      window.setTimeout(() => setPhase("leaving"), wait + FINISH_MS),
      window.setTimeout(onClose, wait + FINISH_MS + LEAVE_MS),
    ];
    return () => timers.forEach(window.clearTimeout);
  }, [done]);

  return createPortal(
    <div className="modal-backdrop node-task-backdrop" data-phase={phase} onClick={(event) => { if (event.target === event.currentTarget) onClose(); }}>
      <div ref={panel} className="modal node-task" data-kind={task.kind} data-phase={phase} role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1}>
        <button className="modal-close" onClick={onClose} aria-label="关闭" title="关闭"><X size={16} /></button>
        <div className="node-task-body">
          {task.kind === "create" ? <Arriving /> : <Leaving />}
          <div role="status">
            <h2 id={titleId} key={phase === "running" ? "running" : "finished"}>{phase === "running" ? task.running : task.finished}</h2>
            <p>{task.note}</p>
          </div>
        </div>
      </div>
    </div>,
    document.body,
  );
}

// Hop's mark, one unit of its 14-unit grid drawn as 7: the dark step is the machine, the green bar the node.
const STEP = "M58 51H86V72H128V93H86V128H58Z";
const BAR = { x: 128, y: 30, width: 28, height: 77 };

/** The bar hops beside the step until it is let on. */
function Arriving() {
  const clip = useId();
  return (
    <svg className="node-task-scene" viewBox="0 0 214 156" aria-hidden="true">
      <clipPath id={clip}><path d={STEP} /><rect {...BAR} /></clipPath>
      <linearGradient id={`${clip}-light`}><stop stopColor="#fff" stopOpacity="0" /><stop offset="0.5" stopColor="#fff" stopOpacity="0.6" /><stop offset="1" stopColor="#fff" stopOpacity="0" /></linearGradient>
      <ellipse className="nt-shadow" cx="72" cy="129" rx="21" ry="3" />
      <ellipse className="nt-shadow nt-shadow-bar" cx="142" cy="129" rx="19" ry="3" />
      <ellipse className="nt-ripple" cx="142" cy="129" rx="46" ry="9" />
      <ellipse className="nt-ripple late" cx="142" cy="129" rx="46" ry="9" />
      <path className="nt-step" d={STEP} />
      <rect className="nt-bar nt-echo far" {...BAR} />
      <rect className="nt-bar nt-echo" {...BAR} />
      <rect className="nt-bar nt-beat" {...BAR} />
      <rect className="nt-halo" {...BAR} />
      <g clipPath={`url(#${clip})`}><rect className="nt-sheen" x="-34" y="10" width="64" height="140" fill={`url(#${clip}-light)`} /></g>
    </svg>
  );
}

const TILES = Array.from({ length: 10 }, (_, i) => ({ row: Math.floor(i / 2), col: i % 2 }));

/** The bar works loose tile by tile, then drifts off and leaves the step. */
function Leaving() {
  return (
    <svg className="node-task-scene" viewBox="0 0 214 156" aria-hidden="true">
      <ellipse className="nt-shadow" cx="72" cy="129" rx="21" ry="3" />
      <ellipse className="nt-shadow nt-shadow-bar" cx="142" cy="129" rx="19" ry="3" />
      <path className="nt-step" d={STEP} />
      {TILES.map(({ row, col }, i) => (
        <rect
          key={i}
          className={`nt-tile${i === 1 ? " nt-beat" : ""}`}
          x={BAR.x + col * 14} y={BAR.y + row * 15.4}
          // Each overlaps the next a little, or hairlines show where they meet.
          width={col ? 14 : 14.8} height={row < 4 ? 16.2 : 15.4}
          style={{ "--turn": row * 2 + 1 - col, "--drift": `${20 + ((i * 7) % 5) * 6}px`, "--rise": `${-26 - ((i * 3) % 4) * 9}px`, "--spin": `${((i % 3) - 1) * 40 + 20}deg` } as CSSProperties}
        />
      ))}
      {[0, 1, 2, 3, 4].map((i) => <rect key={i} className="nt-dust" x={150 - (i % 3) * 7} y={32 + i * 13} width="5" height="5" style={{ "--turn": i } as CSSProperties} />)}
    </svg>
  );
}
