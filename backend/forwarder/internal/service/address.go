package service

import (
	"context"
	"errors"
	"net/netip"
	"regexp"
	"strings"

	"github.com/moli721/hop/backend/forwarder/internal/model"
)

const (
	familyIPv4 = "ipv4"
	familyIPv6 = "ipv6"
	familyDual = "dual"
	hostDomain = "domain"
)

var domainName = regexp.MustCompile(`^(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}\.?$`)

var uniqueLocal = netip.MustParsePrefix("fc00::/7")

// normalizePublicHost checks an address clients are to connect to. kind is
// familyIPv4, familyIPv6 or hostDomain, and empty when nothing was given.
func normalizePublicHost(raw string, allowLoopback bool) (host, kind string, err error) {
	host = strings.TrimSpace(raw)
	if host == "" {
		return "", "", nil
	}
	if strings.HasPrefix(host, "[") && strings.HasSuffix(host, "]") {
		host = strings.TrimSpace(host[1 : len(host)-1])
	}
	if host == "" || strings.ContainsAny(host, "/\\@?#% \t\r\n") {
		return "", "", errors.New("公网入口地址不能包含协议、路径、端口或空白字符")
	}
	if ip, err := netip.ParseAddr(host); err == nil {
		switch {
		case ip.IsUnspecified() || ip.IsMulticast():
			return "", "", errors.New("公网入口地址不能为未指定地址或组播地址")
		case ip.IsLinkLocalUnicast():
			return "", "", errors.New("链路本地地址（如 fe80::/10）无法作为客户端公网连接入口")
		case ip.IsLoopback() && !allowLoopback:
			return "", "", errors.New("回环地址无法作为客户端公网连接入口")
		case uniqueLocal.Contains(ip):
			return "", "", errors.New("内部 ULA 地址（fc00::/7，如 fd00::）无法直接作为公网客户端入口，请填写服务商映射公网 IPv6")
		case ip.Is4():
			return ip.String(), familyIPv4, nil
		}
		return ip.String(), familyIPv6, nil
	}
	if strings.Contains(host, ":") {
		return "", "", errors.New("公网入口地址不应附带端口，外部端口请在「外部公网端口」中单独填写")
	}
	if allowLoopback && strings.EqualFold(host, "localhost") {
		return "localhost", hostDomain, nil
	}
	if len(host) > 253 || !domainName.MatchString(host) {
		return "", "", errors.New("公网入口地址必须是有效的公网 IPv4、公网 IPv6 或完整域名")
	}
	return strings.TrimSuffix(host, "."), hostDomain, nil
}

// usableHost is the same for an address nobody is there to correct: nothing
// when it is no good.
func usableHost(raw string) (host, kind string) {
	host, kind, _ = normalizePublicHost(raw, true)
	return host, kind
}

func usableIP(raw, family string) string {
	if host, kind := usableHost(raw); kind == family {
		return host
	}
	return ""
}

// endpoints are a machine's own public addresses, empty where it has none. v4
// may be a domain name.
type endpoints struct{ v4, v6 string }

// machineEndpoints prefers what the operator typed over what Hop's agent saw.
func machineEndpoints(n *model.Node) endpoints {
	seen := endpoints{usableIP(n.PublicIPv4, familyIPv4), usableIP(n.PublicIPv6, familyIPv6)}
	host, kind := usableHost(n.Host)
	if kind == familyIPv6 {
		seen.v6 = host
	} else if kind != "" {
		seen.v4 = host
	}
	for _, own := range []string{n.IPv6Address, n.IPv6Entry} {
		if ip := usableIP(own, familyIPv6); ip != "" {
			seen.v6 = ip
		}
	}
	return seen
}

// NodeView is a machine with the public addresses clients can use.
type NodeView struct {
	*model.Node
	ResolvedIPv4 string `json:"resolved_ipv4"`
	ResolvedIPv6 string `json:"resolved_ipv6"`
}

func viewNode(n *model.Node) NodeView {
	at := machineEndpoints(n)
	return NodeView{n, at.v4, at.v6}
}

func (s *Service) Nodes(ctx context.Context) ([]NodeView, error) {
	nodes, err := s.store.ListNodes(ctx)
	out := make([]NodeView, len(nodes))
	for i, n := range nodes {
		out[i] = viewNode(n)
	}
	return out, err
}

func (s *Service) Node(ctx context.Context, id int64) (NodeView, error) {
	n, err := s.store.NodeByID(ctx, id)
	if err != nil {
		return NodeView{}, err
	}
	return viewNode(n), nil
}

// SingBoxAddressInput is what a request says about a proxy node's entry
// address. What it leaves out stays as it is.
type SingBoxAddressInput struct {
	AddressFamily *string `json:"address_family"`
	PublicHost    *string `json:"public_host"`
	PublicPort    *int    `json:"public_port"`
}

func (in SingBoxAddressInput) given() bool {
	return in.AddressFamily != nil || in.PublicHost != nil || in.PublicPort != nil
}

// address applies a request to an entry address, refusing one that clients of
// this machine could not use.
func (s *Service) address(node *model.Node, old model.SingBoxAddress, in SingBoxAddressInput) (model.SingBoxAddress, error) {
	at := old
	if !in.given() {
		return at, nil
	}
	if in.AddressFamily != nil {
		at.AddressFamily = strings.ToLower(strings.TrimSpace(*in.AddressFamily))
	}
	if in.PublicHost != nil {
		at.PublicHost = *in.PublicHost
	}
	if in.PublicPort != nil {
		at.PublicPort = *in.PublicPort
	}

	switch at.AddressFamily {
	case "", familyIPv4, familyIPv6, familyDual:
	default:
		return old, errors.New("入口地址族必须为 ipv4、ipv6 或 dual")
	}
	host, kind, err := normalizePublicHost(at.PublicHost, s.runsLocally())
	if err != nil {
		return old, err
	}
	at.PublicHost = host
	if kind == familyIPv4 && at.AddressFamily == familyIPv6 {
		return old, errors.New("入口地址族选为 IPv6 时，自定义公网入口不能填写 IPv4 字面量")
	}
	if kind == familyIPv6 && at.AddressFamily == familyIPv4 {
		return old, errors.New("入口地址族选为 IPv4 时，自定义公网入口不能填写 IPv6 字面量")
	}
	if at.PublicPort < 0 || at.PublicPort > 65535 {
		return old, errors.New("外部公网端口必须在 1–65535 之间（留空或 0 表示与监听端口一致）")
	}
	if at.PublicHost != "" {
		return at, nil
	}

	own := machineEndpoints(node)
	switch {
	case at.AddressFamily == familyIPv6 && own.v6 == "":
		return old, errors.New("所选机器暂无公网 IPv6 地址，请换用带 IPv6 的机器或在高级选项填写自定义公网入口地址")
	case at.AddressFamily == familyIPv4 && own.v4 == "" && own.v6 != "":
		return old, errors.New("所选机器为纯 IPv6 机器，请将入口地址族切换为 IPv6")
	case at.AddressFamily == familyDual && (own.v4 == "" || own.v6 == ""):
		missing := "IPv6"
		if own.v6 != "" {
			missing = "IPv4"
		}
		return old, errors.New("所选机器缺少公网 " + missing + " 地址，暂不支持双栈模式，请改选单栈或填写自定义域名入口")
	}
	return at, nil
}

// runsLocally reports whether Hop itself is only reachable from this computer,
// as in development, where a loopback entry address makes sense.
func (s *Service) runsLocally() bool {
	url := strings.ToLower(s.publicURL)
	for _, prefix := range []string{"http://127.0.0.1", "http://localhost", "http://[::1]"} {
		if strings.HasPrefix(url, prefix) {
			return true
		}
	}
	return false
}

// entryAddress is where clients reach a proxy node: v4 and v6 are the hosts it
// answers on, either of which may be missing.
type entryAddress struct {
	endpoints
	family string
	port   int
}

func entryOf(u *model.SingBoxUser, node *model.Node) entryAddress {
	own := machineEndpoints(node)
	at := entryAddress{endpoints: own, family: u.AddressFamily, port: u.PublicPort}
	if at.port == 0 {
		at.port = u.Port
	}
	_, kind := usableHost(u.PublicHost)
	if at.family == "" {
		// Nobody chose: over IPv4 unless there is only IPv6.
		at.family = familyIPv4
		if kind == familyIPv6 || (kind != familyIPv4 && own.v4 == "" && own.v6 != "") {
			at.family = familyIPv6
		}
	}
	dual := at.family == familyDual
	switch {
	case kind == hostDomain:
		// A domain name serves whichever family the node was configured for.
		at.endpoints = endpoints{}
		if at.family != familyIPv6 {
			at.v4 = u.PublicHost
		}
		if at.family != familyIPv4 {
			at.v6 = u.PublicHost
		}
		if dual && own.v6 != "" {
			at.v6 = own.v6
		}
	case kind == familyIPv6:
		at.v6 = u.PublicHost
		if !dual {
			at.v4 = ""
		}
	case kind == familyIPv4:
		at.v4 = u.PublicHost
		if !dual {
			at.v6 = ""
		}
	}
	return at
}

// host is the one address to show for the node.
func (at entryAddress) host() string {
	if at.prefersIPv6() {
		return at.v6
	}
	return at.v4
}

func (at entryAddress) prefersIPv6() bool {
	return at.v6 != "" && (at.family == familyIPv6 || at.v4 == "")
}

// target picks the host an export is written for.
func (at entryAddress) target(requested string) (host, family string, available []string, err error) {
	if at.v4 != "" {
		available = append(available, familyIPv4)
	}
	if at.v6 != "" {
		available = append(available, familyIPv6)
	}
	switch requested {
	case "":
		if len(available) == 0 {
			return "", "", nil, errors.New("该机器暂无可导出的公网地址")
		}
		requested = familyIPv4
		if at.prefersIPv6() {
			requested = familyIPv6
		}
	case familyIPv4, familyIPv6:
	default:
		return "", "", nil, errors.New("地址类型必须为 ipv4 或 ipv6")
	}
	if requested == familyIPv4 {
		if at.v4 == "" {
			return "", "", nil, errors.New("该节点没有可导出的 IPv4 地址")
		}
		return at.v4, requested, available, nil
	}
	if at.v6 == "" {
		return "", "", nil, errors.New("该节点没有可导出的 IPv6 地址")
	}
	return at.v6, requested, available, nil
}

// subscribed lists the hosts a subscription names for a node: both for a
// dual-stack one, a domain name only once, and the machine's address as it was
// typed when nothing better is known.
func (at entryAddress) subscribed(u *model.SingBoxUser, node *model.Node) []string {
	_, kind := usableHost(u.PublicHost)
	switch {
	case kind == hostDomain:
		return []string{u.PublicHost}
	case at.prefersIPv6():
		return []string{at.v6}
	case at.v4 == "":
		return []string{strings.Trim(node.Host, "[]")}
	case at.family == familyDual && at.v6 != "" && at.v6 != at.v4:
		return []string{at.v4, at.v6}
	}
	return []string{at.v4}
}
