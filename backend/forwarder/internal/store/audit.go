package store

import (
	"context"
	"fmt"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/model"
)

// AppendAudit records an operator action.
func (s *Store) AppendAudit(ctx context.Context, entry *model.AuditLog) error {
	if entry.TS.IsZero() {
		entry.TS = time.Now().UTC()
	}
	_, err := s.db.ExecContext(ctx,
		`INSERT INTO forwarding_audit (ts, actor, action, target, detail, ip) VALUES (?,?,?,?,?,?)`,
		entry.TS, entry.Actor, entry.Action, entry.Target, entry.Detail, entry.IP)
	if err != nil {
		return fmt.Errorf("append audit: %w", err)
	}
	return nil
}

// ListAudit returns the most recent audit entries.
func (s *Store) ListAudit(ctx context.Context, limit int) ([]*model.AuditLog, error) {
	if limit <= 0 || limit > 500 {
		limit = 100
	}
	rows, err := s.db.QueryContext(ctx,
		`SELECT id, ts, actor, action, target, detail, ip FROM forwarding_audit ORDER BY ts DESC LIMIT ?`, limit)
	if err != nil {
		return nil, fmt.Errorf("query audit: %w", err)
	}
	defer rows.Close()

	var out []*model.AuditLog
	for rows.Next() {
		var a model.AuditLog
		if err := rows.Scan(&a.ID, &a.TS, &a.Actor, &a.Action, &a.Target, &a.Detail, &a.IP); err != nil {
			return nil, fmt.Errorf("scan audit: %w", err)
		}
		out = append(out, &a)
	}
	return out, rows.Err()
}
