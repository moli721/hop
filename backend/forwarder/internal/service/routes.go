package service

import (
	"context"
	"errors"
	"slices"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/applier"
	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/store"
	"github.com/moli721/hop/backend/forwarder/internal/verifier"
)

// Routes lists every route but those being deleted.
func (s *Service) Routes(ctx context.Context) ([]*model.Route, error) {
	routes, err := s.store.ListRoutes(ctx)
	return slices.DeleteFunc(routes, func(r *model.Route) bool { return s.jobs.isDeleting(r.ID) }), err
}

// Route returns one route, unless it is being deleted.
func (s *Service) Route(ctx context.Context, id int64) (*model.Route, error) {
	if s.jobs.isDeleting(id) {
		return nil, ErrRouteDeleted
	}
	return s.store.RouteByID(ctx, id)
}

// RouteWork reports the background work on routes and what it finished after
// event number since.
func (s *Service) RouteWork(since int64) RouteWork { return s.jobs.state(since) }

// CreateRoute stores a route and has it deployed in the background, which the
// second result reports.
func (s *Service) CreateRoute(ctx context.Context, in RouteInput) (*model.Route, bool, error) {
	release, err := s.jobs.reserve(ctx, nameOf(in.ListenIPv6, in.Name), in.NodeIDs...)
	if err != nil {
		return nil, false, err
	}
	defer release()
	route, err := s.createRoute(ctx, in)
	if err != nil {
		return nil, false, err
	}
	return route, s.jobs.saved(nil, route), nil
}

// UpdateRoute stores a changed route and has it deployed in the background,
// which the second result reports, unless its machines already run it so.
func (s *Service) UpdateRoute(ctx context.Context, id int64, in RouteInput) (*model.Route, bool, error) {
	old, err := s.Route(ctx, id)
	if err != nil {
		return nil, false, err
	}
	release, err := s.jobs.reserve(ctx, nameOf(in.ListenIPv6, in.Name), append(hopNodes(old), in.NodeIDs...)...)
	if err != nil {
		return nil, false, err
	}
	defer release()
	if old, err = s.Route(ctx, id); err != nil {
		return nil, false, err
	}
	route, err := s.updateRoute(ctx, id, in)
	if err != nil {
		return nil, false, err
	}
	return route, s.jobs.saved(old, route), nil
}

// DeleteRoute makes a route disappear at once and cleans its machines up in
// the background. notice is told, later, what could not be cleaned up.
func (s *Service) DeleteRoute(ctx context.Context, id int64, notice func(string)) error {
	route, err := s.Route(ctx, id)
	if errors.Is(err, ErrRouteDeleted) {
		return nil
	}
	if err != nil {
		return err
	}
	return s.jobs.discard(route, notice)
}

// onRoute runs fn on a route once its machines are free.
func (s *Service) onRoute(ctx context.Context, id int64, fn func() error) error {
	route, err := s.Route(ctx, id)
	if err != nil {
		return err
	}
	release, err := s.jobs.reserve(ctx, routeName{}, hopNodes(route)...)
	if err != nil {
		return err
	}
	defer release()
	if s.jobs.isDeleting(id) {
		return ErrRouteDeleted
	}
	return fn()
}

// ApplyRoute deploys a route by hand. When the background is already doing
// so, it waits for that result instead of doing it twice.
func (s *Service) ApplyRoute(ctx context.Context, id int64) (result *applier.Result, err error) {
	if _, err := s.Route(ctx, id); err != nil {
		return nil, err
	}
	if d := s.jobs.follow(id); d != nil {
		select {
		case <-d.done:
			return d.result, d.err
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-time.After(machineWait):
			return nil, ErrMachineBusy
		}
	}
	err = s.onRoute(ctx, id, func() error {
		result, err = s.applyEnabled(ctx, id)
		s.jobs.note(id, result, err == nil && !result.Failed())
		return err
	})
	return result, err
}

// applyEnabled refuses a stopped route: deployed without being enabled, it
// would leave relays running that the panel neither counts nor caps.
func (s *Service) applyEnabled(ctx context.Context, id int64) (*applier.Result, error) {
	route, err := s.store.RouteByID(ctx, id)
	if err != nil {
		return nil, err
	}
	if !route.Enabled {
		return nil, ErrRouteStopped
	}
	return s.jobs.apply(ctx, id)
}

// ReconcileRoute deploys an enabled route again where its machines have
// drifted. It stays out of the way of a deployment already on its way, and
// then has no result.
func (s *Service) ReconcileRoute(ctx context.Context, id int64) (result *applier.Result, err error) {
	if s.jobs.isSyncing(id) {
		return nil, nil
	}
	err = s.onRoute(ctx, id, func() error {
		result, err = s.applyEnabled(ctx, id)
		if err == nil && !result.Failed() {
			s.jobs.note(id, result, true)
		}
		return err
	})
	if errors.Is(err, ErrRouteDeleted) || errors.Is(err, ErrRouteStopped) || errors.Is(err, store.ErrNotFound) {
		return nil, nil
	}
	return result, err
}

// VerifyRoute proves whether a deployed route actually carries traffic.
func (s *Service) VerifyRoute(ctx context.Context, id int64) (report *verifier.Report, err error) {
	err = s.onRoute(ctx, id, func() error {
		report, err = s.verifyRoute(ctx, id)
		return err
	})
	return report, err
}

// StopRoute disables and stops a route without deleting it.
func (s *Service) StopRoute(ctx context.Context, id int64) error {
	if _, err := s.Route(ctx, id); err != nil {
		return err
	}
	s.jobs.cancelPending(id, true)
	return s.onRoute(ctx, id, func() error {
		if err := s.stopRoute(ctx, id); err != nil {
			return err
		}
		s.jobs.cancelPending(id, true)
		return nil
	})
}

// StartRoute brings a stopped route back. A route that could not be brought up
// on every hop stays stopped; the result then says which machine refused.
func (s *Service) StartRoute(ctx context.Context, id int64) (result *applier.Result, err error) {
	if _, err := s.Route(ctx, id); err != nil {
		return nil, err
	}
	s.jobs.cancelPending(id, false)
	err = s.onRoute(ctx, id, func() error {
		result, err = s.startRoute(ctx, id, s.jobs.apply)
		s.jobs.note(id, result, err == nil)
		return err
	})
	return result, err
}

// ReorderRoutes saves the display order of the routes shown. Those still being
// deleted are not shown but still stored, so they go last.
func (s *Service) ReorderRoutes(ctx context.Context, ids []int64) (err error) {
	ids = slices.DeleteFunc(slices.Clone(ids), s.jobs.isDeleting)
	for range 2 {
		if err = s.store.ReorderRoutes(ctx, append(ids, s.jobs.state(0).DeletingIDs...)); !errors.Is(err, store.ErrConflict) {
			return err
		}
		// One of them may have gone in between.
	}
	return err
}

// CloseRouteJobs ends the background work: what waits is dropped, what runs
// gets the grace period to finish.
func (s *Service) CloseRouteJobs(grace time.Duration) { s.jobs.stop(grace) }
