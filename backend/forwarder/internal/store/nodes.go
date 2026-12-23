package store

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/model"
)

// A node's name, place in the list and public addresses belong to the panel's
// own record of the machine, which has the same id.
const nodeSelect = `SELECT f.id, n.name, COALESCE(n.public_ipv4, ''), COALESCE(n.public_ipv6, ''),
	f.host, f.ssh_port, f.ssh_user, f.auth_type, f.auth_secret,
	f.via_node_id, f.port_start, f.port_end, f.host_key, f.arch, f.os_id, f.init_system,
	f.udp_capable, f.skip_udp_probe, f.ipv6_capable, f.ipv6_address, f.ipv6_entry, f.realm_version, f.status,
	f.last_seen, f.created_at, f.updated_at
	FROM forwarding_nodes f JOIN nodes n ON n.id = f.id `

// nodeOrder is the panel's manual order: a machine without a place comes last.
const nodeOrder = `ORDER BY COALESCE(n.sort_order, 0) = 0, n.sort_order, f.id`

func scanNode(row interface{ Scan(...any) error }) (*model.Node, error) {
	var n model.Node
	var via sql.NullInt64
	var udp sql.NullBool
	var v6 sql.NullBool
	var lastSeen sql.NullTime

	err := row.Scan(&n.ID, &n.Name, &n.PublicIPv4, &n.PublicIPv6, &n.Host, &n.SSHPort, &n.SSHUser, &n.AuthType,
		&n.AuthSecret, &via, &n.PortStart, &n.PortEnd, &n.HostKey, &n.Arch,
		&n.OSID, &n.InitSystem, &udp, &n.SkipUDPProbe, &v6, &n.IPv6Address, &n.IPv6Entry, &n.RealmVersion, &n.Status,
		&lastSeen, &n.CreatedAt, &n.UpdatedAt)
	if err != nil {
		return nil, err
	}
	if via.Valid {
		n.ViaNodeID = &via.Int64
	}
	if udp.Valid {
		n.UDPCapable = &udp.Bool
	}
	if v6.Valid {
		n.IPv6Capable = &v6.Bool
	}
	if lastSeen.Valid {
		n.LastSeen = &lastSeen.Time
	}
	return &n, nil
}

// CreateNode turns forwarding on for the machine n.ID names.
func (s *Store) CreateNode(ctx context.Context, n *model.Node) error {
	if err := n.Validate(); err != nil {
		return err
	}
	now := time.Now().UTC()
	n.CreatedAt, n.UpdatedAt = now, now
	if n.Status == "" {
		n.Status = model.StatusUnknown
	}

	_, err := s.db.ExecContext(ctx, `
		INSERT INTO forwarding_nodes (id, host, ssh_port, ssh_user, auth_type, auth_secret,
			via_node_id, port_start, port_end, host_key, arch, os_id, init_system,
			udp_capable, skip_udp_probe, ipv6_capable, ipv6_address, ipv6_entry, realm_version,
			status, last_seen, created_at, updated_at)
		VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)`,
		n.ID, n.Host, n.SSHPort, n.SSHUser, n.AuthType, n.AuthSecret,
		nullInt64(n.ViaNodeID), n.PortStart, n.PortEnd, n.HostKey, n.Arch,
		n.OSID, n.InitSystem, nullBool(n.UDPCapable), n.SkipUDPProbe,
		nullBool(n.IPv6Capable), n.IPv6Address, n.IPv6Entry,
		n.RealmVersion, n.Status, nullTime(n.LastSeen), n.CreatedAt, n.UpdatedAt)
	switch {
	case err == nil:
		return nil
	case isUniqueViolation(err):
		return fmt.Errorf("这台机器已经开启转发: %w", ErrConflict)
	case isForeignKeyViolation(err):
		return fmt.Errorf("机器或跳板机不存在: %w", ErrNotFound)
	}
	return fmt.Errorf("insert node: %w", err)
}

// MachineName returns the panel's name for a machine, whether or not it
// forwards.
func (s *Store) MachineName(ctx context.Context, id int64) (string, error) {
	var name string
	err := s.db.QueryRowContext(ctx, `SELECT name FROM nodes WHERE id = ?`, id).Scan(&name)
	if errors.Is(err, sql.ErrNoRows) {
		return "", fmt.Errorf("machine %d: %w", id, ErrNotFound)
	}
	return name, err
}

// queryNodes returns the nodes a WHERE or ORDER BY picks.
func (s *Store) queryNodes(ctx context.Context, tail string, args ...any) ([]*model.Node, error) {
	rows, err := s.db.QueryContext(ctx, nodeSelect+tail, args...)
	if err != nil {
		return nil, fmt.Errorf("query nodes: %w", err)
	}
	defer rows.Close()

	var out []*model.Node
	for rows.Next() {
		n, err := scanNode(rows)
		if err != nil {
			return nil, fmt.Errorf("scan node: %w", err)
		}
		out = append(out, n)
	}
	return out, rows.Err()
}

// oneOf takes a lookup by a unique key and turns no match into ErrNotFound.
func oneOf[T any](found []*T, err error, what string, key any) (*T, error) {
	if err != nil {
		return nil, err
	}
	if len(found) == 0 {
		return nil, fmt.Errorf(what+": %w", key, ErrNotFound)
	}
	return found[0], nil
}

// NodeByID returns one node.
func (s *Store) NodeByID(ctx context.Context, id int64) (*model.Node, error) {
	found, err := s.queryNodes(ctx, `WHERE f.id = ?`, id)
	return oneOf(found, err, "node %d", id)
}

// ListNodes returns every node in the order the panel lists machines.
func (s *Store) ListNodes(ctx context.Context) ([]*model.Node, error) {
	return s.queryNodes(ctx, nodeOrder)
}

// UpdateNode persists mutable fields of an existing node.
func (s *Store) UpdateNode(ctx context.Context, n *model.Node) error {
	if err := n.Validate(); err != nil {
		return err
	}
	n.UpdatedAt = time.Now().UTC()

	res, err := s.db.ExecContext(ctx, `
		UPDATE forwarding_nodes SET host=?, ssh_port=?, ssh_user=?, auth_type=?,
			auth_secret=?, via_node_id=?, port_start=?, port_end=?, host_key=?,
			arch=?, os_id=?, init_system=?, udp_capable=?, skip_udp_probe=?,
			ipv6_capable=?, ipv6_address=?, ipv6_entry=?,
			realm_version=?, status=?, last_seen=?, updated_at=?
		WHERE id=?`,
		n.Host, n.SSHPort, n.SSHUser, n.AuthType, n.AuthSecret,
		nullInt64(n.ViaNodeID), n.PortStart, n.PortEnd, n.HostKey, n.Arch,
		n.OSID, n.InitSystem, nullBool(n.UDPCapable), n.SkipUDPProbe,
		nullBool(n.IPv6Capable), n.IPv6Address, n.IPv6Entry,
		n.RealmVersion, n.Status, nullTime(n.LastSeen), n.UpdatedAt, n.ID)
	if err != nil {
		return fmt.Errorf("update node: %w", err)
	}
	return checkAffected(res, "node", n.ID)
}

// DeleteNode removes a node. The schema refuses deletion while routes still
// reference it, surfacing a clear conflict instead of orphaning hops.
func (s *Store) DeleteNode(ctx context.Context, id int64) error {
	return s.inTx(ctx, func(tx *sql.Tx) error {
		if _, err := tx.ExecContext(ctx, `DELETE FROM subscription_members WHERE node_id=?`, id); err != nil {
			return err
		}
		res, err := tx.ExecContext(ctx, `DELETE FROM forwarding_nodes WHERE id = ?`, id)
		if err != nil {
			if isForeignKeyViolation(err) {
				return fmt.Errorf("还有链路或别的机器在用它：%w", ErrConflict)
			}
			return fmt.Errorf("delete node: %w", err)
		}
		return checkAffected(res, "node", id)
	})
}

// SetNodeHostKey records a host key learned on first connect.
func (s *Store) SetNodeHostKey(ctx context.Context, nodeID int64, hostKey string) error {
	_, err := s.db.ExecContext(ctx,
		`UPDATE forwarding_nodes SET host_key = ?, updated_at = ? WHERE id = ?`,
		hostKey, time.Now().UTC(), nodeID)
	if err != nil {
		return fmt.Errorf("set host key: %w", err)
	}
	return nil
}

// SetNodeStatus updates reachability without touching other fields.
func (s *Store) SetNodeStatus(ctx context.Context, nodeID int64, status model.NodeStatus, seen *time.Time) error {
	_, err := s.db.ExecContext(ctx,
		`UPDATE forwarding_nodes SET status = ?, last_seen = ?, updated_at = ? WHERE id = ?`,
		status, nullTime(seen), time.Now().UTC(), nodeID)
	if err != nil {
		return fmt.Errorf("set node status: %w", err)
	}
	return nil
}

// UsedPortsOnNode returns the ports already claimed on a node, optionally
// ignoring one route so an update can reuse its own allocations.
func (s *Store) UsedPortsOnNode(ctx context.Context, nodeID int64, excludeRouteID *int64) (map[int]bool, error) {
	query := `SELECT relay_port FROM route_hops WHERE node_id = ?`
	args := []any{nodeID}
	if excludeRouteID != nil {
		query += ` AND route_id != ?`
		args = append(args, *excludeRouteID)
	}

	rows, err := s.db.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, fmt.Errorf("query used ports: %w", err)
	}
	defer rows.Close()

	used := make(map[int]bool)
	for rows.Next() {
		var p int
		if err := rows.Scan(&p); err != nil {
			return nil, fmt.Errorf("scan port: %w", err)
		}
		used[p] = true
	}
	return used, rows.Err()
}

// NodesReferencing returns nodes that use the given node as their jump host.
func (s *Store) NodesReferencing(ctx context.Context, viaID int64) ([]*model.Node, error) {
	return s.queryNodes(ctx, `WHERE f.via_node_id = ? `+nodeOrder, viaID)
}

// metricsAge is how old a machine's figures may be and still say how it is doing.
const metricsAge = 5 * time.Minute

// NodeMetrics returns what the monitoring last heard from each machine that
// forwards, keyed by node id. A machine that went quiet is missing.
func (s *Store) NodeMetrics(ctx context.Context) (map[int64]*model.NodeMetrics, error) {
	rows, err := s.db.QueryContext(ctx, `
		SELECT id, metrics_json ->> 'cpu_percent',
			hardware_json ->> 'vcpu', COALESCE(hardware_json ->> 'cpu_model', ''),
			metrics_json ->> 'memory_total_bytes', metrics_json ->> 'memory_used_bytes',
			metrics_json ->> 'root_disk_total_bytes', metrics_json ->> 'root_disk_used_bytes',
			metrics_json ->> 'load_1', uptime_seconds,
			metrics_json ->> 'rx_bytes_per_second', metrics_json ->> 'tx_bytes_per_second'
		FROM nodes WHERE metrics_at > ? AND id IN (SELECT id FROM forwarding_nodes)`,
		time.Now().Add(-metricsAge).Unix())
	if err != nil {
		return nil, fmt.Errorf("query node metrics: %w", err)
	}
	defer rows.Close()

	out := map[int64]*model.NodeMetrics{}
	for rows.Next() {
		var id int64
		var m model.NodeMetrics
		if err := rows.Scan(&id, &m.CPUPercent, &m.Cores, &m.CPUModel, &m.MemTotal, &m.MemUsed,
			&m.DiskTotal, &m.DiskUsed, &m.Load1, &m.UptimeSec, &m.NetRxRate, &m.NetTxRate); err != nil {
			return nil, fmt.Errorf("scan node metrics: %w", err)
		}
		out[id] = &m
	}
	return out, rows.Err()
}

func nullInt64(v *int64) any {
	if v == nil {
		return nil
	}
	return *v
}

func nullBool(v *bool) any {
	if v == nil {
		return nil
	}
	return *v
}

func nullTime(v *time.Time) any {
	if v == nil {
		return nil
	}
	return *v
}

func checkAffected(res interface{ RowsAffected() (int64, error) }, kind string, id int64) error {
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("rows affected: %w", err)
	}
	if n == 0 {
		return fmt.Errorf("%s %d: %w", kind, id, ErrNotFound)
	}
	return nil
}

// The SQLite driver reports constraint failures only through the message, so
// these classifiers match on its stable wording.
func isUniqueViolation(err error) bool {
	return strings.Contains(err.Error(), "UNIQUE constraint failed")
}

func isForeignKeyViolation(err error) bool {
	return strings.Contains(err.Error(), "FOREIGN KEY constraint failed")
}
