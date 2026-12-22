import { useEffect, useState } from "react";
import { api, type Node, type Route, type SingBoxUser, type Subscription } from "../api";

/** Whether a route's landing address is this node. A domain name the panel does not know cannot be told apart. */
export function landsOn(route: Route, user: SingBoxUser, node: Node | undefined): boolean {
  const cut = route.target.lastIndexOf(":");
  const bare = (host: string) => host.replace(/^\[|\]$/g, "").toLowerCase();
  const host = bare(route.target.slice(0, cut));
  const port = Number(route.target.slice(cut + 1));
  const own = [node?.host, node?.ipv6_address, node?.ipv6_entry, node?.resolved_ipv4, node?.resolved_ipv6, user.public_host];
  return (port === user.port || port === user.public_port) && own.some((known) => !!known && bare(known) === host);
}

export function impactOf(users: SingBoxUser[], nodes: Node[], subscriptions: Subscription[], routes: Route[]): string[] {
  const ids = users.map((user) => user.id);
  return [
    ...subscriptions.flatMap(({ name, members }) => {
      const gone = members.filter((member) => ids.includes(member.user_id)).length;
      if (!gone) return [];
      return gone === members.length ? `订阅「${name}」里就没有节点了，用它的人会连不上。` : `订阅「${name}」会少 ${gone} 个节点。`;
    }),
    ...routes.filter((route) => users.some((user) => landsOn(route, user, nodes.find((node) => node.id === user.node_id))))
      .map((route) => `转发链路「${route.name}」指向它，删除后就不通了。`),
  ];
}

/** Which subscriptions and routes stop working when these nodes are deleted. */
export function DeletionImpact({ users, nodes }: { users: SingBoxUser[]; nodes: Node[] }) {
  const [lines, setLines] = useState<string[] | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let current = true;
    Promise.all([api.listSubscriptions(), api.listRoutes()]).then(
      ([{ subscriptions }, routes]) => { if (current) setLines(impactOf(users, nodes, subscriptions, routes ?? [])); },
      () => { if (current) setFailed(true); },
    );
    return () => { current = false; };
    // The dialog asks once, about the nodes it was opened with.
  }, []);

  if (failed) return <p className="impact">没能查到哪些订阅和转发链路在用它，建议先取消，稍后再删。</p>;
  if (!lines) return <p className="impact muted">正在查哪些订阅和转发链路在用它…</p>;
  return lines.length > 0 ? <ul className="impact">{lines.map((line) => <li key={line}>{line}</li>)}</ul> : null;
}
