package service

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/model"
)

// singBoxActiveFor is how long after its last packet a node without
// connections, one that speaks UDP, still counts as in use.
const singBoxActiveFor = 30 * time.Second

// singBoxSwitchBudget is how long the collector waits for one node to stop or
// start. The machine goes on with it, and the next round finds it done.
const singBoxSwitchBudget = 8 * time.Second

// CollectSingBox adds up what the proxy nodes of a machine have carried, notes
// which are in use, and stops or starts those whose quota or expiry says so.
//
// Usage is read before anything is decided, so a node that is about to expire
// or to begin a new period is charged for what it did until then.
//
// What a machine has lost is put back last: one node whose rules it will not
// take keeps no other from being counted and stopped.
func (s *Service) CollectSingBox(ctx context.Context, node *model.Node) error {
	users, err := s.store.ListSingBoxUsersOnNode(ctx, node.ID)
	if err != nil {
		return err
	}
	var errs []error
	var sample *singBoxSample
	if node.Status != model.StatusOffline {
		sample, err = s.countSingBox(ctx, node, users)
		errs = append(errs, err)
	}
	if users, err = s.store.ListSingBoxUsersOnNode(ctx, node.ID); err != nil {
		return errors.Join(append(errs, err)...)
	}
	now := time.Now().UTC()
	for _, u := range users {
		if s.singBoxSettled(u, now) {
			continue
		}
		// One that hangs leaves time for the others.
		each, cancel := context.WithTimeout(ctx, singBoxSwitchBudget)
		err := s.settleSingBox(each, node, u.ID)
		cancel()
		if err != nil {
			errs = append(errs, fmt.Errorf("%s: %w", u.Name, err))
		}
	}
	if sample != nil {
		errs = append(errs, s.repairSingBox(ctx, node, users, sample))
	}
	return errors.Join(errs...)
}

// singBoxDeployed leaves out what the panel only found on the machine, and a
// node whose creation did not finish.
func singBoxDeployed(u *model.SingBoxUser) bool {
	return u.Source == model.SingBoxManaged && u.Status != model.SingBoxStatusError
}

// countSingBox returns nil when there was nothing to read or no way to.
func (s *Service) countSingBox(ctx context.Context, node *model.Node, users []*model.SingBoxUser) (*singBoxSample, error) {
	users = slices.DeleteFunc(slices.Clone(users), func(u *model.SingBoxUser) bool { return !singBoxDeployed(u) })
	if len(users) == 0 {
		return nil, nil
	}
	client, err := s.pool.Get(ctx, node)
	if err != nil {
		return nil, err
	}
	sample, err := s.sampleSingBox(ctx, client.Client, users)
	if err != nil {
		return nil, err
	}

	errs := []error{sample.unreadable}
	now := time.Now()
	for _, u := range users {
		if counted, whole := sample.counted[u.ID]; whole {
			if counted != [2]int64{u.RawIn, u.RawOut} {
				s.singBoxActive.Store(u.ID, now)
			}
			errs = append(errs, s.store.RecordSingBoxTraffic(ctx, u.ID, u.Port, counted))
		}
		if !u.Enabled {
			continue
		}
		inUse := sample.connected[u.Port]
		switch u.Protocol {
		case model.SingBoxHysteria2, model.SingBoxTUIC, model.SingBoxSS2022:
			last, ok := s.singBoxActive.Load(u.ID)
			inUse = inUse || (ok && now.Sub(last.(time.Time)) < singBoxActiveFor)
		}
		if inUse != (u.Status == model.SingBoxStatusRunning) || u.Status == model.SingBoxStatusUnknown {
			errs = append(errs, s.store.SetSingBoxInUse(ctx, u.ID, inUse))
		}
	}
	return &sample, errors.Join(errs...)
}

// repairSingBox puts back the counting rules and speed limits a machine lost.
// They live only in its kernel: a reboot or a firewall reload drops them.
func (s *Service) repairSingBox(ctx context.Context, node *model.Node, users []*model.SingBoxUser, sample *singBoxSample) error {
	var errs []error
	for _, u := range users {
		if !singBoxDeployed(u) {
			continue
		}
		if _, whole := sample.counted[u.ID]; !whole && sample.unreadable == nil {
			if err := s.restoreSingBoxAccounting(ctx, node, u.ID); err != nil {
				errs = append(errs, fmt.Errorf("%s: %w", u.Name, err))
			}
		}
		if u.Enabled && (sample.unlimited[u.ID] || u.RateLimitError != "") && s.singBoxLimitDue(u.ID, time.Now()) {
			errs = append(errs, s.limitSingBox(ctx, node, u.ID))
		}
	}
	return errors.Join(errs...)
}

func (s *Service) restoreSingBoxAccounting(ctx context.Context, node *model.Node, id int64) error {
	release, err := s.lockSingBox(ctx, id)
	if err != nil {
		return err
	}
	defer release()
	// It may have moved to another port, or be gone, since the machine was read.
	u, err := s.store.SingBoxUserByID(ctx, id)
	if err != nil {
		return err
	}
	client, err := s.pool.Get(ctx, node)
	if err != nil {
		return err
	}
	startedOver, err := ensureSingBoxAccounting(ctx, client.Client, id, u.Port, false)
	if err != nil || !startedOver {
		return err
	}
	s.log.Warn("sing-box counting rules were missing and have been restored", "user", u.Name, "node", node.Name)
	return s.store.RestartSingBoxCounters(ctx, id)
}

// singBoxTarget says how a node should be, given its quota and its expiry. The
// panel starts only what the panel stopped: a node closed by hand stays closed.
func singBoxTarget(u *model.SingBoxUser, now time.Time) (enabled bool, status model.SingBoxStatus) {
	held := u.QuotaPausedAt != nil || u.Status == model.SingBoxStatusExhausted || u.Status == model.SingBoxStatusExpired
	switch {
	case !u.Enabled && !held:
		return false, u.Status
	case singBoxExpired(u, now):
		return false, model.SingBoxStatusExpired
	case singBoxOverQuota(u):
		return false, model.SingBoxStatusExhausted
	case held:
		return true, model.SingBoxStatusStopped
	default:
		return u.Enabled, u.Status
	}
}

func singBoxExpired(u *model.SingBoxUser, now time.Time) bool {
	return !u.ExpiresAt.IsZero() && !now.Before(u.ExpiresAt)
}

func singBoxOverQuota(u *model.SingBoxUser) bool {
	return u.QuotaBytes() > 0 && u.RemainingBytes() == 0
}

// singBoxPeriodOver leaves an expired node's period alone: it begins a new one
// when it is extended.
func singBoxPeriodOver(u *model.SingBoxUser, now time.Time) bool {
	return !now.Before(u.PeriodEndsAt) && !singBoxExpired(u, now)
}

func (s *Service) singBoxSettled(u *model.SingBoxUser, now time.Time) bool {
	_, unsure := s.singBoxUnsure.Load(u.ID)
	return u.Status == model.SingBoxStatusError || (singBoxOnTarget(u, now) && !singBoxPeriodOver(u, now) && !unsure)
}

func singBoxOnTarget(u *model.SingBoxUser, now time.Time) bool {
	enabled, status := singBoxTarget(u, now)
	return enabled == u.Enabled && status == u.Status && (!enabled || u.QuotaPausedAt == nil)
}

// settleSingBox makes a node be what singBoxTarget says. What it cannot do now,
// because the machine is away, the next collection does.
func (s *Service) settleSingBox(ctx context.Context, node *model.Node, id int64) error {
	release, err := s.lockSingBox(ctx, id)
	if err != nil {
		return err
	}
	defer release()
	u, err := s.store.SingBoxUserByID(ctx, id)
	if err != nil {
		return err
	}
	now := time.Now().UTC()
	if s.singBoxSettled(u, now) {
		return nil
	}
	if singBoxPeriodOver(u, now) {
		if err := s.store.RollSingBoxPeriod(ctx, id, now); err != nil {
			return err
		}
		if u, err = s.store.SingBoxUserByID(ctx, id); err != nil {
			return err
		}
	}
	_, unsure := s.singBoxUnsure.Load(id)
	if singBoxOnTarget(u, now) && !unsure {
		return nil
	}
	enabled, status := singBoxTarget(u, now)
	if (enabled == u.Enabled && !unsure) || u.Source != model.SingBoxManaged {
		return s.store.SetSingBoxState(ctx, id, enabled, status)
	}
	if node.Status == model.StatusOffline {
		return nil
	}
	return s.switchSingBox(ctx, node, u, enabled, status)
}

// switchSingBox starts or stops a node on its machine and records it. When the
// answer gets lost in between, the machine may have done it and the record not
// say so. Until both agree the node is unsure, and the collector tells the
// machine once more what the record says.
func (s *Service) switchSingBox(ctx context.Context, node *model.Node, u *model.SingBoxUser, enabled bool, status model.SingBoxStatus) error {
	action := "stop"
	if enabled {
		action = "start"
	}
	s.singBoxUnsure.Store(u.ID, true)
	if err := s.remoteUnit(ctx, node, u, action); err != nil {
		return err
	}
	if err := s.store.SetSingBoxState(ctx, u.ID, enabled, status); err != nil {
		return err
	}
	s.singBoxUnsure.Delete(u.ID)
	return nil
}

// settleSingBoxNow applies a change of quota or expiry without waiting for the
// next collection. The change itself is saved by then, so a machine that does
// not answer is no failure of it: repeating a top-up would add it twice.
func (s *Service) settleSingBoxNow(ctx context.Context, u *model.SingBoxUser) {
	node, err := s.store.NodeByID(ctx, u.NodeID)
	if err == nil {
		err = s.settleSingBox(ctx, node, u.ID)
	}
	if err != nil {
		s.log.Warn("sing-box node not switched yet, will be tried again", "user", u.Name, "error", err)
	}
}

// lockSingBox lets one operation at a time switch a node or change its rules.
// Two at once could leave the machine doing one thing and the record saying
// another.
func (s *Service) lockSingBox(ctx context.Context, id int64) (func(), error) {
	held, _ := s.singBoxLocks.LoadOrStore(id, make(chan struct{}, 1))
	gate := held.(chan struct{})
	select {
	case gate <- struct{}{}:
		return func() { <-gate }, nil
	case <-ctx.Done():
		return nil, ctx.Err()
	}
}
