package service

import (
	"cmp"
	"context"
	"errors"
	"fmt"
	"net"
	"strings"
	"time"
	"unicode"

	"github.com/moli721/hop/backend/forwarder/internal/cryptox"
	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/store"
)

// EnrollTTL bounds how long a generated command stays usable.
const EnrollTTL = 60 * time.Minute

// enrollProbeTimeout bounds the reachability check run at the end of an
// enrollment.
//
// The number is chosen against the reverse proxy in front of the panel rather
// than against the probe: proxies commonly abandon an origin request somewhere
// between sixty and a hundred seconds, and Cloudflare's limit is a hundred. The
// enrollment is already committed by the time the probe starts, so a proxy
// timing the request out costs the operator the verdict and tells them, quite
// wrongly, that nothing was registered. A successful probe takes about ten
// seconds; this leaves room for one failed dial and still answers well inside
// any of those limits.
const enrollProbeTimeout = 45 * time.Second

// The whole range a machine may listen on when nobody narrowed it.
const (
	defaultPortStart = 10000
	defaultPortEnd   = 65535
)

var ErrEnrollTokenInvalid = errors.New("安装命令无效、已过期或已经用过")

// EnrollRequest describes the machine a ticket is for. An empty host and a
// zero SSH port are filled in from what the machine reports; what is given
// always wins, since NAT machines can accept SSH on a different address or
// port than the one they see themselves.
type EnrollRequest struct {
	NodeID    int64  `json:"node_id"`
	Host      string `json:"host"`
	SSHPort   int    `json:"ssh_port"`
	SSHUser   string `json:"ssh_user"`
	PortStart int    `json:"port_start"`
	PortEnd   int    `json:"port_end"`
	ViaNodeID *int64 `json:"via_node_id"`
	SkipUDP   bool   `json:"skip_udp_probe"`
}

// EnrollTicket is the one-shot credential the install script presents.
type EnrollTicket struct {
	Token     string    `json:"token"`
	ExpiresAt time.Time `json:"expires_at"`
}

func (req *EnrollRequest) prepare() error {
	req.Host = strings.TrimSpace(req.Host)
	if strings.ContainsFunc(req.Host, unicode.IsSpace) {
		return errors.New("连接地址里不能有空格")
	}
	if req.SSHPort < 0 || req.SSHPort > 65535 {
		return model.ErrNodeSSHPort
	}
	req.SSHUser = cmp.Or(strings.TrimSpace(req.SSHUser), "root")
	if req.PortStart == 0 && req.PortEnd == 0 {
		req.PortStart, req.PortEnd = defaultPortStart, defaultPortEnd
	}
	if req.PortStart < 1 || req.PortEnd > 65535 || req.PortStart > req.PortEnd {
		return model.ErrNodePortRange
	}
	if req.ViaNodeID != nil && *req.ViaNodeID == req.NodeID {
		return model.ErrNodeSelfVia
	}
	return nil
}

// CreateEnrollTicket makes a key pair and a one-shot token for one of Hop's
// machines.
//
// A machine that already forwards keeps its stored connection details and only
// gets a new login: reinstalled, it presents a new host key and has never
// heard of the panel's key, so the panel cannot fix that over SSH.
func (s *Service) CreateEnrollTicket(ctx context.Context, req EnrollRequest) (*EnrollTicket, error) {
	name, err := s.store.MachineName(ctx, req.NodeID)
	if err != nil {
		return nil, err
	}
	node, err := s.store.NodeByID(ctx, req.NodeID)
	switch {
	case err == nil:
		req = EnrollRequest{
			NodeID: node.ID, Host: node.Host, SSHPort: node.SSHPort, SSHUser: node.SSHUser,
			PortStart: node.PortStart, PortEnd: node.PortEnd, ViaNodeID: node.ViaNodeID, SkipUDP: node.SkipUDPProbe,
		}
	case !errors.Is(err, store.ErrNotFound):
		return nil, err
	default:
		if err := req.prepare(); err != nil {
			return nil, err
		}
	}

	pair, err := cryptox.GenerateSSHKeyPair("hop-forwarder-" + name)
	if err != nil {
		return nil, err
	}
	sealed, err := s.sealer.Seal(pair.PrivateKeyPEM)
	if err != nil {
		return nil, fmt.Errorf("seal node key: %w", err)
	}
	token, err := cryptox.RandomToken(24)
	if err != nil {
		return nil, err
	}
	ticket := &store.EnrollToken{
		Token:         token,
		NodeID:        req.NodeID,
		Host:          req.Host,
		SSHPort:       req.SSHPort,
		SSHUser:       req.SSHUser,
		PortStart:     req.PortStart,
		PortEnd:       req.PortEnd,
		ViaNodeID:     req.ViaNodeID,
		SkipUDPProbe:  req.SkipUDP,
		PrivateKey:    sealed,
		AuthorizedKey: pair.AuthorizedKey,
		ExpiresAt:     time.Now().UTC().Add(EnrollTTL),
	}
	if err := s.store.CreateEnrollToken(ctx, ticket); err != nil {
		return nil, err
	}
	return &EnrollTicket{Token: token, ExpiresAt: ticket.ExpiresAt}, nil
}

// EnrollReport is what the install script sends back.
type EnrollReport struct {
	Token        string `json:"token"`
	Arch         string `json:"arch"`
	OSID         string `json:"os_id"`
	InitSystem   string `json:"init_system"`
	RealmVersion string `json:"realm_version"`
	Hostname     string `json:"hostname"`
	SSHPort      int    `json:"ssh_port"`
	PublicIP     string `json:"public_ip"`
	RemoteIP     string `json:"-"`
}

// EnrollOutcome is returned to the script so the operator sees the verdict in
// the same terminal where they ran the command.
type EnrollOutcome struct {
	NodeID    int64  `json:"node_id"`
	Name      string `json:"name"`
	Verified  bool   `json:"verified"`
	Detail    string `json:"detail"`
	UDPStatus string `json:"udp_status"`

	// Reinstalled distinguishes a node that was re-credentialled in place from
	// a newly created one, so the terminal can say which happened and the audit
	// trail can record that a host key pin was reset.
	Reinstalled bool `json:"reinstalled"`
}

func (s *Service) usableTicket(ctx context.Context, token string) (*store.EnrollToken, error) {
	t, err := s.store.EnrollTokenByValue(ctx, token)
	if err != nil || !t.Usable(time.Now().UTC()) {
		return nil, ErrEnrollTokenInvalid
	}
	return t, nil
}

// AuthorizedKeyForToken returns the public key a pending enrollment should
// install. It deliberately reveals nothing else about the node.
func (s *Service) AuthorizedKeyForToken(ctx context.Context, token string) (string, error) {
	t, err := s.usableTicket(ctx, token)
	if err != nil {
		return "", err
	}
	return t.AuthorizedKey, nil
}

// RealmBinaryForToken serves the pinned realm build to an enrolling node, so
// machines with poor access to GitHub never have to fetch it themselves.
func (s *Service) RealmBinaryForToken(ctx context.Context, token, arch string) ([]byte, error) {
	if _, err := s.usableTicket(ctx, token); err != nil {
		return nil, err
	}
	return s.realm.Binary(ctx, arch)
}

func (s *Service) consumeEnrollTicket(ctx context.Context, report EnrollReport) (*EnrollOutcome, error) {
	s.enrollMu.Lock()
	defer s.enrollMu.Unlock()

	t, err := s.usableTicket(ctx, report.Token)
	if err != nil {
		return nil, err
	}
	init := model.InitSystem(report.InitSystem)
	if !init.Valid() {
		return nil, fmt.Errorf("不支持这台机器的服务管理程序 %q", report.InitSystem)
	}
	reinstalled, err := s.applyEnrollment(ctx, t, report, init)
	if err != nil {
		return nil, err
	}
	if err := s.store.MarkEnrollTokenUsed(context.WithoutCancel(ctx), report.Token); err != nil {
		return nil, err
	}
	return &EnrollOutcome{NodeID: t.NodeID, Name: t.NodeName, Reinstalled: reinstalled}, nil
}

// CompleteEnroll turns a reporting script into a managed node, then
// immediately dials the node to confirm the panel can actually reach it.
func (s *Service) CompleteEnroll(ctx context.Context, report EnrollReport) (*EnrollOutcome, error) {
	outcome, err := s.consumeEnrollTicket(ctx, report)
	if err != nil {
		return nil, err
	}

	// Registering a node the panel cannot dial is worse than useless: it looks
	// healthy in the list and fails at the worst moment. Probe now and report
	// the verdict while the operator is still at the terminal.
	//
	// The probe is detached from the caller's cancellation on purpose. Every
	// write above has already landed and the token is spent, so from here on
	// the only question is whether the panel's record of the node ends up
	// matching reality. Inheriting the request context means an operator who
	// hits Ctrl-C — or a proxy that gives up on the request — also cancels the
	// status write, leaving the node recorded as whatever it was before.
	probeCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), enrollProbeTimeout)
	defer cancel()

	result, err := s.ProbeNode(probeCtx, outcome.NodeID)
	if err != nil {
		lead := "节点已登记，但面板拨号失败："
		if outcome.Reinstalled {
			lead = "节点凭据已更新，但面板拨号失败："
		}
		outcome.Detail = lead + err.Error()
		return outcome, nil
	}

	outcome.Verified = true
	outcome.Detail = fmt.Sprintf("面板已成功连接：%s/%s %s，realm %s",
		result.Facts.OSID, result.Facts.Arch, result.Facts.InitSystem,
		cmp.Or(result.Facts.RealmVersion, "未安装"))

	switch {
	case result.UDP == nil || result.UDP.Supported == nil:
		outcome.UDPStatus = "未知"
	case *result.UDP.Supported:
		outcome.UDPStatus = "通"
	default:
		outcome.UDPStatus = "不通"
	}
	return outcome, nil
}

// applyEnrollment either turns forwarding on for the ticket's machine or, when
// it already forwards, re-credentials it in place. It reports which.
//
// Re-credentialling keeps every route hop, port allocation and jump-host
// reference pointing at the machine. Only what the reinstall actually
// invalidated is replaced.
//
// Clearing HostKey is the one dangerous line here. That pin is what stops a
// machine on the path from impersonating a node and collecting the panel's
// root session, so it is never dropped on a whim — only when an operator has
// explicitly said this machine was rebuilt. The caller audits it.
func (s *Service) applyEnrollment(ctx context.Context, t *store.EnrollToken,
	report EnrollReport, init model.InitSystem) (reinstalled bool, err error) {

	node, err := s.store.NodeByID(ctx, t.NodeID)
	if reinstalled = err == nil; !reinstalled {
		if !errors.Is(err, store.ErrNotFound) {
			return false, err
		}
		node = &model.Node{
			ID:           t.NodeID,
			Host:         t.Host,
			SSHPort:      t.SSHPort,
			SSHUser:      t.SSHUser,
			ViaNodeID:    t.ViaNodeID,
			PortStart:    t.PortStart,
			PortEnd:      t.PortEnd,
			SkipUDPProbe: t.SkipUDPProbe,
		}
		if node.Host == "" {
			// Behind a proxy or CDN the request arrives from someone else's
			// address, so the one the machine found for itself comes first.
			for _, raw := range []string{report.PublicIP, report.RemoteIP} {
				ip := net.ParseIP(strings.TrimSpace(raw))
				if ip != nil && !ip.IsUnspecified() && (raw == report.RemoteIP || ip.IsGlobalUnicast() && !ip.IsPrivate()) {
					node.Host = ip.String()
					break
				}
			}
			if node.Host == "" {
				return false, model.ErrNodeHostEmpty
			}
		}
		if node.SSHPort == 0 {
			node.SSHPort = report.SSHPort
			if node.SSHPort < 1 || node.SSHPort > 65535 {
				node.SSHPort = 22
			}
		}
	}
	node.AuthType = model.AuthKey
	node.AuthSecret = t.PrivateKey
	node.HostKey = ""
	node.Arch = report.Arch
	node.OSID = report.OSID
	node.InitSystem = init
	node.RealmVersion = report.RealmVersion
	node.Status = model.StatusUnknown
	// A rebuilt machine may well answer differently, and the old verdict
	// would otherwise stand unchallenged until something re-probed. A route's
	// ListenIPv6 is left alone: it states an intent, not a fact about the
	// machine, and the next probe decides whether it can still be honoured.
	node.UDPCapable = nil
	node.IPv6Capable = nil
	if reinstalled {
		return true, s.store.UpdateNode(ctx, node)
	}
	return false, s.store.CreateNode(ctx, node)
}
