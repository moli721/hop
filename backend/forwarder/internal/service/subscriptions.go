package service

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/store"
	"github.com/moli721/hop/backend/forwarder/internal/subscription"
)

var ErrSubscriptionPolicy = errors.New("subscription policy denies this operation")

type SubscriptionInput struct {
	Name    string
	UserIDs []int64
}
type SubscriptionPatch struct {
	Name       *string         `json:"name"`
	Enabled    *bool           `json:"enabled"`
	QuotaBytes *int64          `json:"quota_bytes"`
	ExpiresAt  json.RawMessage `json:"expires_at"`
	InfoNodes  *bool           `json:"info_nodes"`
	UserIDs    *[]int64        `json:"user_ids"`
}

func newSubscriptionToken() (string, []byte, error) {
	b := make([]byte, 32)
	if _, e := rand.Read(b); e != nil {
		return "", nil, e
	}
	t := base64.RawURLEncoding.EncodeToString(b)
	h := sha256.Sum256([]byte(t))
	return t, h[:], nil
}

// validNodeSelection is 1..100 distinct node IDs, as a collection holds.
func validNodeSelection(ids []int64) error {
	if len(ids) < 1 || len(ids) > 100 {
		return errors.New("require 1..100 existing node IDs without group policy")
	}
	seen := make(map[int64]bool, len(ids))
	for _, id := range ids {
		if id <= 0 || seen[id] {
			return errors.New("invalid or duplicate node selection")
		}
		seen[id] = true
	}
	return nil
}

func (s *Service) ListSubscriptions(ctx context.Context) ([]*store.Subscription, error) {
	return s.store.ListSubscriptions(ctx)
}
func (s *Service) CreateSubscription(ctx context.Context, in SubscriptionInput) (*store.Subscription, string, error) {
	if err := model.ValidateDisplayName(in.Name); err != nil {
		return nil, "", err
	}
	if err := validNodeSelection(in.UserIDs); err != nil {
		return nil, "", err
	}
	token, hash, err := newSubscriptionToken()
	if err != nil {
		return nil, "", err
	}
	secret, err := s.sealSubscriptionToken(token)
	if err != nil {
		return nil, "", err
	}
	v := &store.Subscription{Name: strings.TrimSpace(in.Name)}
	if err = s.store.CreateSubscription(ctx, v, in.UserIDs, hash, secret); err != nil {
		return nil, "", err
	}
	return v, token, nil
}
func (s *Service) ResetSubscriptionToken(ctx context.Context, id int64) (string, error) {
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	t, h, e := newSubscriptionToken()
	if e != nil {
		return "", e
	}
	secret, e := s.sealSubscriptionToken(t)
	if e != nil {
		return "", e
	}
	if e = s.store.ResetSubscriptionToken(ctx, id, h, secret); e != nil {
		return "", e
	}
	return t, nil
}
func (s *Service) UpdateSubscription(ctx context.Context, id int64, p SubscriptionPatch) (*store.Subscription, error) {
	if _, e := s.store.SubscriptionByID(ctx, id); e != nil {
		return nil, e
	}
	if (p.Name == nil && p.InfoNodes == nil && p.UserIDs == nil) || p.Enabled != nil || p.QuotaBytes != nil || p.ExpiresAt != nil {
		return nil, ErrSubscriptionPolicy
	}
	if p.Name != nil {
		if e := model.ValidateDisplayName(*p.Name); e != nil {
			return nil, e
		}
	}
	if p.UserIDs != nil {
		if e := validNodeSelection(*p.UserIDs); e != nil {
			return nil, e
		}
		if e := s.store.SetSubscriptionMembers(ctx, id, *p.UserIDs); e != nil {
			return nil, e
		}
	}
	if p.Name != nil {
		if e := s.store.RenameSubscription(ctx, id, strings.TrimSpace(*p.Name)); e != nil {
			return nil, e
		}
	}
	if p.InfoNodes != nil {
		if e := s.store.SetSubscriptionInfoNodes(ctx, id, *p.InfoNodes); e != nil {
			return nil, e
		}
	}
	return s.store.SubscriptionByID(ctx, id)
}
func (s *Service) DeleteSubscription(ctx context.Context, id int64) error {
	return s.store.DeleteSubscription(ctx, id)
}
func (s *Service) RenderSubscription(ctx context.Context, id int64, token, format string) (subscription.Result, error) {
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	var v *store.Subscription
	var e error
	if token != "" {
		if len(token) != 43 {
			return subscription.Result{}, store.ErrNotFound
		}
		h := sha256.Sum256([]byte(token))
		v, e = s.store.SubscriptionByHash(ctx, h[:])
	} else {
		v, e = s.store.SubscriptionByID(ctx, id)
	}
	if e != nil {
		return subscription.Result{}, store.ErrNotFound
	}
	nodes := []subscription.Node{}
	members := []*model.SingBoxUser{}
	for _, m := range v.Members {
		u, e := s.store.SingBoxUserByID(ctx, m.UserID)
		if e == nil {
			members = append(members, u)
		}
		if e != nil || !u.Enabled || u.Status == model.SingBoxStatusError || u.QuotaPausedAt != nil || (!u.ExpiresAt.IsZero() && !time.Now().Before(u.ExpiresAt)) {
			continue
		}
		n, e := s.store.NodeByID(ctx, u.NodeID)
		if e != nil {
			return subscription.Result{}, store.ErrNotFound
		}
		b, e := s.ExportSingBoxBundle(ctx, m.UserID, strings.Trim(n.Host, "[]"))
		if e != nil {
			return subscription.Result{}, store.ErrNotFound
		}
		link, _ := b["link"].(string)
		config, _ := b["config"].(json.RawMessage)
		if config == nil {
			if raw, ok := b["config"].([]byte); ok {
				config = raw
			}
		}
		nodes = append(nodes, subscription.Node{Name: u.Name + " / " + n.Name + " / " + string(u.Protocol), Link: link, Config: config})
	}
	usage := collectionUsage(members)
	// With no node left to serve, the link still answers: one placeholder
	// says why, so the person sees it after updating instead of an error.
	var notices []subscription.Node
	if len(nodes) == 0 {
		notices = append(notices, subscription.InfoNode(unavailableNotice(members, time.Now())))
	}
	if v.InfoNodes {
		notices = append(notices, usageInfoNodes(usage)...)
	}
	r, e := subscription.Render(format, append(notices, nodes...))
	r.Name = v.Name
	r.Usage = usage
	return r, e
}

// usageInfoNodes names the expiry and the remaining traffic as placeholder
// nodes, for clients that ignore the subscription-userinfo header.
func usageInfoNodes(u subscription.Usage) []subscription.Node {
	expiry := "⏳ 长期有效"
	if u.Expire != nil {
		expiry = "⏳ 到期 " + u.Expire.In(trafficZone).Format("2006-01-02")
	}
	used := u.Upload + u.Download
	traffic := fmt.Sprintf("📊 已用 %s（不限量）", formatBytes(used))
	if u.Total > 0 {
		traffic = fmt.Sprintf("📊 剩余 %s / %s", formatBytes(max(u.Total-used, 0)), formatBytes(u.Total))
	}
	return []subscription.Node{subscription.InfoNode(expiry), subscription.InfoNode(traffic)}
}

// unavailableNotice says why a collection has no node to serve.
func unavailableNotice(members []*model.SingBoxUser, now time.Time) string {
	if len(members) == 0 {
		return "⚠️ 订阅里没有节点，请联系管理员"
	}
	expired, spent := true, true
	for _, u := range members {
		expired = expired && (u.Status == model.SingBoxStatusExpired || (!u.ExpiresAt.IsZero() && !now.Before(u.ExpiresAt)))
		spent = spent && (u.QuotaPausedAt != nil || u.Status == model.SingBoxStatusExhausted)
	}
	switch {
	case expired:
		return "⚠️ 订阅已到期，请联系管理员"
	case spent:
		return "⚠️ 流量已用完，请联系管理员"
	}
	return "⚠️ 节点暂不可用，请联系管理员"
}

// collectionUsage totals every node in a collection, including the ones it no
// longer serves: leaving out a node once it runs out would make the traffic
// already used go down. The allowance and expiry are those of the subscription
// as a whole, which keeps working until its last node runs out, so a single
// unlimited or permanent node makes the subscription unlimited or permanent.
func collectionUsage(users []*model.SingBoxUser) subscription.Usage {
	var usage subscription.Usage
	if len(users) == 0 {
		return usage
	}
	unlimited, permanent := false, false
	var expire time.Time
	for _, u := range users {
		usage.Upload += u.UsedIn
		usage.Download += u.UsedOut
		if q := u.QuotaBytes(); q == 0 {
			unlimited = true
		} else {
			usage.Total += q
		}
		if u.ExpiresAt.IsZero() {
			permanent = true
		} else if u.ExpiresAt.After(expire) {
			expire = u.ExpiresAt
		}
	}
	if unlimited {
		usage.Total = 0
	}
	if !permanent {
		usage.Expire = &expire
	}
	return usage
}

var ErrSubscriptionLinkUnavailable = errors.New("subscription link unavailable")
var ErrSubscriptionLinkCorrupt = errors.New("subscription link cannot be decrypted or verified")

func (s *Service) sealSubscriptionToken(token string) ([]byte, error) {
	if s.sealer == nil {
		return nil, errors.New("subscription encryption unavailable")
	}
	return s.sealer.Seal([]byte(token))
}

// SubscriptionLink returns the original download credential without changing it.
func (s *Service) SubscriptionLink(ctx context.Context, id int64) (string, error) {
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	hash, secret, err := s.store.SubscriptionTokenMaterial(ctx, id)
	if err != nil {
		return "", err
	}
	if len(secret) == 0 {
		return "", ErrSubscriptionLinkUnavailable
	}
	if s.sealer == nil {
		return "", ErrSubscriptionLinkCorrupt
	}
	plain, err := s.sealer.Open(secret)
	if err != nil {
		return "", ErrSubscriptionLinkCorrupt
	}
	actual := sha256.Sum256(plain)
	if subtle.ConstantTimeCompare(actual[:], hash) != 1 {
		return "", ErrSubscriptionLinkCorrupt
	}
	return string(plain), nil
}

func (s *Service) SubscriptionCandidates(ctx context.Context) ([]store.SubscriptionCandidate, error) {
	return s.store.SubscriptionCandidates(ctx)
}
