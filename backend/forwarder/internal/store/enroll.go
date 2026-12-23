package store

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"time"
)

// EnrollToken is a one-shot credential that lets a machine turn forwarding on,
// or replace the login the panel has for it.
type EnrollToken struct {
	Token string
	// NodeID is the machine the ticket was issued for, NodeName its name.
	NodeID        int64
	NodeName      string
	Host          string
	SSHPort       int
	SSHUser       string
	PortStart     int
	PortEnd       int
	ViaNodeID     *int64
	SkipUDPProbe  bool
	PrivateKey    []byte
	AuthorizedKey string
	ExpiresAt     time.Time
	UsedAt        *time.Time
	CreatedAt     time.Time
}

// Usable reports whether the token can still enroll a node.
func (t *EnrollToken) Usable(now time.Time) bool {
	return t.UsedAt == nil && now.Before(t.ExpiresAt)
}

// CreateEnrollToken stores a pending enrollment in place of the machine's
// earlier ones.
func (s *Store) CreateEnrollToken(ctx context.Context, t *EnrollToken) error {
	t.CreatedAt = time.Now().UTC()
	return s.inTx(ctx, func(tx *sql.Tx) error {
		if _, err := tx.ExecContext(ctx, `DELETE FROM enroll_tokens WHERE node_id = ?`, t.NodeID); err != nil {
			return fmt.Errorf("replace enroll token: %w", err)
		}
		_, err := tx.ExecContext(ctx, `
			INSERT INTO enroll_tokens (token, node_id, host, ssh_port, ssh_user,
				port_start, port_end, via_node_id, skip_udp_probe, private_key,
				authorized_key, expires_at, created_at)
			VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)`,
			t.Token, t.NodeID, t.Host, t.SSHPort, t.SSHUser, t.PortStart, t.PortEnd,
			nullInt64(t.ViaNodeID), t.SkipUDPProbe, t.PrivateKey, t.AuthorizedKey,
			t.ExpiresAt.UTC(), t.CreatedAt)
		if err != nil {
			return fmt.Errorf("create enroll token: %w", err)
		}
		return nil
	})
}

// EnrollTokenByValue looks up an enrollment, including its completion status.
func (s *Store) EnrollTokenByValue(ctx context.Context, token string) (*EnrollToken, error) {
	row := s.db.QueryRowContext(ctx, `
		SELECT t.token, t.node_id, n.name, t.host, t.ssh_port, t.ssh_user, t.port_start, t.port_end,
			t.via_node_id, t.skip_udp_probe, t.private_key, t.authorized_key, t.expires_at,
			t.used_at, t.created_at
		FROM enroll_tokens t JOIN nodes n ON n.id = t.node_id WHERE t.token = ?`, token)

	var t EnrollToken
	var via sql.NullInt64
	var used sql.NullTime
	err := row.Scan(&t.Token, &t.NodeID, &t.NodeName, &t.Host, &t.SSHPort, &t.SSHUser,
		&t.PortStart, &t.PortEnd, &via, &t.SkipUDPProbe, &t.PrivateKey,
		&t.AuthorizedKey, &t.ExpiresAt, &used, &t.CreatedAt)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, ErrNotFound
	}
	if err != nil {
		return nil, fmt.Errorf("scan enroll token: %w", err)
	}
	if via.Valid {
		t.ViaNodeID = &via.Int64
	}
	if used.Valid {
		t.UsedAt = &used.Time
	}
	return &t, nil
}

// MarkEnrollTokenUsed retires a token once it has produced a node.
func (s *Store) MarkEnrollTokenUsed(ctx context.Context, token string) error {
	res, err := s.db.ExecContext(ctx,
		`UPDATE enroll_tokens SET used_at = ?, private_key = X'', authorized_key = ''
		 WHERE token = ? AND used_at IS NULL`,
		time.Now().UTC(), token)
	if err != nil {
		return fmt.Errorf("mark enroll token used: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("rows affected: %w", err)
	}
	// Zero rows means another request consumed the token first; treating that
	// as success would let one token enroll two nodes.
	if n == 0 {
		return fmt.Errorf("enroll token already used: %w", ErrConflict)
	}
	return nil
}

// PurgeExpiredEnrollTokens forgets old tickets. A spent one stays until it
// would have expired, so that running its command again says it was used.
func (s *Store) PurgeExpiredEnrollTokens(ctx context.Context) error {
	now := time.Now().UTC()
	_, err := s.db.ExecContext(ctx,
		`DELETE FROM enroll_tokens WHERE (used_at IS NOT NULL AND expires_at <= ?) OR expires_at < ?`,
		now, now.Add(-24*time.Hour))
	if err != nil {
		return fmt.Errorf("purge enroll tokens: %w", err)
	}
	return nil
}
