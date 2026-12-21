'use strict';

/* Pulse Observatory — Embedded /fl/ forwarder orchestration & UX hook.
 * Loaded synchronously before the SPA module bundle to wrap setInterval/clearInterval
 * and fetch, enforcing dual-layer delete tombstones, sub-300ms auto-apply state
 * convergence, and React 19 reconciliation-safe dataset styling. */
(function () {
  if (window.__pulseFluxEmbedHookInstalled) return;
  window.__pulseFluxEmbedHookInstalled = true;

  const ALLOWED_EMBED_TABS = new Set(['routes', 'singbox', 'subscriptions', 'traffic-audit', 'console']);
  const LEGACY_VIEW_REDIRECTS = {
    nodes: 'nodes',
    dashboard: 'overview',
    notifications: 'system',
    alerts: 'system',
    audit: 'audit',
    account: 'account',
  };
  const DEFAULT_EMBED_BRAND = 'Hop · CONTROL PANEL';

  function resolveAdminHashFromLocation() {
    try {
      const wanted = (new URLSearchParams(window.location.search || '').get('tab') || '').trim().toLowerCase();
      if (ALLOWED_EMBED_TABS.has(wanted)) return 'fl-' + wanted;
      if (Object.prototype.hasOwnProperty.call(LEGACY_VIEW_REDIRECTS, wanted)) {
        return LEGACY_VIEW_REDIRECTS[wanted];
      }
      const rawPath = (window.location.pathname || '').replace(/^\/fl\/?/, '').replace(/^\/+|\/+$/g, '');
      const seg = (rawPath.split('/')[0] || '').trim().toLowerCase();
      if (ALLOWED_EMBED_TABS.has(seg)) return 'fl-' + seg;
      if (Object.prototype.hasOwnProperty.call(LEGACY_VIEW_REDIRECTS, seg)) {
        return LEGACY_VIEW_REDIRECTS[seg];
      }
    } catch {
      /* ignore malformed URL */
    }
    return 'fl-routes';
  }

  // 0a. Prevent direct top-level browser access to /fl/* from exposing the legacy standalone shell.
  let isFramed = false;
  try {
    isFramed = window.self !== window.top;
  } catch {
    isFramed = true;
  }
  if (!isFramed && !window.__pulseAllowStandaloneTest) {
    try {
      window.location.replace('/admin#' + resolveAdminHashFromLocation());
    } catch {
      /* ignore navigation error */
    }
    return;
  }

  // 0b. Self-heal stripped ?embed=1 query parameters (e.g. misconfigured external Nginx/panel proxy)
  // synchronously before the SPA module bundle evaluates URLSearchParams(window.location.search).
  try {
    const curUrl = new URL(window.location.href);
    let mutated = false;
    if (curUrl.searchParams.get('embed') !== '1') {
      curUrl.searchParams.set('embed', '1');
      mutated = true;
    }
    if (!curUrl.searchParams.get('brand')) {
      curUrl.searchParams.set('brand', DEFAULT_EMBED_BRAND);
      mutated = true;
    }
    if (mutated && window.parent && window.parent !== window) {
      try {
        if (window.parent.location.origin === window.location.origin) {
          const parentHash = (window.parent.location.hash || '').replace(/^#/, '');
          if (!curUrl.searchParams.get('tab') && parentHash.startsWith('fl-')) {
            const inferredTab = parentHash.slice(3);
            if (ALLOWED_EMBED_TABS.has(inferredTab)) {
              curUrl.searchParams.set('tab', inferredTab);
            }
          }
          const parentTheme = window.parent.document?.documentElement?.dataset?.theme;
          if (!curUrl.searchParams.get('theme') && (parentTheme === 'light' || parentTheme === 'dark')) {
            curUrl.searchParams.set('theme', parentTheme);
          }
        }
      } catch {
        /* ignore cross-frame read failure */
      }
    }
    if (mutated) {
      window.history.replaceState(
        window.history.state,
        '',
        curUrl.pathname + curUrl.search + curUrl.hash
      );
    }
  } catch {
    /* ignore URL normalization error */
  }
  if (typeof document !== 'undefined' && (!document.title || document.title.toLowerCase() === 'fluxlite')) {
    document.title = '心率跳动 · 控制台';
  }

  const TOMBSTONE_TTL_MS = 120000;
  const STATE_POLL_MS = 800;
  const REACT_POLL_THROTTLE_MS = 250;
  const SAVE_BANNER_TTL_MS = 60000;

  const origFetch = window.fetch ? window.fetch.bind(window) : null;
  const origSetInterval = window.setInterval.bind(window);
  const origClearInterval = window.clearInterval.bind(window);
  const origSetTimeout = window.setTimeout.bind(window);
  const origClearTimeout = window.clearTimeout.bind(window);

  // 1. Track live 10-second polling callbacks registered by Routes.tsx / hooks.
  const activeTenSecPolls = new Map();

  window.setInterval = function (handler, timeout, ...args) {
    const id = origSetInterval(handler, timeout, ...args);
    if (typeof handler === 'function' && Number(timeout) === 10000) {
      activeTenSecPolls.set(id, () => {
        try {
          handler(...args);
        } catch {
          /* ignore transient poll error */
        }
      });
    }
    return id;
  };

  window.clearInterval = function (id) {
    activeTenSecPolls.delete(id);
    return origClearInterval(id);
  };

  let lastReactPollAt = 0;
  let trailingReactPollTimer = 0;

  function runActivePollsNow() {
    lastReactPollAt = Date.now();
    if (!document.querySelector('.routes-management')) return;
    for (const fn of Array.from(activeTenSecPolls.values())) {
      fn();
    }
  }

  function triggerImmediateReactPoll() {
    const now = Date.now();
    const elapsed = now - lastReactPollAt;
    if (elapsed >= REACT_POLL_THROTTLE_MS) {
      if (trailingReactPollTimer) {
        origClearTimeout(trailingReactPollTimer);
        trailingReactPollTimer = 0;
      }
      runActivePollsNow();
      return;
    }
    if (!trailingReactPollTimer) {
      trailingReactPollTimer = origSetTimeout(() => {
        trailingReactPollTimer = 0;
        runActivePollsNow();
      }, Math.max(20, REACT_POLL_THROTTLE_MS - elapsed));
    }
  }

  // 2. Client-side tombstones, route metadata index, sing-box metadata & batch state.
  const inFlightDeletes = new Set();
  const clientDeletedIds = new Map(); // routeId -> expireAtMs
  const slugToRoute = new Map();      // slug -> { id, slug, name, enabled }
  const idToRoute = new Map();        // id -> { id, slug, name, enabled }

  const sbNodesById = new Map();      // nodeId -> { id, name, host, resolved_ipv4, resolved_ipv6 }
  const sbNodesByName = new Map();    // nodeName -> node
  const sbUsersById = new Map();      // userId -> SingBoxUser (enriched)
  const sbUsersByKey = new Map();     // `${name}\0${port}` -> SingBoxUser
  const sbSelectedIds = new Set();    // selected managed sing-box user IDs
  let sbBatchMode = false;
  let sbLastClickedEditUserId = 0;
  let sbBatchDialog = null;           // { kind, mode, days, applyPermanent, expiryLocal, gb, busy, error }
  const sbCreateDraft = {
    open: false,
    nodeId: 0,
    familyTouched: false,
    address_family: 'ipv4',
    public_host: '',
    public_port: '',
  };
  const sbEditDraft = {
    open: false,
    userId: 0,
    address_family: 'ipv4',
    public_host: '',
    public_port: '',
  };

  const syncingIds = new Set();
  const serverDeletingIds = new Set();
  const routeErrors = new Map();      // String(routeId) -> error summary
  const watchedRouteIds = new Set();  // routes mutated during this page session

  let lastSeq = 0;
  let seqInitialized = false;
  let statePollTimer = 0;
  let stateFetchInFlight = false;
  let stateFetchQueued = false;
  let idlePollsRemaining = 0;
  let recentSaveState = null; // { routeId, routeName, phase: 'syncing'|'ok'|'err', message, at }
  let domSyncRaf = 0;
  let domSyncMicroQueued = false;
  const enqueueMicrotask = typeof queueMicrotask === 'function'
    ? queueMicrotask
    : (fn => Promise.resolve().then(fn));

  function getMountPrefix() {
    const p = window.location.pathname || '';
    return p === '/fl' || p.startsWith('/fl/') ? '/fl' : '';
  }

  function parseSameOriginApiPath(input) {
    let rawUrl = '';
    if (typeof input === 'string') {
      rawUrl = input;
    } else if (typeof URL !== 'undefined' && input instanceof URL) {
      rawUrl = input.href;
    } else if (typeof Request !== 'undefined' && input instanceof Request) {
      rawUrl = input.url;
    } else {
      return null;
    }
    let parsed;
    try {
      parsed = new URL(rawUrl, window.location.href);
    } catch {
      return null;
    }
    if (parsed.origin !== window.location.origin) return null;
    if (parsed.pathname.startsWith('/fl/api/')) {
      return '/api/' + parsed.pathname.slice(8);
    }
    if (parsed.pathname.startsWith('/api/')) {
      return parsed.pathname;
    }
    return null;
  }

  function getRequestMethod(input, init) {
    if (init && init.method) return String(init.method).toUpperCase();
    if (typeof Request !== 'undefined' && input instanceof Request && input.method) {
      return String(input.method).toUpperCase();
    }
    return 'GET';
  }

  function getActiveTombstones() {
    const now = Date.now();
    for (const [rid, exp] of clientDeletedIds.entries()) {
      if (now >= exp && !serverDeletingIds.has(rid)) {
        clientDeletedIds.delete(rid);
      }
    }
    if (!inFlightDeletes.size && !clientDeletedIds.size && !serverDeletingIds.size) {
      return null;
    }
    const merged = new Set(inFlightDeletes);
    for (const rid of clientDeletedIds.keys()) merged.add(rid);
    for (const rid of serverDeletingIds) merged.add(rid);
    return merged;
  }

  function recordRouteMeta(route) {
    if (!route || typeof route !== 'object') return;
    const id = Number(route.id);
    const slug = typeof route.slug === 'string' ? route.slug.trim() : '';
    if (!Number.isSafeInteger(id) || id <= 0) return;
    const entry = {
      id,
      slug,
      name: typeof route.name === 'string' ? route.name.trim() : '',
      enabled: Boolean(route.enabled),
    };
    const prev = idToRoute.get(id);
    if (prev && prev.slug && prev.slug !== slug) {
      slugToRoute.delete(prev.slug);
    }
    idToRoute.set(id, entry);
    if (slug) slugToRoute.set(slug, entry);
  }

  function recordSbNodes(list) {
    if (!Array.isArray(list)) return;
    sbNodesById.clear();
    sbNodesByName.clear();
    for (const item of list) {
      if (!item || typeof item !== 'object') continue;
      const id = Number(item.id);
      if (!Number.isSafeInteger(id) || id <= 0) continue;
      const name = typeof item.name === 'string' ? item.name.trim() : '';
      const entry = {
        id,
        name,
        host: typeof item.host === 'string' ? item.host.trim() : '',
        resolved_ipv4: typeof item.resolved_ipv4 === 'string' ? item.resolved_ipv4.trim() : '',
        resolved_ipv6: typeof item.resolved_ipv6 === 'string'
          ? item.resolved_ipv6.trim()
          : (typeof item.ipv6_entry === 'string' && item.ipv6_entry.trim()
            ? item.ipv6_entry.trim()
            : (typeof item.ipv6_address === 'string' ? item.ipv6_address.trim() : '')),
      };
      sbNodesById.set(id, entry);
      if (name) sbNodesByName.set(name, entry);
    }
  }

  function recordSbUsers(list) {
    if (!Array.isArray(list)) return;
    sbUsersById.clear();
    sbUsersByKey.clear();
    const aliveManaged = new Set();
    for (const item of list) {
      if (!item || typeof item !== 'object') continue;
      const id = Number(item.id);
      if (!Number.isSafeInteger(id) || id <= 0) continue;
      sbUsersById.set(id, item);
      const name = typeof item.name === 'string' ? item.name.trim() : '';
      const port = Number(item.port) || 0;
      if (name && port > 0 && item.source === 'managed') {
        sbUsersByKey.set(`${name}\0${port}`, item);
        aliveManaged.add(id);
      }
    }
    for (const sid of Array.from(sbSelectedIds)) {
      if (!aliveManaged.has(sid)) sbSelectedIds.delete(sid);
    }
  }

  function cloneJsonHeaders(headers) {
    const next = new Headers(headers);
    next.delete('content-length');
    next.delete('content-encoding');
    if (!next.has('content-type')) {
      next.set('content-type', 'application/json; charset=utf-8');
    }
    return next;
  }

  function buildJsonResponse(res, payload) {
    return new Response(JSON.stringify(payload), {
      status: res.status,
      statusText: res.statusText,
      headers: cloneJsonHeaders(res.headers),
    });
  }

  function notifyParent(level, message) {
    const msg = typeof message === 'string' ? message.trim() : '';
    if (!msg || window.parent === window) return;
    try {
      window.parent.postMessage(
        { type: 'pulse:flux-notice', level, message: msg },
        window.location.origin
      );
    } catch {
      /* ignore postMessage errors */
    }
  }

  // 3. Orchestrator lightweight state polling (/fl/api/pulse-orchestrator-state).
  async function fetchOrchestratorState(isBootstrap) {
    if (!origFetch) return;
    if (stateFetchInFlight) {
      if (!isBootstrap) stateFetchQueued = true;
      return;
    }
    stateFetchInFlight = true;
    try {
      const prefix = getMountPrefix();
      const url = `${prefix}/api/pulse-orchestrator-state?since=${lastSeq}`;
      const res = await origFetch(url, {
        method: 'GET',
        credentials: 'same-origin',
        cache: 'no-store',
      });
      if (!res.ok) return;
      const ctype = (res.headers.get('content-type') || '').toLowerCase();
      if (!ctype.includes('application/json')) return;
      const data = await res.json();
      if (!data || typeof data !== 'object') return;

      const prevSyncCount = syncingIds.size;
      syncingIds.clear();
      if (Array.isArray(data.syncing_ids)) {
        for (const rawId of data.syncing_ids) {
          const rid = Number(rawId);
          if (Number.isSafeInteger(rid) && rid > 0) syncingIds.add(rid);
        }
      }

      serverDeletingIds.clear();
      if (Array.isArray(data.deleting_ids)) {
        const exp = Date.now() + TOMBSTONE_TTL_MS;
        for (const rawId of data.deleting_ids) {
          const rid = Number(rawId);
          if (Number.isSafeInteger(rid) && rid > 0) {
            serverDeletingIds.add(rid);
            clientDeletedIds.set(rid, exp);
          }
        }
      }

      routeErrors.clear();
      if (data.route_errors && typeof data.route_errors === 'object') {
        for (const [k, v] of Object.entries(data.route_errors)) {
          const msg = typeof v === 'string' ? v.trim() : '';
          if (msg) routeErrors.set(String(k), msg);
        }
      }

      let needImmediateReactRefresh = false;
      const events = Array.isArray(data.events) ? data.events : [];
      for (const ev of events) {
        if (!ev || typeof ev !== 'object') continue;
        const evSeq = Number(ev.seq);
        if (Number.isSafeInteger(evSeq) && evSeq > lastSeq) {
          lastSeq = evSeq;
        }
        if (isBootstrap && !seqInitialized && !watchedRouteIds.has(Number(ev.route_id))) {
          continue;
        }
        const rid = Number(ev.route_id);
        const rname = typeof ev.route_name === 'string' && ev.route_name.trim()
          ? ev.route_name.trim()
          : (idToRoute.get(rid)?.name || `#${rid}`);
        const evMsg = typeof ev.message === 'string' ? ev.message.trim() : '';

        if (ev.kind === 'apply_done') {
          needImmediateReactRefresh = true;
          routeErrors.delete(String(rid));
          if (recentSaveState && recentSaveState.routeId === rid) {
            recentSaveState = {
              routeId: rid,
              routeName: rname,
              phase: 'ok',
              message: evMsg || `链路 ${rname} 已自动下发并生效`,
              at: Date.now(),
            };
          }
        } else if (ev.kind === 'apply_error') {
          needImmediateReactRefresh = true;
          const errText = evMsg || `链路 ${rname} 自动下发未完全成功，请检查机器后点击「重新同步」`;
          routeErrors.set(String(rid), errText);
          if (recentSaveState && recentSaveState.routeId === rid) {
            recentSaveState = {
              routeId: rid,
              routeName: rname,
              phase: 'err',
              message: errText,
              at: Date.now(),
            };
          }
          notifyParent('error', errText);
        } else if (ev.kind === 'delete_leftovers') {
          const warnText = evMsg || `链路 ${rname} 已从面板移除，但部分离线节点存在远端转发残留`;
          notifyParent('warn', warnText);
        }
      }

      if (Number.isSafeInteger(Number(data.seq)) && Number(data.seq) > lastSeq) {
        lastSeq = Number(data.seq);
      }
      seqInitialized = true;

      if (recentSaveState && recentSaveState.phase === 'syncing' && !syncingIds.has(recentSaveState.routeId)) {
        const rid = recentSaveState.routeId;
        const rname = recentSaveState.routeName;
        const errMsg = routeErrors.get(String(rid)) || '';
        needImmediateReactRefresh = true;
        if (errMsg) {
          recentSaveState = {
            routeId: rid,
            routeName: rname,
            phase: 'err',
            message: errMsg,
            at: Date.now(),
          };
        } else {
          recentSaveState = {
            routeId: rid,
            routeName: rname,
            phase: 'ok',
            message: `链路 ${rname} 已自动下发并生效`,
            at: Date.now(),
          };
        }
      }

      if (prevSyncCount > 0 && syncingIds.size === 0) {
        needImmediateReactRefresh = true;
      }
      if (needImmediateReactRefresh) {
        triggerImmediateReactPoll();
      }
      scheduleDomSync();

      if (syncingIds.size > 0 || serverDeletingIds.size > 0) {
        ensureStatePolling(false);
      }
    } catch {
      /* ignore transient state endpoint error */
    } finally {
      stateFetchInFlight = false;
      if (stateFetchQueued) {
        stateFetchQueued = false;
        void fetchOrchestratorState(false);
      }
    }
  }

  function ensureStatePolling(kickNow) {
    idlePollsRemaining = 3;
    if (!statePollTimer) {
      statePollTimer = origSetInterval(async () => {
        await fetchOrchestratorState(false);
        if (syncingIds.size === 0 && serverDeletingIds.size === 0 && inFlightDeletes.size === 0) {
          idlePollsRemaining -= 1;
          if (idlePollsRemaining <= 0 && statePollTimer) {
            origClearInterval(statePollTimer);
            statePollTimer = 0;
          }
        } else {
          idlePollsRemaining = 3;
        }
      }, STATE_POLL_MS);
    }
    if (kickNow) {
      void fetchOrchestratorState(false);
    }
  }

  // 4. Wrap window.fetch for optimistic tombstones, route indexing & auto-apply triggers.
  if (origFetch) {
    window.fetch = async function (input, init) {
      const apiPath = parseSameOriginApiPath(input);
      if (!apiPath) {
        return origFetch(input, init);
      }
      const method = getRequestMethod(input, init);
      const routeIdMatch = /^\/api\/routes\/([1-9][0-9]*)$/.exec(apiPath);
      const routeActMatch = /^\/api\/routes\/([1-9][0-9]*)\/(apply|start|stop|verify)$/.exec(apiPath);
      const sbUserMatch = /^\/api\/singbox\/users\/([1-9][0-9]*)$/.exec(apiPath);

      if (method === 'POST' && apiPath === '/api/singbox/users' && init && typeof init.body === 'string') {
        try {
          const parsedBody = JSON.parse(init.body);
          if (parsedBody && typeof parsedBody === 'object' && !Array.isArray(parsedBody)) {
            if (!Object.prototype.hasOwnProperty.call(parsedBody, 'address_family')) {
              parsedBody.address_family = sbCreateDraft.address_family || 'ipv4';
            }
            if (!Object.prototype.hasOwnProperty.call(parsedBody, 'public_host')) {
              parsedBody.public_host = (sbCreateDraft.public_host || '').trim();
            }
            if (!Object.prototype.hasOwnProperty.call(parsedBody, 'public_port')) {
              const pNum = Number((sbCreateDraft.public_port || '').trim());
              parsedBody.public_port = Number.isInteger(pNum) && pNum > 0 ? pNum : 0;
            }
            init = Object.assign({}, init, { body: JSON.stringify(parsedBody) });
          }
        } catch {
          /* pass original body on malformed JSON */
        }
      } else if (method === 'PUT' && sbUserMatch && init && typeof init.body === 'string') {
        const targetUid = Number(sbUserMatch[1]);
        if (sbEditDraft.open && sbEditDraft.userId === targetUid) {
          try {
            const parsedBody = JSON.parse(init.body);
            if (parsedBody && typeof parsedBody === 'object' && !Array.isArray(parsedBody)) {
              parsedBody.address_family = sbEditDraft.address_family || 'ipv4';
              parsedBody.public_host = (sbEditDraft.public_host || '').trim();
              const pNum = Number((sbEditDraft.public_port || '').trim());
              parsedBody.public_port = Number.isInteger(pNum) && pNum > 0 ? pNum : 0;
              init = Object.assign({}, init, { body: JSON.stringify(parsedBody) });
            }
          } catch {
            /* pass original body */
          }
        }
      }

      if (method === 'DELETE' && routeIdMatch) {
        const delId = Number(routeIdMatch[1]);
        watchedRouteIds.add(delId);
        inFlightDeletes.add(delId);
        syncingIds.delete(delId);
        routeErrors.delete(String(delId));
        if (recentSaveState && recentSaveState.routeId === delId) {
          recentSaveState = null;
        }
        scheduleDomSync();
        try {
          const res = await origFetch(input, init);
          inFlightDeletes.delete(delId);
          if (res.ok || res.status === 404) {
            clientDeletedIds.set(delId, Date.now() + TOMBSTONE_TTL_MS);
            ensureStatePolling(true);
          }
          scheduleDomSync();
          return res;
        } catch (err) {
          inFlightDeletes.delete(delId);
          scheduleDomSync();
          throw err;
        }
      }

      const res = await origFetch(input, init);

      if ((method === 'POST' && apiPath === '/api/routes') || (method === 'PUT' && routeIdMatch)) {
        if (res.ok) {
          const autoApplyHdr = (res.headers.get('x-pulse-auto-apply') || '').trim().toLowerCase();
          try {
            const savedRoute = await res.clone().json();
            recordRouteMeta(savedRoute);
            const savedId = Number(savedRoute?.id);
            const savedName = typeof savedRoute?.name === 'string' ? savedRoute.name.trim() : '';
            if (Number.isSafeInteger(savedId) && savedId > 0) {
              watchedRouteIds.add(savedId);
              if (autoApplyHdr === 'queued') {
                syncingIds.add(savedId);
                routeErrors.delete(String(savedId));
                recentSaveState = {
                  routeId: savedId,
                  routeName: savedName || `#${savedId}`,
                  phase: 'syncing',
                  message: `链路 ${savedName || '#' + savedId} 已保存，正在自动同步下发转发规则…`,
                  at: Date.now(),
                };
                scheduleDomSync();
                ensureStatePolling(true);
              } else if (autoApplyHdr === 'skipped') {
                if (recentSaveState && recentSaveState.routeId === savedId) {
                  recentSaveState = null;
                }
                scheduleDomSync();
              }
            }
          } catch {
            /* ignore non-JSON payload */
          }
        }
        return res;
      }

      if (method === 'POST' && routeActMatch && res.ok) {
        const actId = Number(routeActMatch[1]);
        const actKind = routeActMatch[2];
        if (actKind === 'stop') {
          syncingIds.delete(actId);
          routeErrors.delete(String(actId));
          scheduleDomSync();
        } else if (actKind === 'apply' || actKind === 'start') {
          try {
            const body = await res.clone().json();
            const hops = Array.isArray(body?.hops)
              ? body.hops
              : (Array.isArray(body?.result?.hops) ? body.result.hops : null);
            const failed = actKind === 'start'
              ? body?.started === false
              : (Array.isArray(hops) && hops.some(h => Boolean(h?.error)));
            if (!failed) {
              routeErrors.delete(String(actId));
              scheduleDomSync();
            }
          } catch {
            /* ignore */
          }
        }
        return res;
      }

      if (method === 'DELETE' && sbUserMatch && (res.ok || res.status === 404)) {
        sbSelectedIds.delete(Number(sbUserMatch[1]));
        scheduleDomSync();
        return res;
      }

      if (method !== 'GET' || res.status !== 200) {
        return res;
      }
      const ctype = (res.headers.get('content-type') || '').toLowerCase();
      if (!ctype.includes('application/json')) {
        return res;
      }

      if (apiPath === '/api/nodes') {
        res.clone().json().then(list => {
          recordSbNodes(list);
          scheduleDomSync();
        }).catch(() => {});
        return res;
      }

      if (apiPath === '/api/singbox/users') {
        res.clone().json().then(list => {
          recordSbUsers(list);
          scheduleDomSync();
        }).catch(() => {});
        return res;
      }

      if (apiPath === '/api/routes') {
        try {
          const list = await res.clone().json();
          if (!Array.isArray(list)) return res;
          const tombstones = getActiveTombstones();
          let changed = false;
          const filtered = [];
          const seenSlugs = new Set();
          const seenIds = new Set();
          for (const item of list) {
            const rid = Number(item?.id);
            if (tombstones && tombstones.has(rid)) {
              changed = true;
              continue;
            }
            filtered.push(item);
            recordRouteMeta(item);
            if (Number.isSafeInteger(rid) && rid > 0) seenIds.add(rid);
            if (typeof item?.slug === 'string' && item.slug.trim()) {
              seenSlugs.add(item.slug.trim());
            }
          }
          for (const [s, meta] of Array.from(slugToRoute.entries())) {
            if (!seenSlugs.has(s) && !seenIds.has(meta.id)) {
              slugToRoute.delete(s);
            }
          }
          for (const idKey of Array.from(idToRoute.keys())) {
            if (!seenIds.has(idKey)) {
              idToRoute.delete(idKey);
            }
          }
          scheduleDomSync();
          return changed ? buildJsonResponse(res, filtered) : res;
        } catch {
          return res;
        }
      }

      const tombstones = getActiveTombstones();
      if (!tombstones || tombstones.size === 0) {
        return res;
      }

      if (apiPath === '/api/status' || apiPath === '/api/quotas') {
        try {
          const arr = await res.clone().json();
          if (!Array.isArray(arr)) return res;
          const filtered = arr.filter(item => !tombstones.has(Number(item?.route_id)));
          return filtered.length !== arr.length ? buildJsonResponse(res, filtered) : res;
        } catch {
          return res;
        }
      }

      if (apiPath === '/api/traffic') {
        try {
          const mapObj = await res.clone().json();
          if (!mapObj || typeof mapObj !== 'object' || Array.isArray(mapObj)) return res;
          let changed = false;
          for (const tid of tombstones) {
            const k = String(tid);
            if (Object.prototype.hasOwnProperty.call(mapObj, k)) {
              delete mapObj[k];
              changed = true;
            }
          }
          return changed ? buildJsonResponse(res, mapObj) : res;
        } catch {
          return res;
        }
      }

      if (apiPath === '/api/online-ips') {
        try {
          const payload = await res.clone().json();
          if (!payload || typeof payload !== 'object' || !payload.routes || typeof payload.routes !== 'object') {
            return res;
          }
          let changed = false;
          for (const tid of tombstones) {
            const k = String(tid);
            if (Object.prototype.hasOwnProperty.call(payload.routes, k)) {
              delete payload.routes[k];
              changed = true;
            }
          }
          return changed ? buildJsonResponse(res, payload) : res;
        } catch {
          return res;
        }
      }

      return res;
    };
  }

  // 5. React 19 safe DOM dataset synchronization across card, compact & list views.
  function extractSlugFromItem(itemEl) {
    const titleEl = itemEl.querySelector('.has-detail[title^="节点上的标识："]');
    if (!titleEl) return '';
    const rawTitle = titleEl.getAttribute('title') || '';
    const match = /^节点上的标识：([^\r\n]+)/.exec(rawTitle);
    return match ? match[1].trim() : '';
  }

  function extractHealthFromItem(itemEl, routeMeta) {
    const dot = itemEl.querySelector('.route-dot');
    if (dot) {
      if (dot.classList.contains('off')) return 'off';
      if (dot.classList.contains('down')) return 'down';
      if (dot.classList.contains('ok')) return 'ok';
      if (dot.classList.contains('unknown')) return 'unknown';
    }
    if (routeMeta && !routeMeta.enabled) return 'off';
    return 'unknown';
  }

  function setOrDeleteDataset(el, key, value) {
    if (!el) return;
    if (value) {
      if (el.dataset[key] !== value) el.dataset[key] = value;
    } else if (Object.prototype.hasOwnProperty.call(el.dataset, key)) {
      delete el.dataset[key];
    }
  }

  function syncTopSaveBanner(root) {
    const banner = root.querySelector(':scope > .banner');
    if (!banner) return;
    const bodyEl = banner.querySelector('.banner-body');
    if (!bodyEl) return;

    const rawText = (bodyEl.textContent || '').trim();
    const now = Date.now();
    if (recentSaveState && now - recentSaveState.at > SAVE_BANNER_TTL_MS) {
      recentSaveState = null;
    }

    const asksManualDeploy = rawText.includes('已创建，请执行下发') || rawText.includes('已更新，记得重新下发');
    const matchesRecentRenameTrap = Boolean(
      recentSaveState &&
      rawText.includes('已更新（仅名称变更') &&
      (recentSaveState.phase === 'syncing' || syncingIds.has(recentSaveState.routeId))
    );

    if (!asksManualDeploy && !matchesRecentRenameTrap) {
      setOrDeleteDataset(banner, 'pulseBannerTone', '');
      setOrDeleteDataset(bodyEl, 'pulseBodyText', '');
      return;
    }

    if (recentSaveState) {
      const rname = recentSaveState.routeName;
      if (syncingIds.has(recentSaveState.routeId) || recentSaveState.phase === 'syncing') {
        setOrDeleteDataset(banner, 'pulseBannerTone', 'syncing');
        setOrDeleteDataset(bodyEl, 'pulseBodyText', `链路 ${rname} 已保存，正在自动同步下发转发规则…`);
        return;
      }
      if (recentSaveState.phase === 'err') {
        setOrDeleteDataset(banner, 'pulseBannerTone', 'err');
        setOrDeleteDataset(bodyEl, 'pulseBodyText', recentSaveState.message);
        return;
      }
      if (recentSaveState.phase === 'ok') {
        setOrDeleteDataset(banner, 'pulseBannerTone', 'ok');
        setOrDeleteDataset(bodyEl, 'pulseBodyText', recentSaveState.message || `链路 ${rname} 已自动下发并生效`);
        return;
      }
    }

    const fallbackText = rawText
      .replace('已创建，请执行下发', '已保存，正在后台自动同步转发规则…')
      .replace('已更新，记得重新下发', '已更新，正在后台自动同步转发规则…');
    setOrDeleteDataset(banner, 'pulseBannerTone', syncingIds.size > 0 ? 'syncing' : 'ok');
    setOrDeleteDataset(bodyEl, 'pulseBodyText', fallbackText);
  }

  function syncAllDom() {
    domSyncRaf = 0;
    syncRoutesDom();
    syncSingBoxDom();
  }

  // 6. Sing-box IPv6 / dual-stack / NAT controls & batch management portal.
  function matchSbUserFromElement(el) {
    if (!el) return null;
    const h3 = el.querySelector('.sb-card-title h3');
    const codeEl = el.querySelector('.sb-where code');
    if (!h3 || !codeEl) return null;
    const name = (h3.textContent || '').trim();
    const portText = (codeEl.textContent || '').trim().replace(/^:/, '');
    const port = Number(portText);
    if (!name || !Number.isInteger(port) || port <= 0) return null;
    return sbUsersByKey.get(`${name}\0${port}`) || null;
  }

  function getVisibleManagedUserIds(sbRoot) {
    if (!sbRoot) return [];
    const out = [];
    const seen = new Set();
    const els = sbRoot.querySelectorAll('.sb-card, .sb-lane');
    for (const el of els) {
      const uid = Number(el.dataset.pulseSbId || 0) || (matchSbUserFromElement(el)?.id || 0);
      if (uid > 0 && !seen.has(uid)) {
        seen.add(uid);
        out.push(uid);
      }
    }
    return out;
  }

  function shortenIpPreview(addr, fallback) {
    const s = typeof addr === 'string' ? addr.trim() : '';
    if (!s) return fallback;
    if (s.length <= 24) return s;
    return s.slice(0, 11) + '…' + s.slice(-9);
  }

  function resolveActiveCreateNode(modalEl) {
    const activeBtn = modalEl.querySelector('.choice-grid.machines button.active .choice-name');
    const name = activeBtn ? (activeBtn.textContent || '').trim() : '';
    if (name && sbNodesByName.has(name)) return sbNodesByName.get(name);
    for (const n of sbNodesById.values()) return n;
    return null;
  }

  function buildFamilyInjectorDom(draft, getNodeFn) {
    const wrap = document.createElement('div');
    wrap.className = 'pulse-sb-family-box';
    wrap.dataset.pulseInjected = '1';

    const label = document.createElement('span');
    label.className = 'field-label';
    label.textContent = '入口地址族';

    const grid = document.createElement('div');
    grid.className = 'pulse-sb-family-grid';
    grid.setAttribute('role', 'radiogroup');
    grid.setAttribute('aria-label', '入口地址族');

    const specs = [
      { id: 'ipv4', title: 'IPv4 节点', key: 'v4' },
      { id: 'ipv6', title: 'IPv6 节点', key: 'v6' },
      { id: 'dual', title: '双栈 (v4 + v6)', key: 'dual' },
    ];
    for (const sp of specs) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'pulse-sb-fam-btn';
      btn.dataset.fam = sp.id;
      btn.setAttribute('role', 'radio');
      const strong = document.createElement('strong');
      strong.textContent = sp.title;
      const sub = document.createElement('small');
      sub.className = 'pulse-sb-fam-sub';
      btn.append(strong, sub);
      btn.addEventListener('click', () => {
        draft.address_family = sp.id;
        draft.familyTouched = true;
        refreshFamilyInjectorDom(wrap, draft, getNodeFn());
      });
      grid.appendChild(btn);
    }

    const natDetails = document.createElement('details');
    natDetails.className = 'pulse-sb-nat-details';
    if (draft.public_host || draft.public_port) natDetails.open = true;

    const summary = document.createElement('summary');
    summary.textContent = '自定义公网入口 / NAT 外部端口（直连无需填写）';

    const natGrid = document.createElement('div');
    natGrid.className = 'pulse-sb-nat-grid';

    const hostLabel = document.createElement('label');
    hostLabel.textContent = '公网入口地址（IPv6 / IPv4 / 域名）';
    const hostInput = document.createElement('input');
    hostInput.type = 'text';
    hostInput.className = 'pulse-sb-pubhost-in';
    hostInput.placeholder = '留空自动使用所选机器的公网 IP';
    hostInput.autocomplete = 'off';
    hostInput.spellcheck = false;
    hostInput.value = draft.public_host || '';
    hostInput.addEventListener('input', () => {
      draft.public_host = hostInput.value;
      refreshFamilyInjectorDom(wrap, draft, getNodeFn());
    });
    hostLabel.appendChild(hostInput);

    const portLabel = document.createElement('label');
    portLabel.textContent = '外部公网端口（NAT 映射）';
    const portInput = document.createElement('input');
    portInput.type = 'number';
    portInput.min = '1';
    portInput.max = '65535';
    portInput.className = 'pulse-sb-pubport-in';
    portInput.placeholder = '留空与本机监听端口一致';
    portInput.value = draft.public_port || '';
    portInput.addEventListener('input', () => {
      draft.public_port = portInput.value;
    });
    portLabel.appendChild(portInput);

    natGrid.append(hostLabel, portLabel);
    natDetails.append(summary, natGrid);

    const hint = document.createElement('p');
    hint.className = 'pulse-sb-fam-hint';

    wrap.append(label, grid, hint, natDetails);
    return wrap;
  }

  function setTextIfChanged(el, val) {
    const s = String(val ?? '');
    if (el && el.textContent !== s) el.textContent = s;
  }

  function setClassFlag(el, cls, on) {
    const want = Boolean(on);
    if (el && el.classList.contains(cls) !== want) el.classList.toggle(cls, want);
  }

  function setAttrIfChanged(el, name, val) {
    const s = String(val ?? '');
    if (el && el.getAttribute(name) !== s) el.setAttribute(name, s);
  }

  function refreshFamilyInjectorDom(wrap, draft, node) {
    if (!wrap) return;
    const v4 = node ? (node.resolved_ipv4 || node.host || '') : '';
    const v6 = node ? (node.resolved_ipv6 || '') : '';
    const customHost = (draft.public_host || '').trim();

    const btns = wrap.querySelectorAll('.pulse-sb-fam-btn');
    for (const btn of btns) {
      const fam = btn.dataset.fam;
      const isAct = draft.address_family === fam;
      setClassFlag(btn, 'active', isAct);
      setAttrIfChanged(btn, 'aria-checked', isAct ? 'true' : 'false');
      const sub = btn.querySelector('.pulse-sb-fam-sub');
      if (sub) {
        if (fam === 'ipv4') {
          setTextIfChanged(sub, customHost && draft.address_family === 'ipv4'
            ? shortenIpPreview(customHost, '自定义入口')
            : shortenIpPreview(v4, '无公网 IPv4'));
        } else if (fam === 'ipv6') {
          setTextIfChanged(sub, customHost && draft.address_family === 'ipv6'
            ? shortenIpPreview(customHost, '自定义入口')
            : shortenIpPreview(v6, '无公网 IPv6'));
        } else {
          setTextIfChanged(sub, (v4 && v6) ? '订阅同时输出 v4 + v6' : '需机器具备双栈或域名');
        }
      }
    }

    const hint = wrap.querySelector('.pulse-sb-fam-hint');
    if (hint) {
      if (draft.address_family === 'ipv6' && !v6 && !customHost) {
        setTextIfChanged(hint, '提示：当前机器暂未检测到公网 IPv6，请换选带 IPv6 的机器或展开下方填写映射公网 IPv6 / 域名。');
        setOrDeleteDataset(hint, 'tone', 'warn');
      } else if (draft.address_family === 'ipv6') {
        setTextIfChanged(hint, '客户端连接与订阅链接将直接使用 [IPv6]:端口（服务端双栈监听并支持 IPv4 / IPv6 目标访问）。');
        setOrDeleteDataset(hint, 'tone', 'ok');
      } else if (draft.address_family === 'dual') {
        setTextIfChanged(hint, '导出支持一键切换 IPv4 / IPv6；加入客户端订阅时将自动生成 IPv4 与 IPv6 两条节点。');
        setOrDeleteDataset(hint, 'tone', 'ok');
      } else {
        setTextIfChanged(hint, '默认使用机器公网 IPv4 作为连接入口；NAT 机器可展开下方分别指定公网地址与外部映射端口。');
        setOrDeleteDataset(hint, 'tone', '');
      }
    }
  }

  function syncSingBoxDialogs(sbRoot) {
    const modals = document.querySelectorAll('.modal-backdrop, .modal, [role="dialog"]');
    let createModal = null;
    let editModal = null;
    for (const m of modals) {
      if (!sbRoot && !document.querySelector('.singbox-management')) break;
      const h2 = m.querySelector('h2, .modal-title');
      const titleTxt = h2 ? (h2.textContent || '').trim() : '';
      if (titleTxt === '创建节点' && m.querySelector('.choice-grid.machines')) {
        createModal = m;
      } else if (titleTxt === '编辑节点' && m.querySelector('form.dialog-form')) {
        editModal = m;
      }
    }

    if (!createModal) {
      if (sbCreateDraft.open) {
        sbCreateDraft.open = false;
        sbCreateDraft.nodeId = 0;
        sbCreateDraft.familyTouched = false;
        sbCreateDraft.address_family = 'ipv4';
        sbCreateDraft.public_host = '';
        sbCreateDraft.public_port = '';
      }
    } else {
      const curNode = resolveActiveCreateNode(createModal);
      const curNid = curNode ? curNode.id : 0;
      if (!sbCreateDraft.open) {
        sbCreateDraft.open = true;
        sbCreateDraft.nodeId = curNid;
        sbCreateDraft.familyTouched = false;
        sbCreateDraft.public_host = '';
        sbCreateDraft.public_port = '';
        sbCreateDraft.address_family = (curNode && !curNode.resolved_ipv4 && curNode.resolved_ipv6) ? 'ipv6' : 'ipv4';
      } else if (curNid && curNid !== sbCreateDraft.nodeId) {
        sbCreateDraft.nodeId = curNid;
        if (!sbCreateDraft.familyTouched && curNode) {
          sbCreateDraft.address_family = (!curNode.resolved_ipv4 && curNode.resolved_ipv6) ? 'ipv6' : 'ipv4';
        }
      }
      const machineGrid = createModal.querySelector('.choice-grid.machines');
      const machineField = machineGrid ? machineGrid.parentElement : null;
      if (machineField) {
        let box = machineField.querySelector(':scope > .pulse-sb-family-box');
        if (!box) {
          box = buildFamilyInjectorDom(sbCreateDraft, () => resolveActiveCreateNode(createModal));
          machineField.appendChild(box);
        }
        refreshFamilyInjectorDom(box, sbCreateDraft, curNode);
      }
    }

    if (!editModal) {
      if (sbEditDraft.open) {
        sbEditDraft.open = false;
        sbEditDraft.userId = 0;
      }
    } else {
      let targetUser = sbLastClickedEditUserId ? sbUsersById.get(sbLastClickedEditUserId) : null;
      if (!targetUser) {
        const subEl = editModal.querySelector('.modal-head p, .modal-subtitle');
        const subTxt = subEl ? (subEl.textContent || '') : '';
        const portMatch = /:\s*([0-9]{1,5})\s*$/.exec(subTxt);
        const nameIn = editModal.querySelector('form.dialog-form input');
        const curName = nameIn ? (nameIn.value || '').trim() : '';
        if (portMatch && curName) {
          targetUser = sbUsersByKey.get(`${curName}\0${Number(portMatch[1])}`) || null;
        }
      }
      const uid = targetUser ? Number(targetUser.id) : 0;
      if (uid > 0 && (!sbEditDraft.open || sbEditDraft.userId !== uid)) {
        sbEditDraft.open = true;
        sbEditDraft.userId = uid;
        sbEditDraft.address_family = targetUser.address_family || 'ipv4';
        sbEditDraft.public_host = targetUser.public_host || '';
        sbEditDraft.public_port = targetUser.public_port ? String(targetUser.public_port) : '';
      }
      if (uid > 0) {
        const grids = editModal.querySelectorAll('form.dialog-form > .advanced-grid.two');
        const anchorGrid = grids.length > 1 ? grids[1] : grids[0];
        const ownerNode = targetUser ? (sbNodesById.get(Number(targetUser.node_id)) || null) : null;
        if (anchorGrid) {
          let box = anchorGrid.querySelector(':scope > .pulse-sb-family-box');
          if (!box) {
            box = buildFamilyInjectorDom(sbEditDraft, () => ownerNode);
            box.classList.add('in-edit-grid');
            anchorGrid.appendChild(box);
          }
          refreshFamilyInjectorDom(box, sbEditDraft, ownerNode);
        }
      }
    }
  }

  function ensureSbPortal() {
    let portal = document.getElementById('pulse-sb-portal');
    if (!portal && document.body) {
      portal = document.createElement('div');
      portal.id = 'pulse-sb-portal';
      document.body.appendChild(portal);
    }
    return portal;
  }

  function triggerSingBoxRefresh() {
    const refreshBtn = document.querySelector('.singbox-management .sb-section-head button[aria-label="刷新"]');
    if (refreshBtn) {
      refreshBtn.click();
    }
  }

  async function runSingBoxBatchRequest(payload, summaryVerb) {
    if (!origFetch) return false;
    const prefix = getMountPrefix();
    const res = await origFetch(`${prefix}/api/pulse-singbox/batch`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    let data = null;
    try {
      data = await res.json();
    } catch {
      data = null;
    }
    if (!res.ok) {
      throw new Error((data && data.error) ? String(data.error) : `${summaryVerb}请求失败 (${res.status})`);
    }
    const okCnt = Number(data?.succeeded_count || 0);
    const skipCnt = Number(data?.skipped_count || 0);
    const failCnt = Number(data?.failed_count || 0);
    if (payload.action === 'delete' && Array.isArray(data?.succeeded)) {
      for (const id of data.succeeded) sbSelectedIds.delete(Number(id));
    }
    triggerSingBoxRefresh();
    const parts = [`成功 ${okCnt} 个`];
    if (skipCnt > 0) {
      const firstReason = data?.skipped?.[0]?.reason ? `（${data.skipped[0].reason}）` : '';
      parts.push(`跳过 ${skipCnt} 个${firstReason}`);
    }
    if (failCnt > 0) {
      const firstErr = data?.failed?.[0]?.error ? `（${data.failed[0].error}）` : '';
      parts.push(`失败 ${failCnt} 个${firstErr}`);
    }
    const msg = `${summaryVerb}完成：${parts.join('，')}。`;
    notifyParent(failCnt > 0 ? 'warn' : 'info', msg);
    return failCnt === 0;
  }

  function openSbBatchDialog(kind) {
    if (sbSelectedIds.size === 0) return;
    const nowPlus30 = new Date(Date.now() + 30 * 86400000 - new Date().getTimezoneOffset() * 60000)
      .toISOString()
      .slice(0, 16);
    sbBatchDialog = {
      kind,
      mode: kind === 'expiry' ? 'extend' : (kind === 'reduce' ? 'reduce' : 'default'),
      days: '30',
      applyPermanent: false,
      expiryLocal: nowPlus30,
      gb: '100',
      busy: false,
      error: '',
    };
    renderSbPortal(document.querySelector('.singbox-management'));
  }

  function closeSbBatchDialog() {
    if (sbBatchDialog && sbBatchDialog.busy) return;
    sbBatchDialog = null;
    renderSbPortal(document.querySelector('.singbox-management'));
  }

  async function submitSbBatchDialog() {
    if (!sbBatchDialog || sbBatchDialog.busy || sbSelectedIds.size === 0) return;
    const ids = Array.from(sbSelectedIds);
    const d = sbBatchDialog;
    let payload = null;
    let verb = '批量操作';

    if (d.kind === 'delete') {
      payload = { user_ids: ids, action: 'delete' };
      verb = '批量删除节点';
    } else if (d.kind === 'reset') {
      payload = { user_ids: ids, action: 'reset_usage' };
      verb = '批量清零已用流量';
    } else if (d.kind === 'expiry') {
      if (d.mode === 'extend') {
        const days = Number(d.days);
        if (!Number.isFinite(days) || days === 0 || Math.abs(days) > 3650) {
          d.error = '请输入 -3650 到 +3650 之间的非零天数';
          renderSbPortal(document.querySelector('.singbox-management'));
          return;
        }
        payload = {
          user_ids: ids,
          action: 'extend_expiry',
          days_delta: days,
          apply_to_permanent: Boolean(d.applyPermanent),
        };
        verb = days > 0 ? `批量顺延 ${days} 天` : `批量缩短 ${Math.abs(days)} 天`;
      } else if (d.mode === 'date') {
        const ts = Date.parse(d.expiryLocal);
        if (!d.expiryLocal || !Number.isFinite(ts) || ts <= Date.now()) {
          d.error = '请选择未来的到期时间';
          renderSbPortal(document.querySelector('.singbox-management'));
          return;
        }
        payload = {
          user_ids: ids,
          action: 'set_expiry',
          expires_at: new Date(ts).toISOString(),
        };
        verb = '批量设置到期时间';
      } else {
        payload = { user_ids: ids, action: 'set_expiry', permanent: true };
        verb = '批量设为永久有效';
      }
    } else if (d.kind === 'top_up') {
      const gb = Number(d.gb);
      if (!Number.isFinite(gb) || gb <= 0) {
        d.error = '请输入大于 0 的流量额度（GB）';
        renderSbPortal(document.querySelector('.singbox-management'));
        return;
      }
      payload = { user_ids: ids, action: 'top_up', bytes: Math.round(gb * 1024 ** 3) };
      verb = `批量加量 ${gb} GB`;
    } else if (d.kind === 'reduce') {
      const gb = Number(d.gb);
      if (d.mode === 'set_quota') {
        if (!Number.isFinite(gb) || gb < 0) {
          d.error = '请输入大于或等于 0 的周期总额度（0 表示不限流量）';
          renderSbPortal(document.querySelector('.singbox-management'));
          return;
        }
        payload = { user_ids: ids, action: 'set_quota', bytes: Math.round(gb * 1024 ** 3) };
        verb = gb === 0 ? '批量设为不限流量' : `批量重设周期额度为 ${gb} GB`;
      } else {
        if (!Number.isFinite(gb) || gb <= 0) {
          d.error = '请输入大于 0 的扣减额度（GB）';
          renderSbPortal(document.querySelector('.singbox-management'));
          return;
        }
        payload = { user_ids: ids, action: 'reduce_quota', bytes: Math.round(gb * 1024 ** 3) };
        verb = `批量减量 ${gb} GB`;
      }
    }

    if (!payload) return;
    d.busy = true;
    d.error = '';
    renderSbPortal(document.querySelector('.singbox-management'));
    try {
      await runSingBoxBatchRequest(payload, verb);
      sbBatchDialog = null;
      if (payload.action === 'delete' && sbSelectedIds.size === 0) {
        sbBatchMode = false;
      }
    } catch (err) {
      d.error = err instanceof Error ? err.message : String(err);
    } finally {
      if (sbBatchDialog) sbBatchDialog.busy = false;
      scheduleDomSync();
    }
  }

  async function runDirectSbBatchAction(action, verb) {
    if (sbSelectedIds.size === 0) return;
    try {
      await runSingBoxBatchRequest({ user_ids: Array.from(sbSelectedIds), action }, verb);
    } catch (err) {
      notifyParent('error', err instanceof Error ? err.message : String(err));
    }
    scheduleDomSync();
  }

  function renderSbPortal(sbRoot) {
    const active = Boolean(sbRoot) && (sbBatchMode || sbSelectedIds.size > 0);
    if (!active) {
      sbBatchDialog = null;
      const existingPortal = document.getElementById('pulse-sb-portal');
      if (existingPortal) {
        setOrDeleteDataset(existingPortal, 'renderSig', '');
        if (existingPortal.childNodes.length > 0) existingPortal.replaceChildren();
      }
      return;
    }

    const portal = ensureSbPortal();
    if (!portal) return;

    const visibleIds = getVisibleManagedUserIds(sbRoot);
    const selCount = sbSelectedIds.size;
    const allVisibleSelected = visibleIds.length > 0 && visibleIds.every(id => sbSelectedIds.has(id));
    const dialogState = sbBatchDialog
      ? [sbBatchDialog.kind, sbBatchDialog.mode, sbBatchDialog.busy, sbBatchDialog.error]
      : null;
    const nextSig = JSON.stringify([selCount, visibleIds, allVisibleSelected, dialogState]);

    if (portal.dataset.renderSig === nextSig) {
      return;
    }

    // Preserve focus inside batch modal inputs when only selection counters change behind an open modal.
    const prevDialogSig = portal.dataset.dialogSig || '';
    const nextDialogSig = dialogState ? JSON.stringify(dialogState) : '';
    if (sbBatchDialog && portal.querySelector('.pulse-sb-modal-backdrop') && prevDialogSig === nextDialogSig) {
      const countEl = portal.querySelector('.pulse-sb-bar-count');
      setTextIfChanged(countEl, `已选 ${selCount} 个节点`);
      portal.dataset.renderSig = nextSig;
      return;
    }

    portal.dataset.renderSig = nextSig;
    portal.dataset.dialogSig = nextDialogSig;
    portal.replaceChildren();

    const bar = document.createElement('div');
    bar.className = 'pulse-sb-batch-bar';
    bar.setAttribute('role', 'toolbar');
    bar.setAttribute('aria-label', '代理节点批量操作');

    const left = document.createElement('div');
    left.className = 'pulse-sb-bar-left';
    const countBadge = document.createElement('strong');
    countBadge.className = 'pulse-sb-bar-count';
    countBadge.textContent = `已选 ${selCount} 个节点`;

    const btnAll = document.createElement('button');
    btnAll.type = 'button';
    btnAll.className = 'btn sm ghost';
    btnAll.textContent = allVisibleSelected ? '取消全选' : `全选当前 (${visibleIds.length})`;
    btnAll.disabled = visibleIds.length === 0;
    btnAll.addEventListener('click', () => {
      if (allVisibleSelected) {
        for (const id of visibleIds) sbSelectedIds.delete(id);
      } else {
        for (const id of visibleIds) sbSelectedIds.add(id);
      }
      scheduleDomSync();
    });

    const btnInvert = document.createElement('button');
    btnInvert.type = 'button';
    btnInvert.className = 'btn sm ghost';
    btnInvert.textContent = '反选';
    btnInvert.disabled = visibleIds.length === 0;
    btnInvert.addEventListener('click', () => {
      for (const id of visibleIds) {
        if (sbSelectedIds.has(id)) sbSelectedIds.delete(id);
        else sbSelectedIds.add(id);
      }
      scheduleDomSync();
    });

    const btnExit = document.createElement('button');
    btnExit.type = 'button';
    btnExit.className = 'btn sm ghost';
    btnExit.textContent = '退出批量';
    btnExit.addEventListener('click', () => {
      sbSelectedIds.clear();
      sbBatchMode = false;
      sbBatchDialog = null;
      scheduleDomSync();
    });

    left.append(countBadge, btnAll, btnInvert, btnExit);

    const right = document.createElement('div');
    right.className = 'pulse-sb-bar-actions';
    const actions = [
      { label: '批量延期', act: () => openSbBatchDialog('expiry') },
      { label: '批量加量', act: () => openSbBatchDialog('top_up') },
      { label: '批量减量', act: () => openSbBatchDialog('reduce') },
      { label: '清零流量', act: () => openSbBatchDialog('reset') },
      { label: '批量开启', act: () => void runDirectSbBatchAction('enable', '批量开启节点') },
      { label: '批量关闭', act: () => void runDirectSbBatchAction('disable', '批量关闭节点') },
      { label: '一键删除', danger: true, act: () => openSbBatchDialog('delete') },
    ];
    for (const item of actions) {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = item.danger ? 'btn sm pulse-sb-danger-btn' : 'btn sm';
      b.textContent = item.label;
      b.disabled = selCount === 0;
      b.addEventListener('click', item.act);
      right.appendChild(b);
    }

    bar.append(left, right);
    portal.appendChild(bar);

    if (sbBatchDialog) {
      portal.appendChild(buildSbBatchModalDom(sbBatchDialog));
    }
  }

  function buildSbBatchModalDom(d) {
    const backdrop = document.createElement('div');
    backdrop.className = 'pulse-sb-modal-backdrop';
    backdrop.addEventListener('click', e => {
      if (e.target === backdrop) closeSbBatchDialog();
    });

    const card = document.createElement('div');
    card.className = 'pulse-sb-modal';
    card.setAttribute('role', 'dialog');
    card.setAttribute('aria-modal', 'true');

    const selectedNames = Array.from(sbSelectedIds)
      .map(id => sbUsersById.get(id)?.name || `#${id}`)
      .slice(0, 4);
    const previewNames = selectedNames.join('、') + (sbSelectedIds.size > 4 ? ` 等 ${sbSelectedIds.size} 个节点` : `（共 ${sbSelectedIds.size} 个节点）`);

    const titles = {
      delete: '确认批量删除代理节点？',
      reset: '确认批量清零已用流量？',
      expiry: '批量修改连接有效期',
      top_up: '批量增加本周期流量额度',
      reduce: '批量减少或重设流量额度',
    };

    const head = document.createElement('div');
    head.className = 'pulse-sb-modal-head';
    const h3 = document.createElement('h3');
    h3.textContent = titles[d.kind] || '批量操作';
    const sub = document.createElement('p');
    sub.textContent = `目标对象：${previewNames}`;
    head.append(h3, sub);
    card.appendChild(head);

    if (d.error) {
      const errBox = document.createElement('div');
      errBox.className = 'pulse-sb-modal-err';
      errBox.textContent = d.error;
      card.appendChild(errBox);
    }

    const body = document.createElement('div');
    body.className = 'pulse-sb-modal-body';

    if (d.kind === 'delete') {
      const p = document.createElement('p');
      p.textContent = '将并发停止并删除所选节点在各机器上的独立 sing-box 服务、防火墙计费规则与面板记录，此操作不可撤销。';
      body.appendChild(p);
    } else if (d.kind === 'reset') {
      const p = document.createElement('p');
      p.textContent = '将清零所选节点本周期的已用流量（额度上限与到期时间保持不变；因流量耗尽停机的节点将自动恢复启动）。';
      body.appendChild(p);
    } else if (d.kind === 'expiry') {
      const seg = document.createElement('div');
      seg.className = 'pulse-sb-seg';
      for (const [mKey, mLabel] of [['extend', '顺延 / 增减天数'], ['date', '统一指定到期日'], ['permanent', '统一设为永久']]) {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = d.mode === mKey ? 'active' : '';
        b.textContent = mLabel;
        b.addEventListener('click', () => {
          d.mode = mKey;
          d.error = '';
          portalForceRebuild();
        });
        seg.appendChild(b);
      }
      body.appendChild(seg);

      if (d.mode === 'extend') {
        const presets = document.createElement('div');
        presets.className = 'pulse-sb-presets';
        const dayInput = document.createElement('input');
        dayInput.type = 'number';
        dayInput.step = 'any';
        dayInput.value = d.days;
        dayInput.placeholder = '正数顺延，负数缩短';
        dayInput.addEventListener('input', () => {
          d.days = dayInput.value;
          syncPresetHighlight(presets, d.days);
        });

        for (const [val, lbl] of [['7', '+7 天'], ['30', '+30 天'], ['90', '+90 天'], ['180', '+180 天'], ['365', '+1 年'], ['-7', '-7 天'], ['-30', '-30 天']]) {
          const pb = document.createElement('button');
          pb.type = 'button';
          pb.dataset.val = val;
          pb.className = d.days === val ? 'active' : '';
          pb.textContent = lbl;
          pb.addEventListener('click', () => {
            d.days = val;
            dayInput.value = val;
            syncPresetHighlight(presets, val);
          });
          presets.appendChild(pb);
        }
        const customRow = document.createElement('label');
        customRow.className = 'pulse-sb-field';
        const span = document.createElement('span');
        span.textContent = '增减天数（支持正数顺延、负数缩短）';
        customRow.append(span, dayInput);

        const permCheck = document.createElement('label');
        permCheck.className = 'pulse-sb-check-row';
        const chk = document.createElement('input');
        chk.type = 'checkbox';
        chk.checked = Boolean(d.applyPermanent);
        chk.addEventListener('change', () => { d.applyPermanent = chk.checked; });
        const chkTxt = document.createElement('span');
        chkTxt.textContent = '同时对当前「永久」节点生效（从现在起计算到期日）';
        permCheck.append(chk, chkTxt);

        const note = document.createElement('p');
        note.className = 'pulse-sb-note';
        note.textContent = '未过期节点在原到期时间上叠加；已过期节点从当前时间顺延并自动恢复启动。';
        body.append(presets, customRow, permCheck, note);
      } else if (d.mode === 'date') {
        const row = document.createElement('label');
        row.className = 'pulse-sb-field';
        const span = document.createElement('span');
        span.textContent = '新的到期日期与时间';
        const dtInput = document.createElement('input');
        dtInput.type = 'datetime-local';
        dtInput.value = d.expiryLocal;
        dtInput.addEventListener('input', () => { d.expiryLocal = dtInput.value; });
        row.append(span, dtInput);
        body.appendChild(row);
      } else {
        const p = document.createElement('p');
        p.className = 'pulse-sb-note';
        p.textContent = '将所选节点统一设为永久有效（之前因过期自动停机的节点将自动恢复启动）。';
        body.appendChild(p);
      }
    } else if (d.kind === 'top_up' || d.kind === 'reduce') {
      if (d.kind === 'reduce') {
        const seg = document.createElement('div');
        seg.className = 'pulse-sb-seg';
        for (const [mKey, mLabel] of [['reduce', '减少本周期额度 (-GB)'], ['set_quota', '统一重设周期总额度']]) {
          const b = document.createElement('button');
          b.type = 'button';
          b.className = d.mode === mKey ? 'active' : '';
          b.textContent = mLabel;
          b.addEventListener('click', () => {
            d.mode = mKey;
            d.error = '';
            portalForceRebuild();
          });
          seg.appendChild(b);
        }
        body.appendChild(seg);
      }
      const presets = document.createElement('div');
      presets.className = 'pulse-sb-presets';
      const gbInput = document.createElement('input');
      gbInput.type = 'number';
      gbInput.min = d.mode === 'set_quota' ? '0' : '1';
      gbInput.step = 'any';
      gbInput.value = d.gb;
      gbInput.addEventListener('input', () => {
        d.gb = gbInput.value;
        syncPresetHighlight(presets, d.gb);
      });

      const presetList = d.mode === 'set_quota'
        ? [['0', '不限流量'], ['50', '50 GB'], ['100', '100 GB'], ['200', '200 GB'], ['500', '500 GB'], ['1024', '1 TB']]
        : [['10', '10 GB'], ['50', '50 GB'], ['100', '100 GB'], ['200', '200 GB'], ['500', '500 GB'], ['1024', '1 TB']];
      for (const [val, lbl] of presetList) {
        const pb = document.createElement('button');
        pb.type = 'button';
        pb.dataset.val = val;
        pb.className = d.gb === val ? 'active' : '';
        pb.textContent = lbl;
        pb.addEventListener('click', () => {
          d.gb = val;
          gbInput.value = val;
          syncPresetHighlight(presets, val);
        });
        presets.appendChild(pb);
      }
      const field = document.createElement('label');
      field.className = 'pulse-sb-field';
      const span = document.createElement('span');
      span.textContent = d.kind === 'top_up'
        ? '每个节点增加额度（GB）'
        : (d.mode === 'set_quota' ? '统一周期总额度（GB，填 0 为不限流量）' : '每个节点减少额度（GB）');
      field.append(span, gbInput);

      const note = document.createElement('p');
      note.className = 'pulse-sb-note';
      note.textContent = d.kind === 'top_up'
        ? '因流量耗尽暂停的节点在加量后将自动恢复启动；不限流量节点将自动跳过。'
        : (d.mode === 'set_quota'
          ? '直接改写所选节点的周期基础额度上限（不能低于该节点本周期已用流量）。'
          : '扣减本周期可用额度（若扣减后低于已用流量或原为不限额度，将安全跳过并提示）。');
      body.append(presets, field, note);
    }

    card.appendChild(body);

    const foot = document.createElement('div');
    foot.className = 'pulse-sb-modal-actions';
    const cancelBtn = document.createElement('button');
    cancelBtn.type = 'button';
    cancelBtn.className = 'btn ghost';
    cancelBtn.disabled = d.busy;
    cancelBtn.textContent = '取消';
    cancelBtn.addEventListener('click', closeSbBatchDialog);

    const okBtn = document.createElement('button');
    okBtn.type = 'button';
    okBtn.className = d.kind === 'delete' ? 'btn pulse-sb-danger-btn' : 'btn primary';
    okBtn.disabled = d.busy;
    okBtn.textContent = d.busy ? '执行中…' : (d.kind === 'delete' ? '确认全部删除' : '确认执行');
    okBtn.addEventListener('click', () => void submitSbBatchDialog());

    foot.append(cancelBtn, okBtn);
    card.appendChild(foot);
    backdrop.appendChild(card);
    return backdrop;
  }

  function syncPresetHighlight(container, val) {
    for (const b of container.querySelectorAll('button[data-val]')) {
      b.classList.toggle('active', b.dataset.val === String(val));
    }
  }

  function portalForceRebuild() {
    const portal = document.getElementById('pulse-sb-portal');
    if (portal) {
      portal.dataset.dialogSig = '';
      portal.dataset.renderSig = '';
    }
    renderSbPortal(document.querySelector('.singbox-management'));
  }

  function syncSingBoxDom() {
    const sbRoot = document.querySelector('.singbox-management');
    syncSingBoxDialogs(sbRoot);
    if (!sbRoot) {
      renderSbPortal(null);
      return;
    }

    const selecting = sbBatchMode || sbSelectedIds.size > 0;
    setOrDeleteDataset(sbRoot, 'pulseSbSelecting', selecting ? '1' : '');

    // Inject batch toggle button into the first managed section header.
    const firstSecHead = sbRoot.querySelector('.sb-section > .sb-section-head');
    if (firstSecHead && !firstSecHead.querySelector('.sb-section-toggle')) {
      let tools = firstSecHead.querySelector(':scope > .pulse-sb-head-tools');
      if (!tools) {
        tools = document.createElement('div');
        tools.className = 'pulse-sb-head-tools';
        tools.dataset.pulseInjected = '1';
        const modeBtn = document.createElement('button');
        modeBtn.type = 'button';
        modeBtn.className = 'btn primary pulse-sb-mode-toggle';
        const svgNs = 'http://www.w3.org/2000/svg';
        const ico = document.createElementNS(svgNs, 'svg');
        ico.setAttribute('width', '15');
        ico.setAttribute('height', '15');
        ico.setAttribute('viewBox', '0 0 24 24');
        ico.setAttribute('fill', 'none');
        ico.setAttribute('stroke', 'currentColor');
        ico.setAttribute('stroke-width', '2.1');
        ico.setAttribute('stroke-linecap', 'round');
        ico.setAttribute('stroke-linejoin', 'round');
        ico.setAttribute('aria-hidden', 'true');
        const rect = document.createElementNS(svgNs, 'rect');
        rect.setAttribute('x', '3');
        rect.setAttribute('y', '3');
        rect.setAttribute('width', '18');
        rect.setAttribute('height', '18');
        rect.setAttribute('rx', '4');
        const poly = document.createElementNS(svgNs, 'polyline');
        poly.setAttribute('points', '8.5 12.2 11 14.8 15.8 9.6');
        ico.append(rect, poly);
        const lbl = document.createElement('span');
        lbl.className = 'pulse-sb-mode-lbl';
        lbl.textContent = '批量选择';
        modeBtn.append(ico, lbl);
        modeBtn.addEventListener('click', () => {
          if (sbBatchMode || sbSelectedIds.size > 0) {
            sbBatchMode = false;
            sbSelectedIds.clear();
            sbBatchDialog = null;
          } else {
            sbBatchMode = true;
          }
          scheduleDomSync();
        });
        tools.appendChild(modeBtn);
        firstSecHead.appendChild(tools);
      }
      const modeBtn = tools.querySelector('.pulse-sb-mode-toggle');
      if (modeBtn) {
        const managedCount = sbRoot.querySelectorAll('.sb-card, .sb-lane').length;
        const shouldHide = managedCount === 0 && !selecting;
        if (modeBtn.hidden !== shouldHide) modeBtn.hidden = shouldHide;
        setClassFlag(modeBtn, 'active', selecting);
        const lblEl = modeBtn.querySelector('.pulse-sb-mode-lbl') || modeBtn;
        setTextIfChanged(
          lblEl,
          selecting
            ? (sbSelectedIds.size > 0 ? `退出批量 (${sbSelectedIds.size})` : '退出批量')
            : '批量选择'
        );
      }
    }

    const items = sbRoot.querySelectorAll('.sb-card, .sb-lane');
    for (const el of items) {
      const user = matchSbUserFromElement(el);
      if (!user) {
        setOrDeleteDataset(el, 'pulseSbId', '');
        setOrDeleteDataset(el, 'pulseSbSelected', '');
        continue;
      }
      const uid = Number(user.id);
      setOrDeleteDataset(el, 'pulseSbId', String(uid));
      setOrDeleteDataset(el, 'pulseSbSelected', sbSelectedIds.has(uid) ? '1' : '');

      const h3 = el.querySelector('.sb-card-title h3');
      if (h3) {
        const fam = user.address_family || 'ipv4';
        const pubPort = Number(user.public_port) || 0;
        const hasPortMap = pubPort > 0 && pubPort !== Number(user.port);
        let badge = '';
        let badgeTone = '';
        if (fam === 'ipv6') {
          badge = hasPortMap ? `IPv6 · 外:${pubPort}` : 'IPv6';
          badgeTone = 'v6';
        } else if (fam === 'dual') {
          badge = hasPortMap ? `双栈 · 外:${pubPort}` : '双栈';
          badgeTone = 'dual';
        } else if (hasPortMap) {
          badge = `NAT :${pubPort}`;
          badgeTone = 'nat';
        }
        setOrDeleteDataset(h3, 'pulseSbBadge', badge);
        setOrDeleteDataset(h3, 'pulseSbTone', badgeTone);
      }
    }

    renderSbPortal(sbRoot);
  }

  function syncRoutesDom() {
    domSyncRaf = 0;
    const root = document.querySelector('.routes-management');
    if (!root) return;

    syncTopSaveBanner(root);

    const tombstones = getActiveTombstones();
    const items = root.querySelectorAll('.route-card, .lane-row');
    for (const item of items) {
      const slug = extractSlugFromItem(item);
      const routeMeta = slug ? slugToRoute.get(slug) : null;
      const routeId = routeMeta ? routeMeta.id : 0;

      if (routeId && tombstones && tombstones.has(routeId)) {
        setOrDeleteDataset(item, 'pulseDeleting', '1');
        continue;
      }
      setOrDeleteDataset(item, 'pulseDeleting', '');

      const health = extractHealthFromItem(item, routeMeta);
      const isSyncing = Boolean(routeId && syncingIds.has(routeId));
      const errSummary = routeId ? (routeErrors.get(String(routeId)) || '') : '';

      const ticketState = item.querySelector('.ticket-state');
      const laneSub = item.querySelector('.lane-sub');
      const routeHead = item.querySelector('.route-head');

      setOrDeleteDataset(item, 'pulseSync', isSyncing ? 'applying' : '');
      setOrDeleteDataset(ticketState, 'pulseSync', isSyncing ? 'applying' : '');
      setOrDeleteDataset(laneSub, 'pulseSyncBadge', isSyncing ? '自动下发中…' : '');

      const showErrBadge = !isSyncing && Boolean(errSummary) && health !== 'off';
      setOrDeleteDataset(routeHead, 'pulseErrorBadge', showErrBadge ? '下发异常' : '');
      setOrDeleteDataset(laneSub, 'pulseErrorBadge', showErrBadge ? '下发异常' : '');

      const applyBtn = item.querySelector('.route-actions > .route-actions-main > button:first-child');
      if (!applyBtn) continue;

      const rawBtnText = (applyBtn.textContent || '').trim();
      if (rawBtnText.includes('处理中')) {
        setOrDeleteDataset(applyBtn, 'pulseApplyState', '');
        setOrDeleteDataset(applyBtn, 'pulseLabel', '');
        setOrDeleteDataset(applyBtn, 'pulseHasError', '');
        applyBtn.removeAttribute('aria-busy');
        continue;
      }

      if (isSyncing) {
        setOrDeleteDataset(applyBtn, 'pulseApplyState', 'syncing');
        setOrDeleteDataset(applyBtn, 'pulseLabel', '同步中…');
        setOrDeleteDataset(applyBtn, 'pulseHasError', '');
        applyBtn.setAttribute('aria-busy', 'true');
        applyBtn.setAttribute('title', '正在后台自动同步转发配置，请稍候…');
      } else if (health === 'off') {
        setOrDeleteDataset(applyBtn, 'pulseApplyState', 'stopped');
        setOrDeleteDataset(applyBtn, 'pulseLabel', '重下发');
        setOrDeleteDataset(applyBtn, 'pulseHasError', '');
        applyBtn.removeAttribute('aria-busy');
        applyBtn.setAttribute('title', '链路已停用，点「启动」恢复');
      } else if (health === 'ok' && !errSummary) {
        setOrDeleteDataset(applyBtn, 'pulseApplyState', 'synced');
        setOrDeleteDataset(applyBtn, 'pulseLabel', '重下发');
        setOrDeleteDataset(applyBtn, 'pulseHasError', '');
        applyBtn.removeAttribute('aria-busy');
        applyBtn.setAttribute('title', '转发规则已同步生效；点击可强制重新校验并同步远端配置');
      } else {
        setOrDeleteDataset(applyBtn, 'pulseApplyState', 'attention');
        setOrDeleteDataset(applyBtn, 'pulseLabel', errSummary || health === 'down' ? '重新同步' : '同步下发');
        setOrDeleteDataset(applyBtn, 'pulseHasError', errSummary ? '1' : '');
        applyBtn.removeAttribute('aria-busy');
        applyBtn.setAttribute(
          'title',
          errSummary ? `自动下发异常：${errSummary}（点击重试）` : '点击立即向各跳节点同步转发配置'
        );
      }
    }
  }

  function isButtonRouteSyncing(applyBtn) {
    if (!applyBtn) return false;
    if (applyBtn.dataset && applyBtn.dataset.pulseApplyState === 'syncing') return true;
    if (syncingIds.size === 0 || typeof applyBtn.closest !== 'function') return false;
    const itemEl = applyBtn.closest('.route-card, .lane-row');
    if (!itemEl) return false;
    const slug = extractSlugFromItem(itemEl);
    if (!slug) return false;
    const meta = slugToRoute.get(slug);
    return Boolean(meta && syncingIds.has(meta.id));
  }

  function scheduleDomSync() {
    if (!domSyncMicroQueued) {
      domSyncMicroQueued = true;
      enqueueMicrotask(() => {
        domSyncMicroQueued = false;
        syncAllDom();
      });
    }
    if (!domSyncRaf && typeof window.requestAnimationFrame === 'function') {
      let ranSync = false;
      const id = window.requestAnimationFrame(() => {
        ranSync = true;
        domSyncRaf = 0;
        syncAllDom();
      });
      if (!ranSync) {
        domSyncRaf = id || 1;
      }
    }
  }

  // Guard against duplicate clicks or Enter key presses while background auto-apply is active,
  // even before the first microtask/rAF stamps dataset.pulseApplyState onto newly mounted DOM.
  document.addEventListener(
    'click',
    function (e) {
      const target = e.target;
      if (!target || typeof target.closest !== 'function') return;
      const applyBtn = target.closest('.routes-management .route-actions-main > button:first-child');
      if (applyBtn && isButtonRouteSyncing(applyBtn)) {
        e.preventDefault();
        e.stopImmediatePropagation();
        return;
      }

      // Track which sing-box node's Edit button was clicked.
      const editBtn = target.closest('.singbox-management button[aria-label="编辑"]');
      if (editBtn) {
        const hostCard = editBtn.closest('.sb-card, .sb-lane');
        const uid = hostCard ? Number(hostCard.dataset.pulseSbId || 0) : 0;
        if (uid > 0) sbLastClickedEditUserId = uid;
      }

      // Re-sync create dialog family preview immediately when choosing a machine button.
      if (target.closest('.choice-grid.machines button')) {
        scheduleDomSync();
        return;
      }

      // Handle sing-box card/row selection in batch mode or top-left checkbox hit zone.
      const sbItem = target.closest('.singbox-management .sb-card[data-pulse-sb-id], .singbox-management .sb-lane[data-pulse-sb-id]');
      if (sbItem) {
        const uid = Number(sbItem.dataset.pulseSbId || 0);
        if (uid <= 0) return;
        const interactive = target.closest('button, a, input, select, textarea, summary, [role="switch"]');
        const rect = sbItem.getBoundingClientRect();
        const isLane = sbItem.classList.contains('sb-lane');
        const hitCheckboxZone = !interactive && (
          isLane
            ? (e.clientX - rect.left <= 36)
            : (e.clientX - rect.left <= 38 && e.clientY - rect.top <= 42)
        );
        const selecting = sbBatchMode || sbSelectedIds.size > 0;
        if (hitCheckboxZone || (selecting && !interactive)) {
          e.preventDefault();
          e.stopPropagation();
          if (sbSelectedIds.has(uid)) {
            sbSelectedIds.delete(uid);
          } else {
            sbSelectedIds.add(uid);
            sbBatchMode = true;
          }
          scheduleDomSync();
        }
      }
    },
    true
  );

  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && sbBatchDialog && !sbBatchDialog.busy) {
      closeSbBatchDialog();
    }
  });

  function isOwnInjectedNode(node) {
    if (!node) return false;
    const el = node.nodeType === 1 ? node : node.parentElement;
    if (!el || typeof el.closest !== 'function') return false;
    return Boolean(el.closest('#pulse-sb-portal, [data-pulse-injected="1"]'));
  }

  function bootDomObserver() {
    if (!document.documentElement) return;
    const observer = new MutationObserver(mutations => {
      for (const m of mutations) {
        if (!isOwnInjectedNode(m.target)) {
          scheduleDomSync();
          return;
        }
      }
    });
    observer.observe(document.documentElement, {
      childList: true,
      subtree: true,
      characterData: true,
    });
    scheduleDomSync();
    void fetchOrchestratorState(true);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bootDomObserver, { once: true });
  } else {
    bootDomObserver();
  }
})();
