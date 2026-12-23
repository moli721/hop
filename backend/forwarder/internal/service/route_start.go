package service

import (
	"context"
	"errors"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/applier"
	"github.com/moli721/hop/backend/forwarder/internal/model"
)

var (
	ErrRouteQuota = errors.New("本周期额度已用完，调高额度后再启动")
	// ErrRouteDeploy means a route was not started because not every hop came
	// up; some of its relays may be left on their machines.
	ErrRouteDeploy = errors.New("链路没有在所有机器上启动成功")
)

type routeApplier func(context.Context, int64) (*applier.Result, error)

// startRoute deploys a stopped or draft route and enables it only once every
// hop is confirmed up. Plain ApplyRoute leaves the enabled flag alone, so a
// stopped route redeployed that way runs on its machines while the panel
// neither counts nor caps it. The route stays disabled while remote work is in
// flight, so reconciliation cannot race that work, and a route whose quota is
// spent is refused before anything is touched.
//
// The deploy result is returned whenever there is one, so a caller can say
// which hop failed.
func (s *Service) startRoute(ctx context.Context, id int64, apply routeApplier) (*applier.Result, error) {
	route, err := s.store.RouteByID(ctx, id)
	if err != nil {
		return nil, err
	}
	if err = s.checkRouteQuota(ctx, route); err != nil {
		return nil, err
	}
	result, err := apply(ctx, id)
	if err != nil {
		return result, errors.Join(ErrRouteDeploy, err)
	}
	if result == nil || result.Failed() || len(result.Hops) != len(route.Hops) {
		return result, ErrRouteDeploy
	}
	for _, hop := range result.Hops {
		if hop.Action == "skipped" || hop.Action == "unreachable" {
			return result, ErrRouteDeploy
		}
	}
	if err = ctx.Err(); err != nil {
		return result, errors.Join(ErrRouteDeploy, err)
	}
	current, err := s.store.RouteByID(ctx, id)
	if err != nil {
		return result, errors.Join(ErrRouteDeploy, err)
	}
	if err = s.checkRouteQuota(ctx, current); err != nil {
		return result, errors.Join(ErrRouteDeploy, err)
	}
	return result, s.enableStartedRoute(ctx, route)
}

func (s *Service) enableStartedRoute(ctx context.Context, route *model.Route) (err error) {
	id := route.ID
	// A canceled write may have reached SQLite. Roll back with an independent,
	// bounded context rather than reusing the canceled request. Never undo a
	// quota pause that happened during deployment.
	defer func() {
		if err == nil {
			return
		}
		rollbackCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 5*time.Second)
		defer cancel()
		fresh, readErr := s.store.RouteByID(rollbackCtx, id)
		if readErr != nil {
			err = errors.Join(err, readErr)
			return
		}
		enabled := route.Enabled
		if fresh.QuotaPausedAt != nil {
			enabled = false
		}
		if rollbackErr := s.store.SetRouteEnabled(rollbackCtx, id, enabled); rollbackErr != nil {
			err = errors.Join(err, rollbackErr)
		}
	}()
	if err = s.store.SetRouteEnabled(ctx, id, true); err != nil {
		return errors.Join(ErrRouteDeploy, err)
	}
	if err = ctx.Err(); err != nil {
		return errors.Join(ErrRouteDeploy, err)
	}
	return nil
}

func (s *Service) checkRouteQuota(ctx context.Context, route *model.Route) error {
	if route.QuotaPausedAt != nil {
		return ErrRouteQuota
	}
	if route.QuotaBytes == nil {
		return nil
	}
	if *route.QuotaBytes <= 0 {
		return ErrRouteQuota
	}
	used, measured, err := s.store.PeriodUsage(ctx, route.ID, QuotaPeriodStart(time.Now(), route.QuotaResetDay))
	if err != nil {
		return err
	}
	if measured && used >= *route.QuotaBytes {
		return ErrRouteQuota
	}
	return nil
}
