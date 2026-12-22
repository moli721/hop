import { useEffect, useEffectEvent, useRef, useState } from "react";
import { api, isTelegramMode, notifyAdmin, type Route, type SyncState } from "../api";

// Hop applies a saved route and cleans up a deleted one in the background.
// This follows that work and tells the route page what to show meanwhile.

const POLL_MS = 800;
/** Quiet polls before stopping: work can be queued a moment after the save returns. */
const IDLE_POLLS = 3;

interface Saved {
  id: number;
  name: string;
  kind: "sync" | "ok" | "err";
  message: string;
}

export interface RouteSync {
  syncing: ReadonlySet<number>;
  /** Why the last background apply of a route failed, by route id. */
  errors: Readonly<Record<string, string>>;
  /** Deleted here, or being deleted; a slow read may still list them. */
  deleted: ReadonlySet<number>;
  saved: Saved | null;
  trackSave: (route: Route) => void;
  hide: (id: number) => void;
  unhide: (id: number) => void;
  clearSaved: () => void;
  refresh: () => void;
}

export function useRouteSync(onSettled: () => void): RouteSync {
  const [syncing, setSyncing] = useState<ReadonlySet<number>>(new Set());
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [deleted, setDeleted] = useState<ReadonlySet<number>>(new Set());
  const [saved, setSaved] = useState<Saved | null>(null);
  const [round, setRound] = useState(0);
  /** Last event handled; null until the first answer, whose events are old news. */
  const seq = useRef<number | null>(null);
  const idle = useRef(1);

  const unhide = (id: number) =>
    setDeleted((old) => {
      const next = new Set(old);
      next.delete(id);
      return next;
    });

  const receive = useEffectEvent((state: SyncState) => {
    const events = seq.current === null ? [] : state.events;
    seq.current = state.seq;

    let settled = syncing.size > 0 && state.syncing_ids.length === 0;
    for (const event of events) {
      if (event.kind === "apply_error") notifyAdmin("error", event.message);
      if (event.kind === "delete_leftovers") {
        notifyAdmin("warn", event.message);
        if (!event.ok) unhide(event.route_id);
      }
      settled = true;
    }
    if (saved?.kind === "sync" && !state.syncing_ids.includes(saved.id)) {
      const failure = events.filter((event) => event.route_id === saved.id && event.kind === "apply_error").at(-1)?.message
        ?? state.route_errors[saved.id];
      setSaved({ ...saved, kind: failure ? "err" : "ok", message: failure ?? `链路 ${saved.name} 已自动下发并生效` });
      settled = true;
    }
    setSyncing(new Set(state.syncing_ids));
    setErrors(state.route_errors);
    if (state.deleting_ids.length > 0) setDeleted((old) => new Set([...old, ...state.deleting_ids]));
    if (state.syncing_ids.length > 0 || state.deleting_ids.length > 0) idle.current = IDLE_POLLS;
    if (settled) onSettled();
  });

  useEffect(() => {
    if (isTelegramMode()) return;
    let cancelled = false;
    let timer: number | undefined;
    const poll = async () => {
      idle.current--;
      try {
        const state = await api.syncState(seq.current ?? 0);
        if (cancelled) return;
        receive(state);
      } catch {
        // The page's own polling reports a lost connection.
      }
      if (!cancelled && idle.current > 0) timer = window.setTimeout(() => void poll(), POLL_MS);
    };
    void poll();
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [round]);

  const refresh = () => {
    idle.current = IDLE_POLLS;
    setRound((n) => n + 1);
  };

  return {
    syncing,
    errors,
    deleted,
    saved,
    trackSave: (route) => {
      setSaved({ id: route.id, name: route.name, kind: "sync", message: `链路 ${route.name} 已保存，正在自动同步下发转发规则…` });
      setSyncing((old) => new Set([...old, route.id]));
      refresh();
    },
    hide: (id) => setDeleted((old) => new Set([...old, id])),
    unhide,
    clearSaved: () => setSaved(null),
    refresh,
  };
}
