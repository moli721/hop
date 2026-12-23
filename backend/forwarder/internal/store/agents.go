package store

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/model"
)

// PutNodeAgent records an agent installed on a node, replacing any earlier
// one: a reinstall issues a new token and the old one must stop working.
func (s *Store) PutNodeAgent(ctx context.Context, nodeID int64, tokenHash string) error {
	_, err := s.db.ExecContext(ctx, `
		INSERT INTO forwarding_agents (node_id, token_hash, installed_at)
		VALUES (?, ?, ?)
		ON CONFLICT(node_id) DO UPDATE SET
			token_hash = excluded.token_hash,
			installed_at = excluded.installed_at`,
		nodeID, tokenHash, time.Now().UTC())
	if err != nil {
		return fmt.Errorf("record node agent: %w", err)
	}
	return nil
}

// DeleteNodeAgent forgets a node's agent; its token is refused from then on.
func (s *Store) DeleteNodeAgent(ctx context.Context, nodeID int64) error {
	if _, err := s.db.ExecContext(ctx, `DELETE FROM forwarding_agents WHERE node_id = ?`, nodeID); err != nil {
		return fmt.Errorf("delete node agent: %w", err)
	}
	return nil
}

// HasNodeAgent says whether the panel installed an agent on the node.
func (s *Store) HasNodeAgent(ctx context.Context, nodeID int64) (bool, error) {
	var n int
	if err := s.db.QueryRowContext(ctx, `SELECT count(*) FROM forwarding_agents WHERE node_id = ?`, nodeID).Scan(&n); err != nil {
		return false, fmt.Errorf("query node agent: %w", err)
	}
	return n > 0, nil
}

// NodeIDForAgentToken resolves an agent's token to the node it belongs to.
func (s *Store) NodeIDForAgentToken(ctx context.Context, tokenHash string) (int64, error) {
	var id int64
	err := s.db.QueryRowContext(ctx,
		`SELECT node_id FROM forwarding_agents WHERE token_hash = ?`, tokenHash).Scan(&id)
	if errors.Is(err, sql.ErrNoRows) {
		return 0, ErrNotFound
	}
	if err != nil {
		return 0, fmt.Errorf("resolve agent token: %w", err)
	}
	return id, nil
}

// ListNodeAgents returns every installed agent keyed by node id.
func (s *Store) ListNodeAgents(ctx context.Context) (map[int64]*model.NodeAgent, error) {
	rows, err := s.db.QueryContext(ctx, `SELECT node_id, installed_at FROM forwarding_agents`)
	if err != nil {
		return nil, fmt.Errorf("query node agents: %w", err)
	}
	defer rows.Close()

	out := make(map[int64]*model.NodeAgent)
	for rows.Next() {
		var a model.NodeAgent
		if err := rows.Scan(&a.NodeID, &a.InstalledAt); err != nil {
			return nil, fmt.Errorf("scan node agent: %w", err)
		}
		out[a.NodeID] = &a
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate node agents: %w", err)
	}
	return out, nil
}
