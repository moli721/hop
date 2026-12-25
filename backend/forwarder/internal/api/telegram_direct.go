package api

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"net"
	"slices"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/cryptox"
	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/service"
)

const telegramDraftTTL = 10 * time.Minute

var errTelegramDraft = errors.New("操作已失效，请重新从菜单开始")

// telegramScope ties a question to the bot and person it was asked under.
type telegramScope struct {
	Generation uint64
	Expires    time.Time
}
type telegramWizard struct {
	Scope              telegramScope
	Nonce, Kind, Stage string
	Page               int
	Route              service.RouteInput
	Proxy              service.SingBoxUserInput
}
type telegramConfirmation struct {
	Scope      telegramScope
	Action     string
	ID         int64
	Identity   [32]byte
	Wizard     telegramWizard
	Nodes      map[int64][32]byte
	Dependents [32]byte
}
type telegramButtons [][]map[string]any

func tgButton(label, data string) map[string]any {
	return map[string]any{"text": label, "callback_data": data}
}

func tgCancel() telegramButtons { return telegramButtons{{tgButton("取消", "cancel")}} }
func tgBack() telegramButtons   { return telegramButtons{{tgButton("返回菜单", "dashboard")}} }

// Scope checks and one-shot consumption occur under telegram.mu. Changes to
// forwarding run outside that lock and use bounded contexts.
func (t *telegramState) valid(scope telegramScope) bool {
	return t.bot.Actor != 0 && t.generation == scope.Generation && scope.Expires.After(time.Now())
}

func (s *Server) telegramDirect(ctx context.Context, bot service.TelegramBot, command string, callback bool) {
	operationCtx, cancel := context.WithTimeout(ctx, 2*time.Minute)
	text, buttons, err := s.telegramDispatch(operationCtx, bot, command, callback)
	cancel()
	if err != nil {
		text, buttons = telegramFailure(err), tgBack()
	}
	replyCtx, replyCancel := context.WithTimeout(ctx, 15*time.Second)
	defer replyCancel()
	if s.sendTelegram(replyCtx, bot, text, buttons) != nil {
		s.log.Debug("Telegram message delivery failed")
	}
}

func telegramFailure(err error) string {
	deployed := errors.Is(err, service.ErrRouteDeploy)
	switch {
	case errors.Is(err, service.ErrRouteQuota) && deployed:
		return service.ErrRouteQuota.Error() + "。本次部署可能存在远端残留服务，请核实并停止。"
	case errors.Is(err, service.ErrRouteQuota), errors.Is(err, service.ErrMachineBusy), errors.Is(err, service.ErrNodeInUse), errors.Is(err, service.ErrNodeUnreachable),
		errors.Is(err, service.ErrSingBoxQuotaExhausted), errors.Is(err, service.ErrSingBoxExpired):
		return err.Error() + "。"
	case deployed:
		return "链路部署未完成，可能存在远端残留服务。请在面板检查各跳点状态后再试。"
	}
	return "操作未完成或已失效，请重新选择。若涉及远端操作，请在面板核实状态后再试。"
}

// telegramDispatch works out the answer to a message or a pressed button.
func (s *Server) telegramDispatch(ctx context.Context, bot service.TelegramBot, command string, callback bool) (string, telegramButtons, error) {
	text, buttons, confirmed, err := s.telegramConverse(ctx, command, callback)
	switch {
	case err != nil:
		return "", nil, err
	case confirmed != nil:
		text, err := s.telegramExecute(ctx, bot, *confirmed)
		return text, tgBack(), err
	case text != "":
		return text, buttons, nil
	}
	page, number, _ := strings.Cut(strings.TrimPrefix(command, "/"), ":")
	n := 0
	if number != "" {
		if n, err = strconv.Atoi(number); err != nil || n < 0 {
			return "", nil, errTelegramDraft
		}
	}
	if page == "routes" || page == "nodes" || page == "singbox" {
		return s.telegramList(ctx, page, n)
	}
	text, pages, err := s.telegramTrafficPage(ctx, n)
	n = min(n, pages-1)
	if n > 0 {
		buttons = append(buttons, []map[string]any{tgButton("上一页", fmt.Sprintf("traffic:%d", n-1))})
	}
	if n+1 < pages {
		buttons = append(buttons, []map[string]any{tgButton("下一页", fmt.Sprintf("traffic:%d", n+1))})
	}
	return text, append(buttons, s.telegramMenu("dashboard")...), err
}

// telegramConverse handles what depends on earlier messages: wizards and
// confirmations. It answers with nothing when the command does not, and with
// the confirmation when one was given.
func (s *Server) telegramConverse(ctx context.Context, command string, callback bool) (string, telegramButtons, *telegramConfirmation, error) {
	t := s.telegram
	t.mu.Lock()
	defer t.mu.Unlock()
	if err := t.refresh(ctx); err != nil || t.bot.Actor == 0 {
		return "", nil, nil, errTelegramDraft
	}
	scope := telegramScope{Generation: t.generation, Expires: time.Now().Add(telegramDraftTTL)}
	if t.wizard != nil && !t.valid(t.wizard.Scope) {
		t.wizard = nil
	}
	for key, c := range t.confirmations {
		if !t.valid(c.Scope) {
			delete(t.confirmations, key)
		}
	}
	verb, rest, _ := strings.Cut(command, ":")
	var text string
	var buttons telegramButtons
	var err error
	switch {
	case command == "/cancel" || command == "cancel":
		t.wizard = nil
		t.confirmations = map[string]telegramConfirmation{}
		return "已取消。", tgBack(), nil, nil
	case callback && verb == "confirm":
		c, ok := t.confirmations[rest]
		if !ok {
			return "", nil, nil, errTelegramDraft
		}
		delete(t.confirmations, rest)
		return "", nil, &c, nil
	case callback && verb == "act":
		text, buttons, err = s.telegramAsk(ctx, scope, rest)
	case callback && verb == "add":
		w := &telegramWizard{Scope: scope, Kind: rest, Stage: "name"}
		switch rest {
		case "routes":
		case "singbox":
			w.Stage = "machine"
		default:
			return "", nil, nil, errTelegramDraft
		}
		if w.Nonce, err = cryptox.RandomToken(9); err != nil {
			return "", nil, nil, err
		}
		t.wizard = w
		text, buttons, err = s.telegramPrompt(ctx, w)
	case callback && verb == "wiz":
		p := strings.SplitN(rest, ":", 3)
		if t.wizard == nil || len(p) != 3 || p[0] != t.wizard.Nonce || p[1] != t.wizard.Stage {
			return "", nil, nil, errTelegramDraft
		}
		text, buttons, err = s.telegramAdvance(ctx, t.wizard, p[2], true)
	case !callback && t.wizard != nil && !strings.HasPrefix(command, "/"):
		text, buttons, err = s.telegramAdvance(ctx, t.wizard, command, false)
	}
	return text, buttons, nil, err
}

var telegramActions = map[string]string{
	"routes:delete": "删除链路", "routes:apply": "部署链路", "routes:stop": "停止链路",
	"nodes:delete":   "关闭机器的转发",
	"singbox:delete": "删除代理节点", "singbox:start": "启用代理节点", "singbox:stop": "停止代理节点",
}

// telegramAsk has a change to one thing, written kind:verb:id, confirmed.
func (s *Server) telegramAsk(ctx context.Context, scope telegramScope, wanted string) (string, telegramButtons, error) {
	p := strings.Split(wanted, ":")
	if len(p) != 3 {
		return "", nil, errTelegramDraft
	}
	action := p[0] + ":" + p[1]
	id, err := strconv.ParseInt(p[2], 10, 64)
	if err != nil || id <= 0 || telegramActions[action] == "" {
		return "", nil, errTelegramDraft
	}
	identity, label, err := s.telegramResource(ctx, p[0], id)
	if err != nil {
		return "", nil, err
	}
	c := telegramConfirmation{Scope: scope, Action: action, ID: id, Identity: identity}
	warning := "将改变远端服务状态。"
	switch action {
	case "routes:delete":
		warning = "永久删除，并清理各台机器上的转发服务。无法撤销。"
	case "nodes:delete":
		users, err := s.svc.Store().ListSingBoxUsersOnNode(ctx, id)
		if err != nil {
			return "", nil, err
		}
		if c.Dependents, err = telegramDependentsIdentity(users); err != nil {
			return "", nil, err
		}
		names := []string{}
		for _, u := range users {
			if u.Source == model.SingBoxManaged {
				names = append(names, fmt.Sprintf("%s (#%d)", telegramDisplayName(u.Name), u.ID))
			}
		}
		warning = fmt.Sprintf("删除这台机器的连接资料，并清理 %d 个托管代理节点；外部节点只删记录，不卸载远端服务。机器本身和它的监控不受影响。被链路或跳板引用时拒绝。无法撤销。\n托管节点：%s", len(names), strings.Join(names, "、"))
	case "singbox:delete":
		u, err := s.svc.Store().SingBoxUserByID(ctx, id)
		if err != nil {
			return "", nil, err
		}
		warning = "停止并卸载托管代理服务，删除远端配置及节点记录。无法撤销。"
		if u.Source == model.SingBoxExternal {
			warning = "仅删除扫描记录，不停止、不卸载远端外部服务。记录删除无法撤销。"
		}
	}
	return s.telegramConfirm(ctx, c, "确认"+telegramActions[action]+"："+label+"\n"+warning)
}

func (s *Server) telegramConfirm(ctx context.Context, c telegramConfirmation, summary string) (string, telegramButtons, error) {
	ids := append([]int64{}, c.Wizard.Route.NodeIDs...)
	if c.ID > 0 && strings.HasPrefix(c.Action, "routes:") {
		r, e := s.svc.Route(ctx, c.ID)
		if e != nil {
			return "", nil, e
		}
		for _, h := range r.Hops {
			ids = append(ids, h.NodeID)
		}
	}
	if c.ID > 0 && strings.HasPrefix(c.Action, "singbox:") {
		u, e := s.svc.Store().SingBoxUserByID(ctx, c.ID)
		if e != nil {
			return "", nil, e
		}
		ids = append(ids, u.NodeID)
	}
	if c.Wizard.Proxy.NodeID > 0 {
		ids = append(ids, c.Wizard.Proxy.NodeID)
	}
	c.Nodes = map[int64][32]byte{}
	for _, id := range ids {
		identity, _, e := s.telegramResource(ctx, "nodes", id)
		if e != nil {
			return "", nil, e
		}
		c.Nodes[id] = identity
	}
	nonce, err := cryptox.RandomToken(24)
	if err != nil {
		return "", nil, err
	}
	s.telegram.confirmations[nonce] = c
	return summary + "\n确认仅可使用一次，10 分钟内有效。", telegramButtons{{tgButton("确认执行", "confirm:"+nonce), tgButton("取消", "cancel")}}, nil
}
func (s *Server) telegramResource(ctx context.Context, kind string, id int64) ([32]byte, string, error) {
	var v any
	var name string
	var err error
	switch kind {
	case "routes":
		r, e := s.svc.Route(ctx, id)
		err = e
		if e == nil {
			hops := make([]model.RouteHop, len(r.Hops))
			for i, h := range r.Hops {
				hops[i] = model.RouteHop{RouteID: h.RouteID, HopOrder: h.HopOrder, NodeID: h.NodeID, RelayPort: h.RelayPort}
			}
			r.Hops = hops
			r.UpdatedAt = time.Time{}
			v = r
			name = r.Name
		}
	case "nodes":
		n, e := s.svc.Store().NodeByID(ctx, id)
		err = e
		if e == nil {
			v = map[string]any{"id": n.ID, "name": n.Name, "host": n.Host, "user": n.SSHUser, "port": n.SSHPort, "created": n.CreatedAt, "auth_type": n.AuthType, "secret_hash": sha256.Sum256(n.AuthSecret), "via": n.ViaNodeID, "host_key": n.HostKey, "port_start": n.PortStart, "port_end": n.PortEnd}

			name = n.Name
		}
	case "singbox":
		u, e := s.svc.Store().SingBoxUserByID(ctx, id)
		err = e
		if e == nil {
			v = telegramProxyIdentity(u)
			name = u.Name
		}
	default:
		err = errTelegramDraft
	}
	if err != nil {
		return [32]byte{}, "", err
	}
	raw, err := json.Marshal(v)
	return sha256.Sum256(raw), fmt.Sprintf("%s (#%d)", telegramDisplayName(name), id), err
}
func (s *Server) telegramExecute(ctx context.Context, bot service.TelegramBot, c telegramConfirmation) (string, error) {
	// What was confirmed must still be what is there.
	if c.ID > 0 {
		identity, _, err := s.telegramResource(ctx, strings.Split(c.Action, ":")[0], c.ID)
		if err != nil || identity != c.Identity {
			return "", errTelegramDraft
		}
	}
	for id, expected := range c.Nodes {
		actual, _, err := s.telegramResource(ctx, "nodes", id)
		if err != nil || actual != expected {
			return "", errTelegramDraft
		}
	}
	if c.Action == "nodes:delete" {
		users, err := s.svc.Store().ListSingBoxUsersOnNode(ctx, c.ID)
		if err != nil {
			return "", errTelegramDraft
		}
		if actual, err := telegramDependentsIdentity(users); err != nil || actual != c.Dependents {
			return "", errTelegramDraft
		}
	}
	targetID := c.ID
	audit := func(action, detail string) {
		s.appendAudit(ctx, &model.AuditLog{Actor: telegramActor(bot.Actor), Action: action, Target: idText(targetID), Detail: detail})
	}
	var err error
	text := "操作完成。"
	switch c.Action {
	case "routes:create":
		var r *model.Route
		if r, _, err = s.svc.CreateRoute(ctx, c.Wizard.Route); err == nil {
			targetID = r.ID
			text = fmt.Sprintf("链路 #%d 已创建，尚未部署。请在链路菜单单独点击部署。", r.ID)
		}
	case "singbox:create":
		var u *model.SingBoxUser
		if u, err = s.svc.CreateSingBoxUser(ctx, c.Wizard.Proxy); u != nil {
			targetID = u.ID
		}
	case "routes:delete":
		text = "链路已删除，正在后台清理各台机器。没清理干净的会再告诉你。"
		err = s.svc.DeleteRoute(ctx, c.ID, func(leftovers string) {
			audit("route.delete_leftovers", leftovers)
			replyCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 15*time.Second)
			defer cancel()
			_ = s.sendTelegram(replyCtx, bot, fmt.Sprintf("链路 #%d：%s", c.ID, leftovers), nil)
		})
	case "routes:apply":
		text = "链路部署成功，已启用自动维护与流量配额控制。"
		_, err = s.svc.StartRoute(ctx, c.ID)
	case "routes:stop":
		err = s.svc.StopRoute(ctx, c.ID)
	case "nodes:delete":
		err = s.svc.DeleteNode(ctx, c.ID, false)
	case "singbox:delete":
		err = s.svc.DeleteSingBoxUser(ctx, c.ID)
	case "singbox:start", "singbox:stop":
		err = s.svc.SetSingBoxEnabled(ctx, c.ID, c.Action == "singbox:start")
	default:
		return "", errTelegramDraft
	}
	outcome := "success"
	if err != nil {
		outcome = "failed"
	}
	audit("telegram."+c.Action, outcome)
	return text, err
}

func (s *Server) telegramList(ctx context.Context, kind string, page int) (string, telegramButtons, error) {
	type item struct {
		id           int64
		name, detail string
		external     bool
	}
	var items []item
	state := func(enabled bool) string {
		if enabled {
			return "已启用"
		}
		return "已停止"
	}
	switch kind {
	case "routes":
		v, e := s.svc.Routes(ctx)
		if e != nil {
			return "", nil, e
		}
		for _, r := range v {
			items = append(items, item{id: r.ID, name: r.Name, detail: fmt.Sprintf("%s · %s", r.Protocol, state(r.Enabled))})
		}
	case "nodes":
		v, e := s.svc.Store().ListNodes(ctx)
		if e != nil {
			return "", nil, e
		}
		metrics, e := s.svc.Store().NodeMetrics(ctx)
		if e != nil {
			return "", nil, e
		}
		for _, n := range v {
			detail := telegramNodeStatus(n.Status) + " · CPU 未知 · 内存 未知 · 磁盘 未知"
			if m := metrics[n.ID]; m != nil {
				detail = fmt.Sprintf("%s · CPU %s · 内存 %s · 磁盘 %s", telegramNodeStatus(n.Status), telegramCPUPercent(m.CPUPercent), telegramPercent(m.MemUsed, m.MemTotal), telegramPercent(m.DiskUsed, m.DiskTotal))
			}
			items = append(items, item{id: n.ID, name: n.Name, detail: detail})
		}
	case "singbox":
		v, e := s.svc.Store().ListSingBoxUsers(ctx)
		if e != nil {
			return "", nil, e
		}
		for _, u := range v {
			source := "托管"
			if u.Source == model.SingBoxExternal {
				source = "外部扫描（删除仅移除记录）"
			}
			items = append(items, item{id: u.ID, name: u.Name, detail: fmt.Sprintf("%s · %s · %s", u.Protocol, state(u.Enabled), source), external: u.Source == model.SingBoxExternal})
		}
	}
	sort.Slice(items, func(i, j int) bool { return items[i].id < items[j].id })
	maxPage := max(0, len(items)-1) / 6
	page = min(page, maxPage)
	labels := map[string]string{"routes": "链路", "nodes": "机器", "singbox": "代理节点"}
	b := telegramButtons{}
	if kind != "nodes" { // a machine is added in Hop's admin
		b = append(b, []map[string]any{tgButton("添加"+labels[kind], "add:"+kind)})
	}
	if kind == "routes" {
		b = append(b, []map[string]any{tgButton("流量用量", "traffic:0")})
	}
	var text strings.Builder
	fmt.Fprintf(&text, "%s · 第 %d/%d 页 · 共 %d 项\n", labels[kind], page+1, maxPage+1, len(items))
	for i := page * 6; i < len(items) && i < (page+1)*6; i++ {
		it := items[i]
		label := fmt.Sprintf("%s #%d", telegramDisplayName(it.name), it.id)
		fmt.Fprintf(&text, "• %s\n  %s\n", label, it.detail)
		remove := "删除 "
		if kind == "nodes" {
			remove = "关闭转发 "
		}
		row := []map[string]any{tgButton(remove+label, fmt.Sprintf("act:%s:delete:%d", kind, it.id))}
		if kind != "nodes" && !it.external {
			action, title := "start", "启用"
			if kind == "routes" {
				action, title = "apply", "部署"
			}
			row = append(row, tgButton(title, fmt.Sprintf("act:%s:%s:%d", kind, action, it.id)), tgButton("停止", fmt.Sprintf("act:%s:stop:%d", kind, it.id)))
		}
		b = append(b, row)
	}
	nav := []map[string]any{}
	if page > 0 {
		nav = append(nav, tgButton("上一页", fmt.Sprintf("%s:%d", kind, page-1)))
	}
	if page < maxPage {
		nav = append(nav, tgButton("下一页", fmt.Sprintf("%s:%d", kind, page+1)))
	}
	b = append(b, append(nav, tgButton("返回菜单", "dashboard")))
	text.WriteString("删除及启停均需二次确认。")
	return text.String(), b, nil
}

func tgPort(value string, allowAuto bool) (int, error) {
	if allowAuto && (value == "auto" || value == "0" || value == "自动") {
		return 0, nil
	}
	n, e := strconv.Atoi(value)
	if e != nil || n < 1 || n > 65535 {
		return 0, errTelegramDraft
	}
	return n, nil
}
func tgQuota(value string) (int64, error) {
	n, e := strconv.ParseFloat(value, 64)
	if e != nil || math.IsNaN(n) || math.IsInf(n, 0) || n < 0 || (n > 0 && n*(1<<30) < 1) || n > float64(math.MaxInt64)/(1<<30)-1 {
		return 0, errTelegramDraft
	}
	return int64(n * (1 << 30)), nil
}
func (s *Server) telegramPrompt(ctx context.Context, w *telegramWizard) (string, telegramButtons, error) {
	b := tgCancel()
	button := func(label, value string) map[string]any { return tgButton(label, "wiz:"+w.Nonce+":"+w.Stage+":"+value) }
	prompts := map[string]string{"name": "请输入名称：", "target": "请输入目标 host:port（IPv6 使用 [地址]:端口）：", "port": "请输入端口 1–65535，或 auto 自动分配：", "quota": "请输入流量额度 GB（上行 + 下行合计，0 表示不限量）：", "days": "请输入有效天数（0 永久，最多 36500）："}
	text := prompts[w.Stage]
	switch w.Stage {
	case "machine", "hops":
		nodes, e := s.svc.Store().ListNodes(ctx)
		if e != nil {
			return "", nil, e
		}
		text = "选择机器："
		if w.Stage == "hops" {
			text = fmt.Sprintf("按顺序选择链路跳点（已选 %v），然后完成：", w.Route.NodeIDs)
		}
		available := make([]*model.Node, 0, len(nodes))
		for _, n := range nodes {
			if !slices.Contains(w.Route.NodeIDs, n.ID) {
				available = append(available, n)
			}
		}
		maxPage := max(0, len(available)-1) / 8
		w.Page = min(w.Page, maxPage)
		for i := w.Page * 8; i < len(available) && i < (w.Page+1)*8; i++ {
			n := available[i]
			b = append(b, []map[string]any{button(fmt.Sprintf("%s #%d", telegramDisplayName(n.Name), n.ID), strconv.FormatInt(n.ID, 10))})
		}
		nav := []map[string]any{}
		if w.Page > 0 {
			nav = append(nav, button("上一页", fmt.Sprintf("page%d", w.Page-1)))
		}
		if w.Page < maxPage {
			nav = append(nav, button("下一页", fmt.Sprintf("page%d", w.Page+1)))
		}
		if len(nav) > 0 {
			b = append(b, nav)
		}
		if w.Stage == "hops" {
			b = append(b, []map[string]any{button("完成跳点选择", "done")})
		}
	case "protocol":
		text = "选择协议："
		protocols := []string{"tcp", "tcp+udp"}
		if w.Kind == "singbox" {
			protocols = []string{"ss2022", "anytls", "vless-reality", "hysteria2", "tuic", "trojan", "vmess", "vless-tls"}
		}
		for _, p := range protocols {
			b = append(b, []map[string]any{button(p, p)})
		}
	}
	return text, b, nil
}
func (s *Server) telegramAdvance(ctx context.Context, w *telegramWizard, value string, callback bool) (string, telegramButtons, error) {
	invalid := func() (string, telegramButtons, error) {
		text, b, e := s.telegramPrompt(ctx, w)
		return "输入无效，请重试。\n" + text, b, e
	}
	switch w.Stage {
	case "name":
		if model.ValidateDisplayName(value) != nil {
			return invalid()
		}
		switch w.Kind {
		case "routes":
			w.Route.Name = value
			w.Stage = "hops"
		case "singbox":
			w.Proxy.Name = value
			w.Stage = "protocol"
		}
	case "machine", "hops":
		if !callback {
			return invalid()
		}
		if strings.HasPrefix(value, "page") {
			page, e := strconv.Atoi(strings.TrimPrefix(value, "page"))
			if e != nil || page < 0 {
				return invalid()
			}
			w.Page = page
			return s.telegramPrompt(ctx, w)
		}
		if value == "done" && w.Stage == "hops" {
			if len(w.Route.NodeIDs) == 0 {
				return invalid()
			}
			w.Stage = "target"
			break
		}
		id, e := strconv.ParseInt(value, 10, 64)
		if e != nil || id <= 0 {
			return invalid()
		}
		if _, e = s.svc.Store().NodeByID(ctx, id); e != nil {
			return invalid()
		}
		if w.Stage == "machine" {
			w.Proxy.NodeID = id
			w.Stage = "name"
		} else {
			if slices.Contains(w.Route.NodeIDs, id) || len(w.Route.NodeIDs) >= 16 {
				return invalid()
			}
			w.Route.NodeIDs = append(w.Route.NodeIDs, id)
		}
	case "target":
		h, p, e := net.SplitHostPort(value)
		if e != nil || h == "" || len(h) > 253 || strings.ContainsAny(h, " \t\r\n/@\\") {
			return invalid()
		}
		if _, e = tgPort(p, false); e != nil {
			return invalid()
		}
		w.Route.Target = value
		w.Stage = "protocol"
	case "protocol":
		if !callback {
			return invalid()
		}
		if w.Kind == "routes" {
			if value != "tcp" && value != "tcp+udp" {
				return invalid()
			}
			w.Route.Protocol = model.Protocol(value)
		} else {
			p := model.SingBoxProtocol(value)
			if !p.Valid() {
				return invalid()
			}
			w.Proxy.Protocol = p
		}
		w.Stage = "port"
	case "port":
		n, e := tgPort(value, true)
		if e != nil {
			return invalid()
		}
		if w.Kind == "routes" {
			if n != 0 {
				w.Route.EntryPort = &n
			}
		} else {
			w.Proxy.Port = n
		}
		w.Stage = "quota"
	case "quota":
		n, e := tgQuota(value)
		if e != nil {
			return invalid()
		}
		if w.Kind == "routes" {
			if n > 0 {
				w.Route.QuotaBytes = &n
				w.Route.QuotaResetDay = 1
			}
			w.Route.Enabled = false
			s.telegram.wizard = nil
			return s.telegramConfirm(ctx, telegramConfirmation{Scope: w.Scope, Action: "routes:create", Wizard: *w}, fmt.Sprintf("创建链路 %s\n跳点 %v\n目标 %s\n协议 %s\n端口 %s\n额度 %s GB\n仅创建，不部署。", telegramDisplayName(w.Route.Name), w.Route.NodeIDs, w.Route.Target, w.Route.Protocol, tgEntryPort(w.Route.EntryPort), value))
		}
		w.Proxy.QuotaBytes = n
		w.Stage = "days"
	case "days":
		n, e := strconv.Atoi(value)
		if e != nil || n < 0 || n > 36500 {
			return invalid()
		}
		w.Proxy.AccessDays = n
		s.telegram.wizard = nil
		return s.telegramConfirm(ctx, telegramConfirmation{Scope: w.Scope, Action: "singbox:create", Wizard: *w}, fmt.Sprintf("创建并部署代理节点 %s\n机器 #%d · %s · 端口 %d（0 自动）\n额度 %.2f GB（上行 + 下行合计，0 不限）· 有效 %d 天（0 永久）", telegramDisplayName(w.Proxy.Name), w.Proxy.NodeID, w.Proxy.Protocol, w.Proxy.Port, float64(w.Proxy.QuotaBytes)/(1<<30), n))
	default:
		return "", nil, errTelegramDraft
	}
	return s.telegramPrompt(ctx, w)
}
func tgEntryPort(port *int) string {
	if port == nil {
		return "自动"
	}
	return strconv.Itoa(*port)
}
func telegramProxyIdentity(u *model.SingBoxUser) map[string]any {
	return map[string]any{"id": u.ID, "node": u.NodeID, "name": u.Name, "port": u.Port, "protocol": u.Protocol, "created": u.CreatedAt, "source": u.Source, "service": u.ServiceName, "path": u.ConfigPath, "external_path": u.ExternalPath, "config_hash": sha256.Sum256(u.ConfigBlob)}
}

// telegramDependentsIdentity stands for the proxy nodes a machine takes with
// it; one added after the question needs a fresh confirmation.
func telegramDependentsIdentity(users []*model.SingBoxUser) ([32]byte, error) {
	identities := make(map[int64]map[string]any, len(users))
	for _, u := range users {
		identities[u.ID] = telegramProxyIdentity(u)
	}
	raw, e := json.Marshal(identities)
	return sha256.Sum256(raw), e
}
