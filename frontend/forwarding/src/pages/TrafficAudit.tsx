import { useEffect, useRef, useState, type ReactNode } from "react";
import { ChevronLeft, ChevronRight, Pause, Play, Radar } from "lucide-react";
import { api, ApiError, type TrafficAuditPage, type TrafficAuditRecord } from "../api";
import { Banner } from "../components/Modal";
import { EmptyState } from "../components/EmptyState";
import { Flag } from "../components/Flag";
import { ListToolbar } from "../components/ListToolbar";
import { PageHeader } from "../components/PageHeader";
import { useLiveEvents } from "../lib/live-events";
import { isStandIn, useOnlineIPs } from "../lib/online-ips";
import { readPreference, writePreference } from "../lib/preferences";
import { OnlineClients } from "./OnlineClients";
import { regionOf } from "../lib/region";
import { siteOf, splitTarget } from "../lib/sites";
import "./management-redesign.css";

const REFRESH_MS = 3000;
// 推送在线时新记录随到随取，轮询只是兜底。
const LIVE_FALLBACK_MS = 30000;

/** One person's run of visits through one node. */
interface Visit {
  key: string;
  records: TrafficAuditRecord[];
}

/** Puts neighbouring records of the same person and node under one heading. */
function visitsOf(records: TrafficAuditRecord[]): Visit[] {
  const visits: Visit[] = [];
  for (const record of records) {
    const key = [record.node, record.client, record.client_ip].join("|");
    const last = visits[visits.length - 1];
    if (last?.key === key) last.records.push(record);
    else visits.push({ key, records: [record] });
  }
  return visits;
}

/** The clock time, with the date in front once it is not today. */
function timeOf(at: Date): string {
  const clock = at.toLocaleTimeString("zh-CN", { hour12: false });
  return at.toDateString() === new Date().toDateString() ? clock : `${at.getMonth() + 1}-${at.getDate()} ${clock}`;
}

type AuditTab = "feed" | "online";
const TAB_KEY = "hop-forwarder-audit-tab";

/** 流量审计分两栏：访问记录看节点访问了什么，在线 IP 看此刻是谁在连。 */
export function TrafficAudit() {
  const [tab, setTab] = useState<AuditTab>(() => (readPreference(TAB_KEY) === "online" ? "online" : "feed"));
  const online = useOnlineIPs();
  const choose = (next: AuditTab) => {
    setTab(next);
    writePreference(TAB_KEY, next);
  };
  const switcher = (
    <div className="segmented labels" role="group" aria-label="审计内容">
      <button className={tab === "feed" ? "active" : ""} aria-pressed={tab === "feed"} onClick={() => choose("feed")}>
        访问记录
      </button>
      <button className={tab === "online" ? "active" : ""} aria-pressed={tab === "online"} onClick={() => choose("online")}>
        在线 IP{online && <span className="segmented-count">{online.clients.filter((c) => !isStandIn(c)).length}</span>}
      </button>
    </div>
  );
  return tab === "online" ? <OnlineClients online={online} switcher={switcher} /> : <AuditFeed switcher={switcher} />;
}

function AuditFeed({ switcher }: { switcher: ReactNode }) {
  const [page, setPage] = useState(1);
  const [machine, setMachine] = useState("");
  const [query, setQuery] = useState("");
  const [data, setData] = useState<TrafficAuditPage | null>(null);
  const [error, setError] = useState("");
  // 暂停时记下当时最新一条的 ID：之后翻页、筛选都只看那一刻之前的记录，
  // 新来的连接不会把正在排查的行挤走。0 表示没暂停。
  const [until, setUntil] = useState(0);
  const paused = until !== 0;
  // 上一次刷新时见过的最大 ID，比它新的行闪一下，一眼看出刚进来的是哪些。
  const seenUpTo = useRef(0);
  const [freshAbove, setFreshAbove] = useState(Number.POSITIVE_INFINITY);
  // 每收到一次「有新记录」就加一，让下面的加载重跑；暂停时不理会，列表停在暂停那一刻。
  const [pushed, setPushed] = useState(0);
  const live = useLiveEvents({
    audit: () => {
      if (!paused) setPushed((n) => n + 1);
    },
  });

  useEffect(() => {
    let cancelled = false;
    const load = () =>
      api
        .trafficAudit(page, { machine, q: query, until })
        .then((next) => {
          if (cancelled) return;
          const newest = Math.max(0, ...(next.items ?? []).map((r) => r.id));
          setFreshAbove(seenUpTo.current === 0 ? Number.POSITIVE_INFINITY : seenUpTo.current);
          seenUpTo.current = Math.max(seenUpTo.current, newest);
          setData(next);
          setError("");
        })
        .catch((err) => {
          if (!cancelled) setError(err instanceof ApiError ? err.message : "请求失败");
        });
    load();
    const timer = paused ? undefined : window.setInterval(load, live ? LIVE_FALLBACK_MS : REFRESH_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [page, machine, query, until, paused, live, pushed]);

  const items = data?.items ?? [];
  const total = data?.total ?? 0;
  const pageSize = data?.page_size ?? 100;
  const pages = Math.max(1, Math.ceil(total / pageSize));
  const first = total === 0 ? 0 : (page - 1) * pageSize + 1;
  const last = Math.min(page * pageSize, total);

  const machines = data?.machines ?? [];

  const togglePause = () => {
    if (paused) {
      setUntil(0);
      setPage(1);
      return;
    }
    // 第一页第一条就是最新的；不在第一页时冻结在页面里见过的最大 ID。
    setUntil(Math.max(1, ...items.map((r) => r.id)));
  };

  return (
    <div className="management-page audit-management">
      <PageHeader
        title="流量审计"
        titleAside={switcher}
        desc={`谁用哪个节点访问了什么。只保留最近 ${data?.capacity ?? 1000} 条，面板重启后从头开始。`}
        actions={
          <>
            <span className={`live-pill${paused ? " paused" : ""}`} role="status">
              <i />
              {paused ? "已暂停" : "实时更新"}
            </span>
            <button className={`btn ${paused ? "primary" : ""}`} onClick={togglePause}>
              {paused ? <Play size={15} /> : <Pause size={15} />}
              {paused ? "继续刷新" : "暂停"}
            </button>
          </>
        }
      />

      {error && <Banner kind="err">{error}</Banner>}

      <ListToolbar
        search={query}
        onSearch={(value) => {
          setQuery(value);
          setPage(1);
        }}
        searchLabel="搜索网址、节点、用户或 IP"
        placeholder="搜索网址、节点、用户或 IP…"
        filterLabel="按机器筛选"
        filter={machine}
        onFilter={(value) => {
          setMachine(value);
          setPage(1);
        }}
        filters={machines.length < 2 ? [] : [
          { value: "", label: "全部机器" },
          ...machines.map((m) => {
            const code = regionOf(m);
            return { value: m, label: m, icon: code ? <Flag code={code} className="chip-flag" /> : undefined };
          }),
        ]}
      />

      <div className="audit-bar">
        <span className="audit-range">
          {pages > 1 && <>第 <strong>{first}–{last}</strong> 条，</>}共 <strong>{total}</strong> 条
        </span>
        {pages > 1 && <Pager page={page} pages={pages} onPage={setPage} />}
      </div>

      {items.length === 0 ? (
        query || machine
          ? <EmptyState icon={<Radar size={22} />} title="没有符合条件的记录" desc="换个关键词或机器试试。" />
          : <EmptyState icon={<Radar size={22} />} title="还没有记录" desc="有人用节点访问网站后，几秒内就会出现在这里。" />
      ) : (
        <div className="audit-feed">
          <div className="audit-cols" aria-hidden="true">
            <span>谁</span>
            <span>用的节点</span>
            <span className="audit-line"><span>时间</span><span>访问了什么</span></span>
          </div>
          {visitsOf(items).map(({ key, records }) => (
            <section className="audit-visit" key={`${key}|${records[records.length - 1].id}`}>
              <AuditClient record={records[0]} />
              <AuditNode record={records[0]} />
              <ol>
                {records.map((r) => <AuditLine key={r.id} record={r} fresh={!paused && r.id > freshAbove} />)}
              </ol>
            </section>
          ))}
        </div>
      )}

      {pages > 1 && (
        <div className="audit-bar bottom">
          <Pager page={page} pages={pages} onPage={setPage} />
        </div>
      )}
    </div>
  );
}

function Pager({ page, pages, onPage }: { page: number; pages: number; onPage: (page: number) => void }) {
  const [draft, setDraft] = useState("");
  const jump = () => {
    const target = Number.parseInt(draft, 10);
    if (Number.isFinite(target)) onPage(Math.min(Math.max(target, 1), pages));
    setDraft("");
  };
  return (
    <span className="audit-pager">
      <button className="audit-pager-step" disabled={page <= 1} onClick={() => onPage(page - 1)} aria-label="上一页">
        <ChevronLeft size={16} />
      </button>
      <span className="audit-pager-label">
        <b>{page}</b> / {pages}
      </span>
      <button className="audit-pager-step" disabled={page >= pages} onClick={() => onPage(page + 1)} aria-label="下一页">
        <ChevronRight size={16} />
      </button>
      <input
        inputMode="numeric"
        placeholder="页码"
        aria-label="跳转到第几页"
        value={draft}
        onChange={(event) => setDraft(event.target.value.replace(/\D/g, ""))}
        onKeyDown={(event) => {
          if (event.key === "Enter") jump();
        }}
      />
      <button className="audit-pager-go" disabled={draft === ""} onClick={jump}>
        跳转
      </button>
    </span>
  );
}

/** Who: the user's name if the node gives its users one worth reading, else the place they connect from. */
function AuditClient({ record: r }: { record: TrafficAuditRecord }) {
  const place = [r.client_where, r.client_isp].filter(Boolean).join(" · ");
  // A node made here has one user, named after the node; other tools call theirs "default".
  const user = r.client && r.client !== "default" && r.client !== r.name ? r.client : "";
  const [title, ...rest] = [user, place, r.client_ip].filter(Boolean);
  return (
    <div className="audit-who">
      <b>{title ?? "未知来源"}</b>
      {rest.map((line) => <small key={line}>{line}</small>)}
    </div>
  );
}

function AuditNode({ record: r }: { record: TrafficAuditRecord }) {
  const code = regionOf(r.machine);
  // A node the panel did not make has no name of its own, only "machine:port".
  const unnamed = r.name === `${r.machine}:${r.port}`;
  return (
    <div className="audit-via">
      <b>{code && <Flag code={code} className="chip-flag" />}{unnamed ? r.machine : r.name}</b>
      <small>{unnamed ? `外部节点，端口 ${r.port}` : r.machine}</small>
    </div>
  );
}

function AuditLine({ record: r, fresh }: { record: TrafficAuditRecord; fresh: boolean }) {
  const [host, port] = splitTarget(r.target);
  const site = siteOf(host, port);
  const address = port === "443" || port === "80" || port === "" ? host : `${host}:${port}`;
  const at = new Date(r.at);
  return (
    <li className={`audit-line${fresh ? " is-fresh" : ""}`}>
      <time dateTime={r.at} title={at.toLocaleString("zh-CN")}>{timeOf(at)}</time>
      <span className="audit-what">
        <b>{site.name ?? address}</b>
        {site.name && <span className="audit-host">{address}</span>}
        {site.probe && (
          <em title="代理软件常打开这个地址来测节点通不通、快不快，通常不代表有人在看网页">
            {site.probe === "yes" ? "测延迟" : "多半是测延迟"}
          </em>
        )}
        {r.blocked && <em className="is-blocked">已拦截</em>}
      </span>
      {r.count > 1 && <span className="audit-times">{r.count} 次</span>}
    </li>
  );
}
