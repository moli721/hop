package store

import (
	"context"
	"database/sql"
	"errors"
	"time"
)

type Subscription struct {
	Mode string `json:"mode"`
	// InfoNodes adds placeholder nodes naming the expiry and remaining
	// traffic, for clients that do not show subscription usage.
	InfoNodes     bool                 `json:"info_nodes"`
	LinkAvailable bool                 `json:"link_available"`
	ID            int64                `json:"id"`
	Name          string               `json:"name"`
	Enabled       bool                 `json:"enabled"`
	Status        string               `json:"status"`
	QuotaBytes    int64                `json:"quota_bytes"`
	UsedBytes     int64                `json:"used_bytes"`
	ExpiresAt     *time.Time           `json:"expires_at"`
	CreatedAt     time.Time            `json:"created_at"`
	Members       []SubscriptionMember `json:"members"`
}
type SubscriptionMember struct {
	UserID   int64  `json:"user_id"`
	NodeID   int64  `json:"node_id"`
	Protocol string `json:"protocol"`
}

func (s *Store) SubscriptionByID(ctx context.Context, id int64) (*Subscription, error) {
	v := &Subscription{Members: []SubscriptionMember{}}
	var expiry sql.NullTime
	e := s.db.QueryRowContext(ctx, `SELECT id,name,enabled,status,quota_bytes,used_bytes,expires_at,created_at,COALESCE(length(token_secret)>0,0),mode,info_nodes FROM subscriptions WHERE id=?`, id).Scan(&v.ID, &v.Name, &v.Enabled, &v.Status, &v.QuotaBytes, &v.UsedBytes, &expiry, &v.CreatedAt, &v.LinkAvailable, &v.Mode, &v.InfoNodes)
	if errors.Is(e, sql.ErrNoRows) {
		return nil, ErrNotFound
	}
	if e != nil {
		return nil, e
	}
	if expiry.Valid {
		v.ExpiresAt = &expiry.Time
	}
	rows, e := s.db.QueryContext(ctx, `SELECT m.user_id,u.node_id,u.protocol FROM subscription_members m JOIN singbox_users u ON u.id=m.user_id WHERE m.subscription_id=? ORDER BY m.user_id`, id)
	if e != nil {
		return nil, e
	}
	defer rows.Close()
	for rows.Next() {
		var m SubscriptionMember
		if e = rows.Scan(&m.UserID, &m.NodeID, &m.Protocol); e != nil {
			return nil, e
		}
		v.Members = append(v.Members, m)
	}
	return v, rows.Err()
}
func (s *Store) ListSubscriptions(ctx context.Context) ([]*Subscription, error) {
	rows, e := s.db.QueryContext(ctx, `SELECT id FROM subscriptions ORDER BY id DESC`)
	if e != nil {
		return nil, e
	}
	var ids []int64
	for rows.Next() {
		var id int64
		if e = rows.Scan(&id); e != nil {
			rows.Close()
			return nil, e
		}
		ids = append(ids, id)
	}
	e = rows.Err()
	rows.Close()
	if e != nil {
		return nil, e
	}
	out := []*Subscription{}
	for _, id := range ids {
		v, e := s.SubscriptionByID(ctx, id)
		if e != nil {
			return nil, e
		}
		out = append(out, v)
	}
	return out, nil
}
func (s *Store) SubscriptionByHash(ctx context.Context, hash []byte) (*Subscription, error) {
	var id int64
	e := s.db.QueryRowContext(ctx, `SELECT id FROM subscriptions WHERE token_hash=?`, hash).Scan(&id)
	if e != nil {
		return nil, ErrNotFound
	}
	return s.SubscriptionByID(ctx, id)
}
func (s *Store) SetSubscriptionInfoNodes(ctx context.Context, id int64, on bool) error {
	r, err := s.db.ExecContext(ctx, `UPDATE subscriptions SET info_nodes=? WHERE id=?`, on, id)
	if err != nil {
		return err
	}
	return checkAffected(r, "subscription", id)
}

func (s *Store) RenameSubscription(ctx context.Context, id int64, name string) error {
	r, err := s.db.ExecContext(ctx, `UPDATE subscriptions SET name=? WHERE id=?`, name, id)
	if err != nil {
		return err
	}
	return checkAffected(r, "subscription", id)
}
func (s *Store) ResetSubscriptionToken(ctx context.Context, id int64, hash []byte, secret ...[]byte) error {
	var sealed []byte
	if len(secret) > 0 {
		sealed = secret[0]
	}
	r, e := s.db.ExecContext(ctx, `UPDATE subscriptions SET token_hash=?,token_secret=? WHERE id=?`, hash, sealed, id)
	if e != nil {
		return e
	}
	return checkAffected(r, "subscription", id)
}

// SubscriptionTokenMaterial is internal credential storage, never a JSON response.
func (s *Store) SubscriptionTokenMaterial(ctx context.Context, id int64) (hash, secret []byte, err error) {
	err = s.db.QueryRowContext(ctx, `SELECT token_hash,token_secret FROM subscriptions WHERE id=?`, id).Scan(&hash, &secret)
	if errors.Is(err, sql.ErrNoRows) {
		err = ErrNotFound
	}
	return
}

type SubscriptionCandidate struct {
	UserID   int64  `json:"user_id"`
	NodeID   int64  `json:"node_id"`
	Name     string `json:"name"`
	NodeName string `json:"node_name"`
	Protocol string `json:"protocol"`
	Port     int    `json:"port"`
	// Owned is always false: any node can be in any number of subscriptions.
	// It stays in the answer for pages that read it.
	Owned bool `json:"owned"`
}

func (s *Store) SubscriptionCandidates(ctx context.Context) ([]SubscriptionCandidate, error) {
	rows, err := s.db.QueryContext(ctx, `SELECT u.id,u.node_id,u.name,n.name,u.protocol,u.port FROM singbox_users u JOIN nodes n ON n.id=u.node_id WHERE u.source='managed' ORDER BY u.id`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []SubscriptionCandidate{}
	for rows.Next() {
		var v SubscriptionCandidate
		if err = rows.Scan(&v.UserID, &v.NodeID, &v.Name, &v.NodeName, &v.Protocol, &v.Port); err != nil {
			return nil, err
		}
		out = append(out, v)
	}
	return out, rows.Err()
}

// A single write transaction takes all selected nodes or none.
func (s *Store) CreateSubscription(ctx context.Context, v *Subscription, ids []int64, hash, secret []byte) error {
	if len(ids) < 1 || len(ids) > 100 {
		return ErrConflict
	}
	v.CreatedAt = time.Now().UTC()
	err := s.inTx(ctx, func(tx *sql.Tx) error {
		r, err := tx.ExecContext(ctx, `INSERT INTO subscriptions(name,enabled,status,quota_bytes,used_bytes,created_at,token_hash,token_secret,mode) VALUES(?,1,'active',0,0,?,?,?,'collection')`, v.Name, v.CreatedAt, hash, secret)
		if err != nil {
			return err
		}
		id, err := r.LastInsertId()
		if err != nil {
			return err
		}
		members := make([]SubscriptionMember, 0, len(ids))
		for _, uid := range ids {
			m, err := addSubscriptionMember(ctx, tx, id, uid)
			if err != nil {
				return err
			}
			members = append(members, m)
		}
		v.ID = id
		v.Members = members
		return nil
	})
	if err == nil {
		v.Mode = "collection"
		v.Enabled = true
		v.Status = "active"
		v.LinkAvailable = len(secret) > 0
	}
	return err
}

// addSubscriptionMember puts one panel-made node into a subscription; a node
// that is missing or external is a conflict.
func addSubscriptionMember(ctx context.Context, tx *sql.Tx, subscriptionID, uid int64) (SubscriptionMember, error) {
	var m SubscriptionMember
	var source string
	err := tx.QueryRowContext(ctx, `SELECT id,node_id,protocol,source FROM singbox_users WHERE id=?`, uid).Scan(&m.UserID, &m.NodeID, &m.Protocol, &source)
	if errors.Is(err, sql.ErrNoRows) || (err == nil && source != "managed") {
		return m, ErrConflict
	}
	if err != nil {
		return m, err
	}
	_, err = tx.ExecContext(ctx, `INSERT INTO subscription_members(subscription_id,user_id,node_id,protocol) VALUES(?,?,?,?)`, subscriptionID, uid, m.NodeID, m.Protocol)
	return m, err
}

// SetSubscriptionMembers makes a subscription hold exactly ids: the
// ones left out are taken out, the new ones added as when it was created. The
// link stays the same.
func (s *Store) SetSubscriptionMembers(ctx context.Context, id int64, ids []int64) error {
	if len(ids) < 1 || len(ids) > 100 {
		return ErrConflict
	}
	return s.inTx(ctx, func(tx *sql.Tx) error {
		rows, err := tx.QueryContext(ctx, `SELECT user_id FROM subscription_members WHERE subscription_id=?`, id)
		if err != nil {
			return err
		}
		current := map[int64]bool{}
		for rows.Next() {
			var uid int64
			if err = rows.Scan(&uid); err != nil {
				rows.Close()
				return err
			}
			current[uid] = true
		}
		rows.Close()
		if err = rows.Err(); err != nil {
			return err
		}
		keep := make(map[int64]bool, len(ids))
		for _, uid := range ids {
			keep[uid] = true
			if current[uid] {
				continue
			}
			if _, err = addSubscriptionMember(ctx, tx, id, uid); err != nil {
				return err
			}
		}
		for uid := range current {
			if keep[uid] {
				continue
			}
			if _, err = tx.ExecContext(ctx, `DELETE FROM subscription_members WHERE subscription_id=? AND user_id=?`, id, uid); err != nil {
				return err
			}
		}
		return nil
	})
}

func (s *Store) DeleteSubscription(ctx context.Context, id int64) error {
	return s.inTx(ctx, func(tx *sql.Tx) error {
		if _, err := tx.ExecContext(ctx, `DELETE FROM subscription_members WHERE subscription_id=?`, id); err != nil {
			return err
		}
		r, err := tx.ExecContext(ctx, `DELETE FROM subscriptions WHERE id=?`, id)
		if err != nil {
			return err
		}
		return checkAffected(r, "subscription", id)
	})
}
