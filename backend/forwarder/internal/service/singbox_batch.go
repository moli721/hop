package service

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"sync"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/store"
)

const (
	maxBatchUsers    = 200
	batchConcurrency = 4
)

// SingBoxBatch asks for one change to many proxy nodes.
type SingBoxBatch struct {
	UserIDs          []int64    `json:"user_ids"`
	Action           string     `json:"action"`
	Bytes            *int64     `json:"bytes"`
	DaysDelta        float64    `json:"days_delta"`
	ExpiresAt        *time.Time `json:"expires_at"`
	Permanent        bool       `json:"permanent"`
	ApplyToPermanent bool       `json:"apply_to_permanent"`
}

// SingBoxBatchResult says what became of every node.
type SingBoxBatchResult struct {
	OK             bool               `json:"ok"`
	Action         string             `json:"action"`
	RequestedCount int                `json:"requested_count"`
	SucceededCount int                `json:"succeeded_count"`
	FailedCount    int                `json:"failed_count"`
	SkippedCount   int                `json:"skipped_count"`
	Succeeded      []int64            `json:"succeeded"`
	Failed         []SingBoxBatchNote `json:"failed"`
	Skipped        []SingBoxBatchNote `json:"skipped"`
}

type SingBoxBatchNote struct {
	ID     int64  `json:"id"`
	Name   string `json:"name"`
	Error  string `json:"error,omitempty"`
	Reason string `json:"reason,omitempty"`
}

// batchSkip says why an action makes no sense for a node.
type batchSkip string

func (e batchSkip) Error() string { return string(e) }

func (b *SingBoxBatch) check(now time.Time) error {
	invalidIDs := fmt.Errorf("请选择 1–%d 个有效的代理节点", maxBatchUsers)
	if len(b.UserIDs) == 0 || len(b.UserIDs) > maxBatchUsers {
		return invalidIDs
	}
	for _, id := range b.UserIDs {
		if id <= 0 {
			return invalidIDs
		}
	}
	b.Action = strings.ToLower(strings.TrimSpace(b.Action))
	switch b.Action {
	case "delete", "enable", "disable", "reset_usage":
	case "extend_expiry":
		if b.DaysDelta == 0 || b.DaysDelta < -3650 || b.DaysDelta > 3650 {
			return errors.New("批量增减天数必须在 -3650 到 +3650 之间且不能为 0")
		}
	case "set_expiry":
		if !b.Permanent && (b.ExpiresAt == nil || !b.ExpiresAt.After(now)) {
			return errors.New("请选择未来的到期时间，或选择设为永久有效")
		}
	case "top_up", "reduce_quota":
		if b.Bytes == nil || *b.Bytes <= 0 {
			return errors.New("批量增减流量额度必须大于 0")
		}
	case "set_quota":
		if b.Bytes == nil || *b.Bytes < 0 {
			return errors.New("周期流量上限必须大于或等于 0（0 表示不限流量）")
		}
	default:
		return errors.New("不支持的批量操作类型")
	}
	return nil
}

// BatchSingBoxUsers changes many proxy nodes: one after another on each
// machine, a few machines at a time.
func (s *Service) BatchSingBoxUsers(ctx context.Context, b SingBoxBatch) (*SingBoxBatchResult, error) {
	if err := b.check(time.Now()); err != nil {
		return nil, err
	}
	users, err := s.store.ListSingBoxUsers(ctx)
	if err != nil {
		return nil, err
	}
	byID := make(map[int64]*model.SingBoxUser, len(users))
	for _, u := range users {
		byID[u.ID] = u
	}

	r := &SingBoxBatchResult{Action: b.Action, Succeeded: []int64{}, Failed: []SingBoxBatchNote{}, Skipped: []SingBoxBatchNote{}}
	seen := map[int64]bool{}
	var machines []int64
	onMachine := map[int64][]*model.SingBoxUser{}
	for _, id := range b.UserIDs {
		if seen[id] {
			continue
		}
		seen[id] = true
		u := byID[id]
		switch {
		case u == nil && b.Action == "delete":
			r.Skipped = append(r.Skipped, SingBoxBatchNote{ID: id, Name: fmt.Sprintf("#%d", id), Reason: "节点已不存在"})
		case u == nil:
			r.Failed = append(r.Failed, SingBoxBatchNote{ID: id, Name: fmt.Sprintf("#%d", id), Error: "节点不存在"})
		case b.Action != "delete" && u.Source != model.SingBoxManaged:
			r.Skipped = append(r.Skipped, SingBoxBatchNote{ID: id, Name: u.Name, Reason: "外部未接管节点不支持此操作"})
		default:
			if onMachine[u.NodeID] == nil {
				machines = append(machines, u.NodeID)
			}
			onMachine[u.NodeID] = append(onMachine[u.NodeID], u)
		}
	}

	outcomes := make(map[int64]error, len(seen))
	var mu sync.Mutex
	var wg sync.WaitGroup
	slots := make(chan struct{}, batchConcurrency)
	for _, machine := range machines {
		wg.Add(1)
		go func() {
			defer wg.Done()
			slots <- struct{}{}
			defer func() { <-slots }()
			for _, u := range onMachine[machine] {
				err := s.batchOne(ctx, b, u)
				mu.Lock()
				outcomes[u.ID] = err
				mu.Unlock()
			}
		}()
	}
	wg.Wait()

	for _, machine := range machines {
		for _, u := range onMachine[machine] {
			var skip batchSkip
			switch err := outcomes[u.ID]; {
			case err == nil:
				r.Succeeded = append(r.Succeeded, u.ID)
			case errors.As(err, &skip):
				r.Skipped = append(r.Skipped, SingBoxBatchNote{ID: u.ID, Name: u.Name, Reason: string(skip)})
			default:
				r.Failed = append(r.Failed, SingBoxBatchNote{ID: u.ID, Name: u.Name, Error: err.Error()})
			}
		}
	}
	r.OK = len(r.Failed) == 0
	r.RequestedCount = len(seen)
	r.SucceededCount, r.FailedCount, r.SkippedCount = len(r.Succeeded), len(r.Failed), len(r.Skipped)
	return r, nil
}

func (s *Service) batchOne(ctx context.Context, b SingBoxBatch, u *model.SingBoxUser) error {
	limit := 30 * time.Second
	if b.Action == "delete" {
		limit = 45 * time.Second
	}
	ctx, cancel := context.WithTimeout(ctx, limit)
	defer cancel()

	switch b.Action {
	case "delete":
		if err := s.DeleteSingBoxUser(ctx, u.ID); !errors.Is(err, store.ErrNotFound) {
			return err
		}
		return nil
	case "enable", "disable":
		return s.SetSingBoxEnabled(ctx, u.ID, b.Action == "enable")
	case "reset_usage":
		return s.ResetSingBoxUsage(ctx, u.ID)
	case "top_up":
		if u.QuotaBytes() == 0 {
			return batchSkip("不限额度节点无需加量")
		}
		return s.AddSingBoxTopUp(ctx, u.ID, *b.Bytes)
	case "reduce_quota":
		if u.QuotaBytes() == 0 {
			return batchSkip("不限额度节点无法减量，可使用重设总额度")
		}
		return s.ReduceSingBoxQuota(ctx, u.ID, *b.Bytes)
	case "set_quota":
		return s.UpdateSingBoxUser(ctx, u.ID, SingBoxUserUpdate{
			Name: u.Name, QuotaBytes: *b.Bytes, PeriodDays: u.PeriodDays, ExpiresAt: u.ExpiresAt, Enabled: u.Enabled,
			UploadLimitMbps: u.UploadLimitBps / 1_000_000, DownloadLimitMbps: u.DownloadLimitBps / 1_000_000,
		})
	case "set_expiry":
		if b.Permanent {
			return s.SetSingBoxExpiry(ctx, u.ID, time.Time{})
		}
		return s.SetSingBoxExpiry(ctx, u.ID, *b.ExpiresAt)
	}
	until, err := b.extended(u.ExpiresAt, time.Now())
	if err != nil {
		return err
	}
	return s.SetSingBoxExpiry(ctx, u.ID, until)
}

// extended moves an expiry by the days asked for. One that has passed is
// extended from now.
func (b SingBoxBatch) extended(expires, now time.Time) (time.Time, error) {
	switch {
	case expires.IsZero() && (!b.ApplyToPermanent || b.DaysDelta <= 0):
		return expires, batchSkip("永久节点保持不变")
	case !expires.IsZero() && !expires.After(now) && b.DaysDelta <= 0:
		return expires, batchSkip("节点已过期，无需再缩短有效期")
	}
	from := now
	if expires.After(now) {
		from = expires
	}
	until := from.Add(time.Duration(b.DaysDelta * 24 * float64(time.Hour))).Truncate(time.Second)
	if !until.After(now) {
		return expires, batchSkip("扣减后时间早于当前时间，已跳过")
	}
	return until, nil
}
