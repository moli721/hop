package store

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/model"
)

// CreateRoute persists a route and its hops atomically. Hops must already
// carry their allocated relay ports.
func (s *Store) CreateRoute(ctx context.Context, r *model.Route) error {
	r.NormaliseQuota()
	if err := r.Validate(); err != nil {
		return err
	}
	now := time.Now().UTC()
	r.CreatedAt, r.UpdatedAt = now, now

	return s.inTx(ctx, func(tx *sql.Tx) error {
		res, err := tx.ExecContext(ctx, `
			INSERT INTO routes (name, slug, target, protocol, enabled, listen_ipv6,
				quota_bytes, quota_reset_day, created_at, updated_at)
			VALUES (?,?,?,?,?,?,?,?,?,?)`,
			r.Name, r.Slug, r.Target, r.Protocol, r.Enabled, r.ListenIPv6,
			r.QuotaBytes, r.QuotaResetDay, r.CreatedAt, r.UpdatedAt)
		if err != nil {
			if isUniqueViolation(err) {
				return routeNameConflict(r)
			}
			return fmt.Errorf("insert route: %w", err)
		}
		id, err := res.LastInsertId()
		if err != nil {
			return fmt.Errorf("route id: %w", err)
		}
		r.ID = id
		for i := range r.Hops {
			r.Hops[i].RouteID = id
		}
		return insertHops(ctx, tx, r.Hops)
	})
}

func insertHops(ctx context.Context, tx *sql.Tx, hops []model.RouteHop) error {
	for _, h := range hops {
		_, err := tx.ExecContext(ctx, `
			INSERT INTO route_hops (route_id, hop_order, node_id, relay_port)
			VALUES (?,?,?,?)`, h.RouteID, h.HopOrder, h.NodeID, h.RelayPort)
		if err != nil {
			if isUniqueViolation(err) {
				return fmt.Errorf("port %d on node %d is already claimed: %w",
					h.RelayPort, h.NodeID, ErrConflict)
			}
			return fmt.Errorf("insert hop %d: %w", h.HopOrder, err)
		}
	}
	return nil
}

const routeColumns = `id, name, slug, target, protocol, enabled, listen_ipv6,
	quota_bytes, quota_reset_day, quota_paused_at, created_at, updated_at`

// queryRoutes returns the routes a WHERE or ORDER BY picks, with hops loaded.
func (s *Store) queryRoutes(ctx context.Context, tail string, args ...any) ([]*model.Route, error) {
	rows, err := s.db.QueryContext(ctx, `SELECT `+routeColumns+` FROM routes `+tail, args...)
	if err != nil {
		return nil, fmt.Errorf("query routes: %w", err)
	}
	defer rows.Close()

	var out []*model.Route
	for rows.Next() {
		r, err := scanRoute(rows)
		if err != nil {
			return nil, fmt.Errorf("scan route: %w", err)
		}
		out = append(out, r)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	for _, r := range out {
		if err := s.loadHops(ctx, r); err != nil {
			return nil, err
		}
	}
	return out, nil
}

// RouteByID returns a route with its hops loaded in order.
func (s *Store) RouteByID(ctx context.Context, id int64) (*model.Route, error) {
	found, err := s.queryRoutes(ctx, `WHERE id = ?`, id)
	return oneOf(found, err, "route %d", id)
}

// RouteBySlug returns a route by its internal identifier.
func (s *Store) RouteBySlug(ctx context.Context, slug string) (*model.Route, error) {
	found, err := s.queryRoutes(ctx, `WHERE slug = ?`, slug)
	return oneOf(found, err, "route %q", slug)
}

// ListRoutes returns every route with hops loaded.
func (s *Store) ListRoutes(ctx context.Context) ([]*model.Route, error) {
	return s.queryRoutes(ctx, `ORDER BY sort_order IS NULL, sort_order, name, id`)
}

// RoutesOnNode returns routes that traverse the given node.
func (s *Store) RoutesOnNode(ctx context.Context, nodeID int64) ([]*model.Route, error) {
	return s.queryRoutes(ctx, `WHERE id IN (SELECT route_id FROM route_hops WHERE node_id = ?) ORDER BY name`, nodeID)
}

// UpdateRoute replaces a route's fields and hops atomically.
func (s *Store) UpdateRoute(ctx context.Context, r *model.Route) error {
	r.NormaliseQuota()
	if err := r.Validate(); err != nil {
		return err
	}
	r.UpdatedAt = time.Now().UTC()

	return s.inTx(ctx, func(tx *sql.Tx) error {
		// Latency describes a physical leg: this node dialling that address.
		// It survives an edit that leaves every leg intact — renaming a route
		// does not make its measurements wrong — and is dropped the moment the
		// path or the landing address changes, because it then describes a
		// route that no longer exists.
		keepLatency, err := pathUnchanged(ctx, tx, r)
		if err != nil {
			return err
		}

		res, err := tx.ExecContext(ctx, `
			UPDATE routes SET name=?, target=?, protocol=?, enabled=?, listen_ipv6=?,
				quota_bytes=?, quota_reset_day=?, updated_at=?
			WHERE id=?`,
			r.Name, r.Target, r.Protocol, r.Enabled, r.ListenIPv6,
			r.QuotaBytes, r.QuotaResetDay, r.UpdatedAt, r.ID)
		if err != nil {
			if isUniqueViolation(err) {
				return routeNameConflict(r)
			}
			return fmt.Errorf("update route: %w", err)
		}
		if err := checkAffected(res, "route", r.ID); err != nil {
			return err
		}
		if keepLatency {
			// Nothing about the hops changed, so rewriting them would only
			// discard their timings.
			for i := range r.Hops {
				r.Hops[i].RouteID = r.ID
			}
			return nil
		}

		// Hops are replaced wholesale: computing a minimal diff would buy
		// nothing since the applier reconciles the node state anyway.
		if _, err := tx.ExecContext(ctx, `DELETE FROM route_hops WHERE route_id = ?`, r.ID); err != nil {
			return fmt.Errorf("clear hops: %w", err)
		}
		for i := range r.Hops {
			r.Hops[i].RouteID = r.ID
			r.Hops[i].LatencyMS = nil
			r.Hops[i].LatencyAt = nil
		}
		return insertHops(ctx, tx, r.Hops)
	})
}

// pathUnchanged reports whether an update leaves every leg of the route
// exactly as it was: same nodes, same ports, same order, same landing address.
func pathUnchanged(ctx context.Context, tx *sql.Tx, r *model.Route) (bool, error) {
	var target string
	err := tx.QueryRowContext(ctx, `SELECT target FROM routes WHERE id = ?`, r.ID).Scan(&target)
	if errors.Is(err, sql.ErrNoRows) {
		return false, nil
	}
	if err != nil {
		return false, fmt.Errorf("read current target: %w", err)
	}
	if target != r.Target {
		return false, nil
	}

	rows, err := tx.QueryContext(ctx, `
		SELECT hop_order, node_id, relay_port
		FROM route_hops WHERE route_id = ? ORDER BY hop_order`, r.ID)
	if err != nil {
		return false, fmt.Errorf("read current hops: %w", err)
	}
	defer rows.Close()

	var current []model.RouteHop
	for rows.Next() {
		var h model.RouteHop
		if err := rows.Scan(&h.HopOrder, &h.NodeID, &h.RelayPort); err != nil {
			return false, fmt.Errorf("scan current hop: %w", err)
		}
		current = append(current, h)
	}
	if err := rows.Err(); err != nil {
		return false, err
	}
	if len(current) != len(r.Hops) {
		return false, nil
	}
	for i, h := range current {
		if h.HopOrder != r.Hops[i].HopOrder ||
			h.NodeID != r.Hops[i].NodeID ||
			h.RelayPort != r.Hops[i].RelayPort {
			return false, nil
		}
	}
	return true, nil
}

// SetRouteEnabled flips a route's enabled flag.
func (s *Store) SetRouteEnabled(ctx context.Context, id int64, enabled bool) error {
	res, err := s.db.ExecContext(ctx,
		`UPDATE routes SET enabled = ?, updated_at = ? WHERE id = ?`,
		enabled, time.Now().UTC(), id)
	if err != nil {
		return fmt.Errorf("set route enabled: %w", err)
	}
	return checkAffected(res, "route", id)
}

// DeleteRoute removes a route; hops cascade.
func (s *Store) DeleteRoute(ctx context.Context, id int64) error {
	res, err := s.db.ExecContext(ctx, `DELETE FROM routes WHERE id = ?`, id)
	if err != nil {
		return fmt.Errorf("delete route: %w", err)
	}
	return checkAffected(res, "route", id)
}

func scanRoute(row interface{ Scan(...any) error }) (*model.Route, error) {
	var r model.Route
	if err := row.Scan(&r.ID, &r.Name, &r.Slug, &r.Target, &r.Protocol, &r.Enabled,
		&r.ListenIPv6, &r.QuotaBytes, &r.QuotaResetDay, &r.QuotaPausedAt,
		&r.CreatedAt, &r.UpdatedAt); err != nil {
		return nil, err
	}
	return &r, nil
}

func (s *Store) loadHops(ctx context.Context, r *model.Route) error {
	rows, err := s.db.QueryContext(ctx, `
		SELECT route_id, hop_order, node_id, relay_port,
			latency_ms, latency_at, running, checked_at, reachable, reach_at
		FROM route_hops WHERE route_id = ? ORDER BY hop_order`, r.ID)
	if err != nil {
		return fmt.Errorf("query hops: %w", err)
	}
	defer rows.Close()

	r.Hops = nil
	for rows.Next() {
		var h model.RouteHop
		var latency sql.NullInt64
		var measured sql.NullTime
		var running sql.NullBool
		var checked sql.NullTime
		var reachable sql.NullBool
		var reached sql.NullTime
		if err := rows.Scan(&h.RouteID, &h.HopOrder, &h.NodeID, &h.RelayPort,
			&latency, &measured, &running, &checked, &reachable, &reached); err != nil {
			return fmt.Errorf("scan hop: %w", err)
		}
		if latency.Valid {
			ms := int(latency.Int64)
			h.LatencyMS = &ms
		}
		if measured.Valid {
			at := measured.Time
			h.LatencyAt = &at
		}
		if running.Valid {
			up := running.Bool
			h.Running = &up
		}
		if checked.Valid {
			at := checked.Time
			h.CheckedAt = &at
		}
		if reachable.Valid {
			ok := reachable.Bool
			h.Reachable = &ok
		}
		if reached.Valid {
			at := reached.Time
			h.ReachAt = &at
		}
		r.Hops = append(r.Hops, h)
	}
	if err := rows.Err(); err != nil {
		return err
	}
	if len(r.Hops) > 0 {
		r.EntryPort = r.Hops[0].RelayPort
	}
	return nil
}

// SetHopLatencies records the measurement a verification produced for each
// hop. A hop whose latency could not be measured is left untouched rather than
// cleared, so one probe that hit a node without a usable timer does not erase
// an earlier good reading.
func (s *Store) SetHopLatencies(ctx context.Context, routeID int64, latencies map[int]int) error {
	if len(latencies) == 0 {
		return nil
	}
	now := time.Now().UTC()
	return s.inTx(ctx, func(tx *sql.Tx) error {
		for hopOrder, ms := range latencies {
			if _, err := tx.ExecContext(ctx, `
				UPDATE route_hops SET latency_ms = ?, latency_at = ?
				WHERE route_id = ? AND hop_order = ?`, ms, now, routeID, hopOrder); err != nil {
				return fmt.Errorf("record hop %d latency: %w", hopOrder, err)
			}
		}
		return nil
	})
}

// SetHopRunning records a liveness sample for one hop.
func (s *Store) SetHopRunning(ctx context.Context, routeID int64, hopOrder int, running bool) error {
	_, err := s.db.ExecContext(ctx, `
		UPDATE route_hops SET running = ?, checked_at = ?
		WHERE route_id = ? AND hop_order = ?`,
		running, time.Now().UTC(), routeID, hopOrder)
	if err != nil {
		return fmt.Errorf("record hop %d liveness: %w", hopOrder, err)
	}
	return nil
}

// SetHopReachable records whether a hop could open a connection to what it
// forwards to.
func (s *Store) SetHopReachable(ctx context.Context, routeID int64, hopOrder int, reachable bool) error {
	_, err := s.db.ExecContext(ctx, `
		UPDATE route_hops SET reachable = ?, reach_at = ?
		WHERE route_id = ? AND hop_order = ?`,
		reachable, time.Now().UTC(), routeID, hopOrder)
	if err != nil {
		return fmt.Errorf("record hop %d reachability: %w", hopOrder, err)
	}
	return nil
}

// ClearHopRunning forgets a route's liveness samples. A stopped route has
// nothing running to report, and leaving the last "up" reading in place would
// keep the route looking healthy after it was torn down.
func (s *Store) ClearHopRunning(ctx context.Context, routeID int64) error {
	_, err := s.db.ExecContext(ctx,
		`UPDATE route_hops SET running = NULL, checked_at = NULL, reachable = NULL, reach_at = NULL WHERE route_id = ?`, routeID)
	if err != nil {
		return fmt.Errorf("clear hop liveness: %w", err)
	}
	return nil
}

// routeNameConflict names the family, because a name only has to be unique
// among routes of the same one. The message is shown to the operator as is,
// so ErrConflict is carried for errors.Is without being spelled out in it.
func routeNameConflict(r *model.Route) error {
	family := "IPv4"
	if r.ListenIPv6 {
		family = "IPv6"
	}
	return conflictError(fmt.Sprintf("%s 转发里已经有名为「%s」的链路，换个名称", family, r.Name))
}

type conflictError string

func (e conflictError) Error() string { return string(e) }
func (e conflictError) Unwrap() error { return ErrConflict }
