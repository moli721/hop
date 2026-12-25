package service

import (
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/singbox"
	"github.com/moli721/hop/backend/forwarder/internal/sshx"
	"github.com/moli721/hop/backend/forwarder/internal/store"
)

type SingBoxUserInput struct {
	NodeID            int64                 `json:"node_id"`
	Name              string                `json:"name"`
	Protocol          model.SingBoxProtocol `json:"protocol"`
	Port              int                   `json:"port"`
	QuotaBytes        int64                 `json:"quota_bytes"`
	Cipher            string                `json:"cipher"`
	AccessDays        int                   `json:"access_days"`
	ExpiresAt         time.Time             `json:"expires_at"`
	UploadLimitMbps   int64                 `json:"upload_limit_mbps"`
	DownloadLimitMbps int64                 `json:"download_limit_mbps"`
	SingBoxAddressInput
}

type SingBoxUserUpdate struct {
	Name              string    `json:"name"`
	QuotaBytes        int64     `json:"quota_bytes"`
	PeriodDays        int       `json:"period_days"`
	ExpiresAt         time.Time `json:"expires_at"`
	Enabled           bool      `json:"enabled"`
	UploadLimitMbps   int64     `json:"upload_limit_mbps"`
	DownloadLimitMbps int64     `json:"download_limit_mbps"`
	SingBoxAddressInput
}

func (s *Service) UpdateSingBoxUser(ctx context.Context, id int64, in SingBoxUserUpdate) error {
	u, err := s.store.SingBoxUserByID(ctx, id)
	if err != nil {
		return err
	}
	if err := singBoxChangeable(u); err != nil {
		return err
	}
	if in.UploadLimitMbps < 0 || in.DownloadLimitMbps < 0 || in.UploadLimitMbps > 100000 || in.DownloadLimitMbps > 100000 {
		return model.ErrSingBoxRate
	}
	in.ExpiresAt = in.ExpiresAt.UTC()
	// An expired node may still be edited, as long as its expiry stays.
	if !in.ExpiresAt.IsZero() && !in.ExpiresAt.Equal(u.ExpiresAt) && !in.ExpiresAt.After(time.Now().UTC()) {
		return errSingBoxExpiryPast
	}
	if in.PeriodDays < 1 || in.PeriodDays > 3650 {
		return model.ErrSingBoxPeriod
	}
	node, err := s.store.NodeByID(ctx, u.NodeID)
	if err != nil {
		return err
	}
	at, err := s.address(node, u.SingBoxAddress, in.SingBoxAddressInput)
	if err != nil {
		return err
	}
	edit := store.SingBoxEdit{
		Name: strings.TrimSpace(in.Name), QuotaBytes: in.QuotaBytes, PeriodDays: in.PeriodDays, ExpiresAt: in.ExpiresAt,
		UploadLimitBps: rateBps(in.UploadLimitMbps), DownloadLimitBps: rateBps(in.DownloadLimitMbps), Address: at,
	}
	before, err := s.store.EditSingBoxUser(ctx, id, edit)
	if err != nil {
		return err
	}
	if before.UploadLimitBps != edit.UploadLimitBps || before.DownloadLimitBps != edit.DownloadLimitBps || before.RateLimitError != "" {
		if err := s.limitSingBox(ctx, node, id); err != nil {
			return err
		}
	}
	if before.Enabled != in.Enabled {
		return s.SetSingBoxEnabled(ctx, id, in.Enabled)
	}
	s.settleSingBoxNow(ctx, before)
	return nil
}

// SingBoxUserView is a proxy node with the machine it runs on and where
// clients reach it. Its address family is the one in effect.
type SingBoxUserView struct {
	*model.SingBoxUser
	NodeName      string `json:"node_name"`
	EffectiveHost string `json:"effective_host"`
	EffectivePort int    `json:"effective_port"`
	NodeIPv4      string `json:"node_ipv4"`
	NodeIPv6      string `json:"node_ipv6"`
}

func viewSingBoxUser(u *model.SingBoxUser, node *model.Node) *SingBoxUserView {
	own, at := machineEndpoints(node), entryOf(u, node)
	shown := *u
	shown.AddressFamily = at.family
	return &SingBoxUserView{&shown, node.Name, cmp.Or(u.PublicHost, at.host()), at.port, own.v4, own.v6}
}

type SingBoxDiscovery struct {
	NodeID   int64                 `json:"node_id"`
	Path     string                `json:"path"`
	Tag      string                `json:"tag"`
	Protocol model.SingBoxProtocol `json:"protocol"`
	Port     int                   `json:"port"`
	Running  bool                  `json:"running"`
}

var (
	ErrSingBoxNotManaged     = errors.New("这个节点不是面板创建的，不支持此操作")
	ErrSingBoxQuotaExhausted = errors.New("流量额度已用完，请先加量或重置流量")
	ErrSingBoxExpired        = errors.New("节点已到期，请先延长有效期")

	errSingBoxExpiryPast = errors.New("到期时间必须晚于现在")
	errSingBoxIncomplete = errors.New("这个节点没有创建完整，请删除后重新创建")
)

// singBoxChangeable refuses a node the panel only found, and one that is still
// being created or never got finished: creating it writes the whole record.
func singBoxChangeable(u *model.SingBoxUser) error {
	if u.Source != model.SingBoxManaged {
		return ErrSingBoxNotManaged
	}
	if u.Status == model.SingBoxStatusError {
		return errSingBoxIncomplete
	}
	return nil
}

func (s *Service) SetSingBoxExpiry(ctx context.Context, id int64, expiresAt time.Time) error {
	expiresAt = expiresAt.UTC()
	if !expiresAt.IsZero() && !expiresAt.After(time.Now().UTC()) {
		return errSingBoxExpiryPast
	}
	u, err := s.store.SingBoxUserByID(ctx, id)
	if err != nil {
		return err
	}
	if err := singBoxChangeable(u); err != nil {
		return err
	}
	if err := s.store.SetSingBoxExpiry(ctx, id, expiresAt); err != nil {
		return err
	}
	s.settleSingBoxNow(ctx, u)
	return nil
}

func (s *Service) ListSingBoxUsers(ctx context.Context) ([]*SingBoxUserView, error) {
	users, err := s.store.ListSingBoxUsers(ctx)
	if err != nil {
		return nil, err
	}
	nodes, err := s.store.ListNodes(ctx)
	if err != nil {
		return nil, err
	}
	byID := make(map[int64]*model.Node, len(nodes))
	for _, n := range nodes {
		byID[n.ID] = n
	}
	out := make([]*SingBoxUserView, 0, len(users))
	for _, u := range users {
		if node := byID[u.NodeID]; node != nil {
			out = append(out, viewSingBoxUser(u, node))
		}
	}
	return out, nil
}

// SingBoxUser returns one proxy node as the list shows it.
func (s *Service) SingBoxUser(ctx context.Context, id int64) (*SingBoxUserView, error) {
	u, err := s.store.SingBoxUserByID(ctx, id)
	if err != nil {
		return nil, err
	}
	node, err := s.store.NodeByID(ctx, u.NodeID)
	if err != nil {
		return nil, err
	}
	return viewSingBoxUser(u, node), nil
}

// ScanSingBox discovers the standalone installer's fragments without writing
// to them. Discovery deliberately returns protocol/port metadata only; the
// source JSON remains on the node until an explicit adoption workflow exists.
func (s *Service) ScanSingBox(ctx context.Context, nodeID int64) ([]SingBoxDiscovery, error) {
	node, err := s.store.NodeByID(ctx, nodeID)
	if err != nil {
		return nil, err
	}
	client, err := s.pool.Get(ctx, node)
	if err != nil {
		return nil, err
	}
	res, err := sshx.Run(ctx, client.Client, `for f in /etc/sing-box/conf.d/*.json; do [ -f "$f" ] || continue; printf 'FILE:%s\n' "$f"; cat "$f"; printf '\nEND\n'; done; if command -v systemctl >/dev/null 2>&1 && systemctl is-active sing-box >/dev/null 2>&1; then echo SERVICE:running; elif pgrep -x sing-box >/dev/null 2>&1; then echo SERVICE:running; else echo SERVICE:stopped; fi`)
	if err != nil {
		return nil, err
	}
	serviceRunning := strings.Contains(res.Stdout, "SERVICE:running")
	var out []SingBoxDiscovery
	for _, part := range strings.Split(res.Stdout, "\nEND\n") {
		line := strings.TrimSpace(part)
		if !strings.HasPrefix(line, "FILE:") {
			continue
		}
		lines := strings.SplitN(line, "\n", 2)
		if len(lines) != 2 {
			continue
		}
		path, raw := strings.TrimPrefix(lines[0], "FILE:"), lines[1]
		var cfg struct {
			Inbounds []struct {
				Type string `json:"type"`
				Tag  string `json:"tag"`
				Port int    `json:"listen_port"`
			} `json:"inbounds"`
		}
		if err := json.Unmarshal([]byte(raw), &cfg); err != nil {
			continue
		}
		for _, in := range cfg.Inbounds {
			protocol := model.SingBoxProtocol(in.Type)
			switch in.Type {
			case "shadowsocks":
				protocol = model.SingBoxSS2022
			case "vless":
				protocol = model.SingBoxVLESSReality
			case "anytls", "hysteria2", "tuic", "trojan", "vmess":
			}
			if !protocol.Valid() || in.Port == 0 {
				continue
			}
			d := SingBoxDiscovery{NodeID: nodeID, Path: path, Tag: in.Tag, Protocol: protocol, Port: in.Port, Running: serviceRunning}
			out = append(out, d)
			if _, err := s.store.SingBoxUserByNodePort(ctx, nodeID, in.Port); errors.Is(err, store.ErrNotFound) {
				now := time.Now().UTC()
				external := &model.SingBoxUser{NodeID: nodeID, Name: in.Tag, Protocol: protocol, Port: in.Port,
					Enabled: serviceRunning, Source: model.SingBoxExternal,
					Status: model.SingBoxStatusUnknown, ServiceName: "sing-box", ConfigPath: path, PeriodDays: 30,
					ExternalPath: path, BaseQuotaBytes: 1, PeriodStartedAt: now, PeriodEndsAt: now.Add(30 * 24 * time.Hour)}
				if serviceRunning {
					external.Status = model.SingBoxStatusRunning
				} else {
					external.Status = model.SingBoxStatusStopped
				}
				external.ExpiresAt = now.Add(365 * 24 * time.Hour)
				if err := s.store.CreateSingBoxUser(ctx, external); err != nil {
					s.log.Debug("store external sing-box discovery", "path", path, "error", err)
				}
			}
		}
	}
	return out, nil
}

func (s *Service) CreateSingBoxUser(ctx context.Context, in SingBoxUserInput) (*model.SingBoxUser, error) {
	return s.createSingBoxUser(ctx, in, singBoxCreateOps{
		ports: func(ctx context.Context, node *model.Node) (map[int]bool, error) {
			return s.newLiveLookup(nil).UsedPortsOnNode(ctx, node.ID, nil)
		},
		deploy: s.deploySingBoxUser, cleanup: s.removeSingBoxUser,
	})
}

func (s *Service) createSingBoxUser(ctx context.Context, in SingBoxUserInput, ops singBoxCreateOps) (*model.SingBoxUser, error) {
	// Serialize allocation and reservation with other creates and adoptions.
	release, err := s.lockSingBoxAdoption(ctx)
	if err != nil {
		return nil, err
	}
	defer release()
	node, err := s.store.NodeByID(ctx, in.NodeID)
	if err != nil {
		return nil, err
	}
	if in.QuotaBytes < 0 {
		return nil, model.ErrSingBoxQuota
	}
	expiresAt := in.ExpiresAt.UTC()
	if expiresAt.IsZero() && in.AccessDays > 0 {
		expiresAt = time.Now().UTC().Add(time.Duration(in.AccessDays) * 24 * time.Hour)
	}
	if !expiresAt.IsZero() && !expiresAt.After(time.Now().UTC()) {
		return nil, errSingBoxExpiryPast
	}
	at, err := s.address(node, model.SingBoxAddress{}, in.SingBoxAddressInput)
	if err != nil {
		return nil, err
	}
	used, err := ops.ports(ctx, node)
	if err != nil {
		return nil, err
	}
	port, err := selectSingBoxPort(ctx, node, in.Port, used, func(ctx context.Context, port int) (bool, error) { return s.store.PortClaimed(ctx, node.ID, port, 0) })
	if err != nil {
		return nil, err
	}

	periodStart := time.Now().UTC()
	u := &model.SingBoxUser{
		NodeID: node.ID, Name: strings.TrimSpace(in.Name), Protocol: in.Protocol,
		Port: port, Enabled: false, Source: model.SingBoxManaged,
		Status: model.SingBoxStatusError, BaseQuotaBytes: in.QuotaBytes, PeriodDays: 30,
		PeriodStartedAt: periodStart, PeriodEndsAt: periodStart.Add(30 * 24 * time.Hour), ExpiresAt: expiresAt,
		ServiceName: "pending", ConfigPath: "pending",
		UploadLimitBps: rateBps(in.UploadLimitMbps), DownloadLimitBps: rateBps(in.DownloadLimitMbps),
		SingBoxAddress: at,
	}
	if err := u.Validate(); err != nil {
		return nil, err
	}
	bundle, err := singbox.Generate(u.Protocol, u.Name, u.Port, "/etc/hop-forwarder/singbox/pending", in.Cipher)
	if err != nil {
		return nil, err
	}
	sealed, err := s.sealer.Seal(mustJSON(bundle))
	if err != nil {
		return nil, err
	}
	u.ConfigBlob = sealed
	if err := s.store.CreateSingBoxUser(ctx, u); err != nil {
		return nil, err
	}
	// The ID now belongs to this operation. A failed INSERT must never
	// trigger cleanup of another user's existing reservation.
	remoteTouched := false
	rollback := func(cause error) (*model.SingBoxUser, error) {
		removed := false
		err := rollbackSingBoxCreation(ctx, cause, remoteTouched,
			func(ctx context.Context) error { return ops.cleanup(ctx, node, u) },
			func(ctx context.Context) error {
				err := s.store.DeleteSingBoxUser(ctx, u.ID)
				removed = err == nil
				return err
			},
			func(ctx context.Context) error {
				u.Enabled, u.Status = false, model.SingBoxStatusError
				return s.store.UpdateSingBoxUser(ctx, u)
			})
		if !removed {
			return u, err
		}
		return nil, err
	}
	u.ServiceName = fmt.Sprintf("hop-forwarder-singbox-%d", u.ID)
	u.ConfigPath = fmt.Sprintf("/etc/hop-forwarder/singbox/%d/config.json", u.ID)
	bundle, err = singbox.Generate(u.Protocol, u.Name, u.Port, fmt.Sprintf("/etc/hop-forwarder/singbox/%d", u.ID), in.Cipher)
	if err != nil {
		return rollback(err)
	}
	u.ConfigBlob, err = s.sealer.Seal(mustJSON(bundle))
	if err != nil {
		return rollback(err)
	}
	if err := s.store.UpdateSingBoxUser(ctx, u); err != nil {
		return rollback(err)
	}
	remoteTouched = true // Even a failed SSH write may have reached the node.
	if err := ops.deploy(ctx, node, u, bundle); err != nil {
		return rollback(err)
	}
	u.Enabled, u.Status = true, model.SingBoxStatusStopped
	if err := s.store.UpdateSingBoxUser(ctx, u); err != nil {
		return rollback(err)
	}

	return u, nil
}

// AdoptSingBoxUser migrates one discovered fragment out of the shared
// installer service into the per-user namespace. The shared service is stopped
// only if it was running; failures restore its fragment and prior running state.
func (s *Service) AdoptSingBoxUser(ctx context.Context, id int64, quota int64) error {
	release, err := s.lockSingBoxAdoption(ctx)
	if err != nil {
		return err
	}
	defer release()
	// Read the source only after acquiring the gate: a queued request must not
	// roll back the independently managed service a prior request just created.
	u, err := s.store.SingBoxUserByID(ctx, id)
	if err != nil {
		return err
	}
	if u.Source != model.SingBoxExternal {
		return ErrSingBoxNotManaged
	}
	if quota <= 0 {
		return model.ErrSingBoxQuota
	}
	node, err := s.store.NodeByID(ctx, u.NodeID)
	if err != nil {
		return err
	}
	client, err := s.pool.Get(ctx, node)
	if err != nil {
		return err
	}
	res, err := sshx.Run(ctx, client.Client, "cat "+shellQuote(u.ExternalPath))
	if err != nil {
		return err
	}
	if res.ExitCode != 0 {
		return fmt.Errorf("read external sing-box fragment: %s", strings.TrimSpace(res.Stderr))
	}
	bundle := &singbox.Bundle{Config: json.RawMessage(res.Stdout), Protocol: u.Protocol, Name: u.Name, Port: u.Port}
	now := time.Now().UTC()
	u.Source = model.SingBoxManaged
	u.Enabled = true
	u.Status = model.SingBoxStatusUnknown
	u.ServiceName = fmt.Sprintf("hop-forwarder-singbox-%d", u.ID)
	u.ConfigPath = fmt.Sprintf("/etc/hop-forwarder/singbox/%d/config.json", u.ID)
	u.BaseQuotaBytes = quota
	u.TopUpBytes, u.UsedIn, u.UsedOut, u.RawIn, u.RawOut = 0, 0, 0, 0, 0
	u.PeriodStartedAt, u.PeriodEndsAt = now, now.Add(time.Duration(u.PeriodDays)*24*time.Hour)
	u.ExpiresAt = now.Add(365 * 24 * time.Hour)
	u.ConfigBlob, err = s.sealer.Seal(mustJSON(bundle))
	if err != nil {
		return err
	}
	backup := u.ExternalPath + fmt.Sprintf(".hop-forwarder-backup-%d", u.ID)
	return handoverSingBox(ctx, node.InitSystem, u.ExternalPath, backup,
		func(ctx context.Context, cmd string) (string, error) {
			return sshx.RunCheck(ctx, client.Client, cmd)
		},
		func(ctx context.Context) error { return s.deploySingBoxUser(ctx, node, u, bundle) },
		func(ctx context.Context) error { return s.rollbackAdoptedSingBoxUser(ctx, node, u) },
		func(ctx context.Context) error {
			u.Status = model.SingBoxStatusStopped
			return s.store.UpdateSingBoxUser(ctx, u)
		})
}

func (s *Service) SetSingBoxEnabled(ctx context.Context, id int64, enabled bool) error {
	ctx, cancel := context.WithTimeout(ctx, 2*time.Minute)
	defer cancel()
	release, err := s.lockSingBox(ctx, id)
	if err != nil {
		return err
	}
	defer release()
	u, err := s.store.SingBoxUserByID(ctx, id)
	if err != nil {
		return err
	}
	if err := singBoxChangeable(u); err != nil {
		return err
	}
	if enabled {
		switch {
		case singBoxExpired(u, time.Now()):
			return ErrSingBoxExpired
		case singBoxOverQuota(u):
			return ErrSingBoxQuotaExhausted
		}
	}
	node, err := s.store.NodeByID(ctx, u.NodeID)
	if err != nil {
		return err
	}
	return s.switchSingBox(ctx, node, u, enabled, model.SingBoxStatusStopped)
}

func (s *Service) DeleteSingBoxUser(ctx context.Context, id int64) error {
	release, err := s.lockSingBox(ctx, id)
	if err != nil {
		return err
	}
	defer release()
	u, err := s.store.SingBoxUserByID(ctx, id)
	if err != nil {
		return err
	}
	if u.Source == model.SingBoxManaged {
		node, err := s.store.NodeByID(ctx, u.NodeID)
		if err != nil {
			return err
		}
		if err := s.removeSingBoxUser(ctx, node, u); err != nil {
			return err
		}
	}
	if err := s.store.DeleteSingBoxUser(ctx, id); err != nil {
		return err
	}
	for _, known := range []*sync.Map{&s.singBoxUnsure, &s.singBoxActive, &s.singBoxLimitTried} {
		known.Delete(id)
	}
	return nil
}

func (s *Service) AddSingBoxTopUp(ctx context.Context, id, bytes int64) error {
	return s.changeSingBoxQuota(ctx, id, func() error { return s.store.AddSingBoxTopUp(ctx, id, bytes) })
}

func (s *Service) SetSingBoxQuota(ctx context.Context, id, bytes int64) error {
	return s.changeSingBoxQuota(ctx, id, func() error { return s.store.SetSingBoxQuota(ctx, id, bytes) })
}

func (s *Service) ReduceSingBoxQuota(ctx context.Context, id, bytes int64) error {
	return s.changeSingBoxQuota(ctx, id, func() error { return s.store.ReduceSingBoxQuota(ctx, id, bytes) })
}

func (s *Service) ResetSingBoxUsage(ctx context.Context, id int64) error {
	return s.changeSingBoxQuota(ctx, id, func() error { return s.store.ResetSingBoxUsage(ctx, id) })
}

// changeSingBoxQuota saves a change to a node's quota or usage, and stops or
// starts the node when that is what it comes to.
func (s *Service) changeSingBoxQuota(ctx context.Context, id int64, save func() error) error {
	u, err := s.store.SingBoxUserByID(ctx, id)
	if err != nil {
		return err
	}
	if err := singBoxChangeable(u); err != nil {
		return err
	}
	if err := save(); err != nil {
		return err
	}
	s.settleSingBoxNow(ctx, u)
	return nil
}

// ExportSingBoxUser returns what a client needs to connect to a proxy node over
// the given address family, or over the node's own choice when it is empty.
func (s *Service) ExportSingBoxUser(ctx context.Context, id int64, family string) (map[string]any, error) {
	u, err := s.store.SingBoxUserByID(ctx, id)
	if err != nil {
		return nil, err
	}
	node, err := s.store.NodeByID(ctx, u.NodeID)
	if err != nil {
		return nil, err
	}
	at := entryOf(u, node)
	host, family, available, err := at.target(family)
	if err != nil {
		return nil, err
	}
	export, err := s.exportSingBox(u, host, at.port)
	if err != nil {
		return nil, err
	}
	export["address_family"], export["available_families"] = family, available
	return export, nil
}

// exportSingBox writes the client's side of a proxy node reached at host and
// port.
func (s *Service) exportSingBox(u *model.SingBoxUser, host string, port int) (map[string]any, error) {
	if u.Source != model.SingBoxManaged {
		return nil, ErrSingBoxNotManaged
	}
	plain, err := s.sealer.Open(u.ConfigBlob)
	if err != nil {
		return nil, err
	}
	var bundle singbox.Bundle
	if err := json.Unmarshal(plain, &bundle); err != nil {
		return nil, err
	}
	// Older adopted bundles contain only the original server JSON and no link
	// template. Derive client credentials on demand without rewriting the DB,
	// redeploying the service, or changing existing client passwords.
	bundle.Name, bundle.Port = u.Name, u.Port
	link, clientConfig, err := bundle.ExportClient(host, port)
	if err != nil {
		return nil, err
	}
	result := map[string]any{"protocol": bundle.Protocol, "name": u.Name, "port": port,
		"config": clientConfig, "link": link}
	var client struct {
		Outbounds []struct {
			Type string `json:"type"`
			TLS  struct {
				Insecure bool `json:"insecure"`
				Reality  struct {
					Enabled bool `json:"enabled"`
				} `json:"reality"`
			} `json:"tls"`
		} `json:"outbounds"`
	}
	if err := json.Unmarshal(clientConfig, &client); err != nil {
		return nil, fmt.Errorf("decode client export: %w", err)
	}
	for _, outbound := range client.Outbounds {
		if outbound.Type == "vless" {
			result["protocol"] = model.SingBoxVLESSTLS
			if outbound.TLS.Reality.Enabled {
				result["protocol"] = model.SingBoxVLESSReality
			}
		}
		if outbound.TLS.Insecure {
			result["warnings"] = []string{"此导出配置跳过 TLS 证书校验。连接前请确认目标地址和证书；如使用受信任证书，请在客户端开启证书校验并设置正确的 SNI。"}
			break
		}
	}
	if bundle.LinkTemplate == "" && (bundle.ClientParameters == nil || bundle.ClientParameters.SNI == "") {
		var original struct {
			Inbounds []struct {
				Port int `json:"listen_port"`
				TLS  struct {
					Enabled    bool   `json:"enabled"`
					ServerName string `json:"server_name"`
					Reality    struct {
						Enabled bool `json:"enabled"`
					} `json:"reality"`
				} `json:"tls"`
			} `json:"inbounds"`
		}
		if err := json.Unmarshal(bundle.Config, &original); err != nil {
			return nil, fmt.Errorf("decode original export: %w", err)
		}
		for _, inbound := range original.Inbounds {
			if inbound.Port == u.Port && inbound.TLS.Enabled && inbound.TLS.ServerName == "" && !inbound.TLS.Reality.Enabled {
				warnings, _ := result["warnings"].([]string)
				result["warnings"] = append(warnings, "服务端配置未提供可恢复的客户端 SNI；已按原始服务端配置导出并保留证书校验，未猜测或写入客户端专属参数。")
				break
			}
		}
	}
	return result, nil
}

func mustJSON(v any) []byte { b, _ := json.Marshal(v); return b }

func rateBps(mbps int64) int64 {
	if mbps <= 0 {
		return 0
	}
	return mbps * 1_000_000
}

func (s *Service) deploySingBoxUser(ctx context.Context, node *model.Node, u *model.SingBoxUser, bundle *singbox.Bundle) error {
	client, err := s.pool.Get(ctx, node)
	if err != nil {
		return fmt.Errorf("连接「%s」失败：%w", node.Name, err)
	}
	bin, err := s.applier.EnsureSingBox(ctx, client.Client, node.Name, node.Arch)
	if err != nil {
		return err
	}
	dir := fmt.Sprintf("/etc/hop-forwarder/singbox/%d", u.ID)
	if err := ensureSingBoxLinuxUser(ctx, client.Client, u.ID); err != nil {
		return fmt.Errorf("create isolated sing-box user: %w", err)
	}
	if _, err := sshx.RunCheck(ctx, client.Client, "mkdir -p "+shellQuote(dir)+" /var/lib/hop-forwarder-singbox/"+strconv.FormatInt(u.ID, 10)); err != nil {
		return err
	}
	config, _, err := singbox.WithAuditLog(bundle.Config, u.ID)
	if err != nil {
		return err
	}
	if err := sshx.WriteFile(ctx, client.Client, dir+"/config.json", config, "0600"); err != nil {
		return err
	}
	certCmd := fmt.Sprintf("if [ ! -s %s/server.crt ] || [ ! -s %s/server.key ]; then openssl req -x509 -newkey rsa:2048 -nodes -days 825 -subj '/CN=hop-forwarder' -keyout %s/server.key -out %s/server.crt >/dev/null 2>&1 && chmod 600 %s/server.key; fi", shellQuote(dir), shellQuote(dir), shellQuote(dir), shellQuote(dir), shellQuote(dir))
	if _, err := sshx.RunCheck(ctx, client.Client, certCmd); err != nil {
		return fmt.Errorf("create self-signed certificate: %w", err)
	}
	unit := fmt.Sprintf("[Unit]\nDescription=hop-forwarder sing-box user %d\nAfter=network-online.target\n[Service]\nUser=%s\nGroup=%s\nExecStart=%s -D /var/lib/hop-forwarder-singbox/%d -c %s run\nRestart=on-failure\nRestartSec=2\n[Install]\nWantedBy=multi-user.target\n", u.ID, singBoxLinuxUser(u.ID), singBoxLinuxUser(u.ID), bin, u.ID, dir+"/config.json")
	unitPath := "/etc/systemd/system/" + u.ServiceName + ".service"
	if _, err := sshx.RunCheck(ctx, client.Client, "chown -R "+shellQuote(singBoxLinuxUser(u.ID))+":"+shellQuote(singBoxLinuxUser(u.ID))+" "+shellQuote(dir)+" /var/lib/hop-forwarder-singbox/"+strconv.FormatInt(u.ID, 10)); err != nil {
		return err
	}
	if node.InitSystem == model.InitSystemd {
		if err := sshx.WriteFile(ctx, client.Client, unitPath, []byte(unit), "0644"); err != nil {
			return err
		}
		if _, err := sshx.RunCheck(ctx, client.Client, "systemctl daemon-reload && "+bin+" check -D /var/lib/hop-forwarder-singbox/"+strconv.FormatInt(u.ID, 10)+" -c "+shellQuote(dir+"/config.json")+" && systemctl enable --now "+shellQuote(u.ServiceName)+".service"); err != nil {
			return fmt.Errorf("start sing-box service: %w", err)
		}
	} else if node.InitSystem == model.InitOpenRC {
		script := fmt.Sprintf("#!/sbin/openrc-run\nname=%q\ndescription=%q\ncommand_user=%q\nsupervisor=supervise-daemon\ncommand=%q\ncommand_args=%q\ncommand_background=true\npidfile=%q\nrespawn_delay=2\nrespawn_max=0\ndepend() { need net; after firewall; }\n", u.ServiceName, fmt.Sprintf("hop-forwarder sing-box user %d", u.ID), singBoxLinuxUser(u.ID), bin, fmt.Sprintf("-D /var/lib/hop-forwarder-singbox/%d -c %s run", u.ID, dir+"/config.json"), "/run/"+u.ServiceName+".pid")
		path := "/etc/init.d/" + u.ServiceName
		if err := sshx.WriteFile(ctx, client.Client, path, []byte(script), "0755"); err != nil {
			return err
		}
		if _, err := sshx.RunCheck(ctx, client.Client, bin+" check -D /var/lib/hop-forwarder-singbox/"+strconv.FormatInt(u.ID, 10)+" -c "+shellQuote(dir+"/config.json")+" && rc-update add "+shellQuote(u.ServiceName)+" default && rc-service "+shellQuote(u.ServiceName)+" start"); err != nil {
			return fmt.Errorf("start sing-box OpenRC service: %w", err)
		}
	} else {
		return fmt.Errorf("unsupported init system %q on %s", node.InitSystem, node.Name)
	}
	if _, err := ensureSingBoxAccounting(ctx, client.Client, u.ID, u.Port, true); err != nil {
		return err
	}
	if err := applySingBoxRateLimit(ctx, client.Client, u); err != nil {
		u.RateLimitError = err.Error()
	} else {
		u.RateLimitError = ""
	}
	return nil
}

func (s *Service) remoteUnit(ctx context.Context, node *model.Node, u *model.SingBoxUser, action string) error {
	cmd, err := singBoxUnitCommand(node.InitSystem, u, action)
	if err != nil {
		return err
	}
	client, err := s.pool.Get(ctx, node)
	if err != nil {
		return &singBoxOperationError{"连不上机器，代理节点的运行状态没有改变", err}
	}
	if _, err := sshx.RunCheck(ctx, client.Client, cmd); err != nil {
		return &singBoxOperationError{"代理节点没能按要求启动或停止，请检查机器上的 sing-box 服务", err}
	}
	return nil
}

func (s *Service) removeSingBoxUser(ctx context.Context, node *model.Node, u *model.SingBoxUser) error {
	cmd, err := singBoxRemovalCommand(node.InitSystem, u)
	if err != nil {
		return err
	}
	client, err := s.pool.Get(ctx, node)
	if err != nil {
		return err
	}
	_, err = sshx.RunCheck(ctx, client.Client, cmd)
	if err == nil {
		if err := removeSingBoxRateLimit(ctx, client.Client, u.ID); err != nil {
			s.log.Warn("sing-box rate limit not removed", "user", u.Name, "error", err)
		}
		_, _ = sshx.Run(ctx, client.Client, "userdel "+shellQuote(singBoxLinuxUser(u.ID))+" 2>/dev/null || true")
	}
	return err
}

func shellQuote(s string) string { return "'" + strings.ReplaceAll(s, "'", "'\\''") + "'" }
