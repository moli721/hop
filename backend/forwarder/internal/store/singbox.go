package store

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"math"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/model"
)

func (s *Store) CreateSingBoxUser(ctx context.Context, u *model.SingBoxUser) error {
	if err := u.Validate(); err != nil {
		return err
	}
	now := time.Now().UTC()
	u.CreatedAt, u.UpdatedAt = now, now
	if u.Status == "" {
		u.Status = model.SingBoxStatusUnknown
	}
	res, err := s.db.ExecContext(ctx, `
		INSERT INTO singbox_users (node_id,name,protocol,port,enabled,source,status,
			service_name,config_path,external_path,config_blob,base_quota_bytes,
			top_up_bytes,used_in,used_out,raw_in,raw_out,period_started_at,
			period_ends_at,period_days,expires_at,quota_paused_at,upload_limit_bps,download_limit_bps,rate_limit_error,
			address_family,public_host,public_port,created_at,updated_at)
		VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)`,
		u.NodeID, u.Name, u.Protocol, u.Port, u.Enabled, u.Source, u.Status,
		u.ServiceName, u.ConfigPath, u.ExternalPath, u.ConfigBlob, u.BaseQuotaBytes,
		u.TopUpBytes, u.UsedIn, u.UsedOut, u.RawIn, u.RawOut, u.PeriodStartedAt,
		u.PeriodEndsAt, u.PeriodDays, nullableExpiry(u.ExpiresAt), u.QuotaPausedAt, u.UploadLimitBps, u.DownloadLimitBps, u.RateLimitError,
		u.AddressFamily, u.PublicHost, u.PublicPort, u.CreatedAt, u.UpdatedAt)
	if err != nil {
		if isUniqueViolation(err) {
			return fmt.Errorf("这台机器上已有同名或同端口的代理节点：%w", ErrConflict)
		}
		return fmt.Errorf("insert sing-box user: %w", err)
	}
	u.ID, err = res.LastInsertId()
	return err
}

func (s *Store) SingBoxUserByID(ctx context.Context, id int64) (*model.SingBoxUser, error) {
	row := s.db.QueryRowContext(ctx, singBoxSelect+` WHERE id = ?`, id)
	u, err := scanSingBoxUser(row)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, fmt.Errorf("sing-box user %d: %w", id, ErrNotFound)
	}
	if err != nil {
		return nil, fmt.Errorf("scan sing-box user: %w", err)
	}
	return u, nil
}

func (s *Store) SingBoxUserByNodePort(ctx context.Context, nodeID int64, port int) (*model.SingBoxUser, error) {
	row := s.db.QueryRowContext(ctx, singBoxSelect+` WHERE node_id=? AND port=?`, nodeID, port)
	u, err := scanSingBoxUser(row)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, fmt.Errorf("sing-box user on %d:%d: %w", nodeID, port, ErrNotFound)
	}
	return u, err
}

func (s *Store) ListSingBoxUsers(ctx context.Context) ([]*model.SingBoxUser, error) {
	rows, err := s.db.QueryContext(ctx, singBoxSelect+` ORDER BY name, id`)
	if err != nil {
		return nil, fmt.Errorf("list sing-box users: %w", err)
	}
	defer rows.Close()
	var out []*model.SingBoxUser
	for rows.Next() {
		u, err := scanSingBoxUser(rows)
		if err != nil {
			return nil, fmt.Errorf("scan sing-box user: %w", err)
		}
		out = append(out, u)
	}
	return out, rows.Err()
}

func (s *Store) ListSingBoxUsersOnNode(ctx context.Context, nodeID int64) ([]*model.SingBoxUser, error) {
	rows, err := s.db.QueryContext(ctx, singBoxSelect+` WHERE node_id=? ORDER BY id`, nodeID)
	if err != nil {
		return nil, fmt.Errorf("list sing-box users on node: %w", err)
	}
	defer rows.Close()
	var out []*model.SingBoxUser
	for rows.Next() {
		u, err := scanSingBoxUser(rows)
		if err != nil {
			return nil, fmt.Errorf("scan sing-box user on node: %w", err)
		}
		out = append(out, u)
	}
	return out, rows.Err()
}

const singBoxSelect = `SELECT id,node_id,name,protocol,port,enabled,source,status,
	service_name,config_path,external_path,config_blob,base_quota_bytes,top_up_bytes,
	used_in,used_out,raw_in,raw_out,period_started_at,period_ends_at,period_days,expires_at,quota_paused_at,
	upload_limit_bps,download_limit_bps,rate_limit_error,address_family,public_host,public_port,created_at,updated_at FROM singbox_users`

type rowScanner interface{ Scan(...any) error }

func scanSingBoxUser(row rowScanner) (*model.SingBoxUser, error) {
	u := &model.SingBoxUser{}
	var expires sql.NullTime
	err := row.Scan(&u.ID, &u.NodeID, &u.Name, &u.Protocol, &u.Port, &u.Enabled,
		&u.Source, &u.Status, &u.ServiceName, &u.ConfigPath, &u.ExternalPath,
		&u.ConfigBlob, &u.BaseQuotaBytes, &u.TopUpBytes, &u.UsedIn, &u.UsedOut,
		&u.RawIn, &u.RawOut, &u.PeriodStartedAt, &u.PeriodEndsAt, &u.PeriodDays, &expires, &u.QuotaPausedAt,
		&u.UploadLimitBps, &u.DownloadLimitBps, &u.RateLimitError,
		&u.AddressFamily, &u.PublicHost, &u.PublicPort, &u.CreatedAt, &u.UpdatedAt)
	if err == nil {
		if expires.Valid {
			u.ExpiresAt = expires.Time
		}
	}
	return u, err
}

// UpdateSingBoxUser writes the whole record. It is only for creating and
// adopting a node, while nothing else changes it: usage, quota and state move
// under the collector and the operator at once, and writing back a record read
// a moment ago would undo what the other just did. Each of those has a narrow
// update of its own below.
func (s *Store) UpdateSingBoxUser(ctx context.Context, u *model.SingBoxUser) error {
	if err := u.Validate(); err != nil {
		return err
	}
	u.UpdatedAt = time.Now().UTC()
	res, err := s.db.ExecContext(ctx, `UPDATE singbox_users SET name=?, protocol=?, port=?,
		enabled=?, source=?, status=?, service_name=?, config_path=?, external_path=?,
		config_blob=?, base_quota_bytes=?, top_up_bytes=?, used_in=?, used_out=?, raw_in=?, raw_out=?, period_started_at=?,
		period_ends_at=?, period_days=?, expires_at=?, quota_paused_at=?, upload_limit_bps=?, download_limit_bps=?, rate_limit_error=?, updated_at=? WHERE id=?`,
		u.Name, u.Protocol, u.Port, u.Enabled, u.Source, u.Status, u.ServiceName,
		u.ConfigPath, u.ExternalPath, u.ConfigBlob, u.BaseQuotaBytes, u.TopUpBytes, u.UsedIn, u.UsedOut, u.RawIn, u.RawOut,
		u.PeriodStartedAt, u.PeriodEndsAt, u.PeriodDays, nullableExpiry(u.ExpiresAt), u.QuotaPausedAt, u.UploadLimitBps, u.DownloadLimitBps, u.RateLimitError, u.UpdatedAt, u.ID)
	if err != nil {
		if isUniqueViolation(err) {
			return fmt.Errorf("这台机器上已有同名或同端口的代理节点：%w", ErrConflict)
		}
		return fmt.Errorf("update sing-box user: %w", err)
	}
	return checkAffected(res, "sing-box user", u.ID)
}

// SingBoxEdit is what an operator may change about a node.
type SingBoxEdit struct {
	Name                             string
	QuotaBytes                       int64
	PeriodDays                       int
	ExpiresAt                        time.Time
	UploadLimitBps, DownloadLimitBps int64
	Address                          model.SingBoxAddress
}

// EditSingBoxUser saves an operator's changes and returns the record they were
// made to.
func (s *Store) EditSingBoxUser(ctx context.Context, id int64, e SingBoxEdit) (*model.SingBoxUser, error) {
	return s.changeSingBoxUser(ctx, id, func(tx *sql.Tx, u *model.SingBoxUser) error {
		if err := setSingBoxQuota(u, e.QuotaBytes); err != nil {
			return err
		}
		if u.UploadLimitBps != e.UploadLimitBps || u.DownloadLimitBps != e.DownloadLimitBps {
			u.RateLimitError = model.SingBoxLimitPending
		}
		u.Name, u.ExpiresAt = e.Name, e.ExpiresAt
		u.UploadLimitBps, u.DownloadLimitBps, u.PeriodDays = e.UploadLimitBps, e.DownloadLimitBps, e.PeriodDays
		u.PeriodEndsAt = u.PeriodStartedAt.Add(time.Duration(u.PeriodDays) * 24 * time.Hour)
		if err := u.Validate(); err != nil {
			return err
		}
		_, err := tx.ExecContext(ctx, `UPDATE singbox_users SET name=?, base_quota_bytes=?, top_up_bytes=?, period_days=?,
			period_ends_at=?, expires_at=?, upload_limit_bps=?, download_limit_bps=?, rate_limit_error=?,
			address_family=?, public_host=?, public_port=?, updated_at=? WHERE id=?`,
			u.Name, u.BaseQuotaBytes, u.TopUpBytes, u.PeriodDays, u.PeriodEndsAt, nullableExpiry(u.ExpiresAt),
			u.UploadLimitBps, u.DownloadLimitBps, u.RateLimitError, e.Address.AddressFamily, e.Address.PublicHost, e.Address.PublicPort,
			time.Now().UTC(), id)
		if err != nil && isUniqueViolation(err) {
			return fmt.Errorf("这台机器上已有同名或同端口的代理节点：%w", ErrConflict)
		}
		return err
	})
}

// setSingBoxQuota sets the allowance of every period. A top-up belongs to the
// current one and survives, unless there is no limit to add it to. A node that
// is over its quota may keep it, but no quota may be set below what is used.
func setSingBoxQuota(u *model.SingBoxUser, bytes int64) error {
	if u.BaseQuotaBytes == bytes {
		return nil
	}
	if u.BaseQuotaBytes == 0 || bytes == 0 {
		u.TopUpBytes = 0
	}
	u.BaseQuotaBytes = bytes
	if err := u.Validate(); err != nil {
		return err
	}
	if u.QuotaBytes() > 0 && u.QuotaBytes() < u.UsedBytes() {
		return model.ErrSingBoxQuotaBelowUsed
	}
	return nil
}

func (s *Store) SetSingBoxQuota(ctx context.Context, id, bytes int64) error {
	_, err := s.changeSingBoxUser(ctx, id, func(tx *sql.Tx, u *model.SingBoxUser) error {
		if err := setSingBoxQuota(u, bytes); err != nil {
			return err
		}
		_, err := tx.ExecContext(ctx, `UPDATE singbox_users SET base_quota_bytes=?, top_up_bytes=?, updated_at=? WHERE id=?`,
			u.BaseQuotaBytes, u.TopUpBytes, time.Now().UTC(), id)
		return err
	})
	return err
}

// changeSingBoxUser reads a record and changes it with no other write in
// between, and returns it as it was before.
func (s *Store) changeSingBoxUser(ctx context.Context, id int64, change func(*sql.Tx, *model.SingBoxUser) error) (*model.SingBoxUser, error) {
	var before *model.SingBoxUser
	err := s.inTx(ctx, func(tx *sql.Tx) error {
		u, err := scanSingBoxUser(tx.QueryRowContext(ctx, singBoxSelect+` WHERE id = ?`, id))
		if errors.Is(err, sql.ErrNoRows) {
			return fmt.Errorf("sing-box user %d: %w", id, ErrNotFound)
		}
		if err != nil {
			return fmt.Errorf("scan sing-box user: %w", err)
		}
		was := *u
		before = &was
		return change(tx, u)
	})
	if err != nil {
		return nil, err
	}
	return before, nil
}

// setSingBox updates columns of one record that nothing else decides.
func (s *Store) setSingBox(ctx context.Context, id int64, columns string, args ...any) error {
	res, err := s.db.ExecContext(ctx, `UPDATE singbox_users SET `+columns+`, updated_at=? WHERE id=?`, append(args, time.Now().UTC(), id)...)
	if err != nil {
		return fmt.Errorf("update sing-box user: %w", err)
	}
	return checkAffected(res, "sing-box user", id)
}

func (s *Store) SetSingBoxExpiry(ctx context.Context, id int64, at time.Time) error {
	return s.setSingBox(ctx, id, `expires_at=?`, nullableExpiry(at))
}

// SetSingBoxRateError records why a node's speed limit is not in force; empty
// says that it is.
func (s *Store) SetSingBoxRateError(ctx context.Context, id int64, reason string) error {
	return s.setSingBox(ctx, id, `rate_limit_error=?`, reason)
}

// SetSingBoxState records whether a node runs and, when it does not, why. The
// panel starts a node again by itself only while its quota or its expiry is
// what stopped it, so any other state forgets that the quota ever did.
func (s *Store) SetSingBoxState(ctx context.Context, id int64, enabled bool, status model.SingBoxStatus) error {
	return s.setSingBox(ctx, id, `enabled=?, status=?, quota_paused_at=CASE ?
		WHEN 'exhausted' THEN COALESCE(quota_paused_at, ?) WHEN 'expired' THEN quota_paused_at END`,
		enabled, status, status, time.Now().UTC())
}

// SetSingBoxInUse records whether clients are using a running node. A node
// that was stopped since it was looked at keeps the reason it was stopped for.
func (s *Store) SetSingBoxInUse(ctx context.Context, id int64, inUse bool) error {
	status := model.SingBoxStatusStopped
	if inUse {
		status = model.SingBoxStatusRunning
	}
	_, err := s.db.ExecContext(ctx, `UPDATE singbox_users SET status=?, updated_at=?
		WHERE id=? AND enabled=1 AND status IN ('unknown','running','stopped')`, status, time.Now().UTC(), id)
	return err
}

// MoveSingBoxPort records a managed user's new port and the configuration that
// goes with it. counted is the last reading of the old port, nil when there is
// none; the new port's counters start from zero. All of it lands at once, so a
// reading of the old port that is still on its way cannot be added afterwards.
// Nothing is written if the port or the configuration changed since the caller
// read them.
func (s *Store) MoveSingBoxPort(ctx context.Context, id int64, fromPort, toPort int, previous, next []byte, counted *[2]int64) error {
	return s.inTx(ctx, func(tx *sql.Tx) error {
		if counted != nil {
			if err := recordSingBoxTraffic(ctx, tx, id, fromPort, *counted); err != nil {
				return err
			}
		}
		res, err := tx.ExecContext(ctx, `UPDATE singbox_users SET port=?, config_blob=?, raw_in=0, raw_out=0,
			rate_limit_error=CASE WHEN upload_limit_bps > 0 OR download_limit_bps > 0 THEN ? ELSE '' END, updated_at=?
			WHERE id=? AND source='managed' AND port=? AND config_blob=?`,
			toPort, next, model.SingBoxLimitPending, time.Now().UTC(), id, fromPort, previous)
		if err != nil {
			if isUniqueViolation(err) {
				return fmt.Errorf("端口 %d 已经被别的代理节点占用：%w", toPort, ErrConflict)
			}
			return fmt.Errorf("move sing-box port: %w", err)
		}
		count, err := res.RowsAffected()
		if err != nil {
			return fmt.Errorf("move sing-box port: %w", err)
		}
		if count == 0 {
			return fmt.Errorf("改端口时节点又被改动了，请刷新后再试：%w", ErrConflict)
		}
		return nil
	})
}

func (s *Store) DeleteSingBoxUser(ctx context.Context, id int64) error {
	return s.inTx(ctx, func(tx *sql.Tx) error {
		if _, err := tx.ExecContext(ctx, `DELETE FROM subscription_members WHERE user_id=?`, id); err != nil {
			return err
		}
		res, err := tx.ExecContext(ctx, `DELETE FROM singbox_users WHERE id=?`, id)
		if err != nil {
			return fmt.Errorf("delete sing-box user: %w", err)
		}
		return checkAffected(res, "sing-box user", id)
	})
}

func (s *Store) AddSingBoxTopUp(ctx context.Context, id, bytes int64) error {
	if bytes <= 0 {
		return model.ErrSingBoxQuota
	}
	_, err := s.changeSingBoxUser(ctx, id, func(tx *sql.Tx, u *model.SingBoxUser) error {
		// Past what the column holds, SQLite would turn it into a fraction that
		// no longer reads back.
		if bytes > math.MaxInt64-max(u.BaseQuotaBytes, 0)-u.TopUpBytes {
			return model.ErrSingBoxQuota
		}
		_, err := tx.ExecContext(ctx, `UPDATE singbox_users SET top_up_bytes=?, updated_at=? WHERE id=?`,
			u.TopUpBytes+bytes, time.Now().UTC(), id)
		return err
	})
	return err
}

// ReduceSingBoxQuota takes from the current period's top-up before the base.
func (s *Store) ReduceSingBoxQuota(ctx context.Context, id, bytes int64) error {
	if bytes <= 0 {
		return model.ErrSingBoxQuota
	}
	_, err := s.changeSingBoxUser(ctx, id, func(tx *sql.Tx, u *model.SingBoxUser) error {
		total := u.QuotaBytes()
		if bytes >= total || bytes > total-u.UsedBytes() {
			return model.ErrSingBoxQuotaBelowUsed
		}
		fromTopUp := min(bytes, u.TopUpBytes)
		_, err := tx.ExecContext(ctx, `UPDATE singbox_users SET base_quota_bytes=?, top_up_bytes=?, updated_at=? WHERE id=?`,
			u.BaseQuotaBytes-(bytes-fromTopUp), u.TopUpBytes-fromTopUp, time.Now().UTC(), id)
		return err
	})
	return err
}

// ResetSingBoxUsage keeps raw_in and raw_out: the counters on the machine go
// on from where they are, and without that baseline the next sample would add
// everything counted so far back onto the usage.
func (s *Store) ResetSingBoxUsage(ctx context.Context, id int64) error {
	return s.setSingBox(ctx, id, `used_in=0, used_out=0`)
}

// RestartSingBoxCounters notes that a node's counters on the machine are new
// and stand at zero, so all they show from now on is added.
func (s *Store) RestartSingBoxCounters(ctx context.Context, id int64) error {
	return s.setSingBox(ctx, id, `raw_in=0, raw_out=0`)
}

// RollSingBoxPeriod starts the period that contains now, with nothing used and
// no top-up. It does nothing while the current one still runs.
func (s *Store) RollSingBoxPeriod(ctx context.Context, id int64, now time.Time) error {
	_, err := s.changeSingBoxUser(ctx, id, func(tx *sql.Tx, u *model.SingBoxUser) error {
		if now.Before(u.PeriodEndsAt) {
			return nil
		}
		days := max(u.PeriodDays, 1)
		for !now.Before(u.PeriodEndsAt) {
			u.PeriodStartedAt = u.PeriodEndsAt
			u.PeriodEndsAt = u.PeriodEndsAt.Add(time.Duration(days) * 24 * time.Hour)
		}
		_, err := tx.ExecContext(ctx, `UPDATE singbox_users SET period_started_at=?, period_ends_at=?,
			top_up_bytes=0, used_in=0, used_out=0, updated_at=? WHERE id=?`,
			u.PeriodStartedAt, u.PeriodEndsAt, time.Now().UTC(), id)
		return err
	})
	return err
}

// RecordSingBoxTraffic adds what the counters of a node's port grew by since
// the last reading. A reading below the last one means that they started over,
// so all of it is new. A reading of a port the node has left is ignored.
func (s *Store) RecordSingBoxTraffic(ctx context.Context, id int64, port int, counted [2]int64) error {
	return s.inTx(ctx, func(tx *sql.Tx) error { return recordSingBoxTraffic(ctx, tx, id, port, counted) })
}

func recordSingBoxTraffic(ctx context.Context, tx *sql.Tx, id int64, port int, counted [2]int64) error {
	in, out, now := counted[0], counted[1], time.Now().UTC()
	// An idle node costs no write.
	if _, err := tx.ExecContext(ctx, `UPDATE singbox_users SET
		used_in = used_in + CASE WHEN ? >= raw_in THEN ? - raw_in ELSE ? END,
		used_out = used_out + CASE WHEN ? >= raw_out THEN ? - raw_out ELSE ? END,
		raw_in = ?, raw_out = ?, updated_at = ?
		WHERE id = ? AND port = ? AND (raw_in <> ? OR raw_out <> ?)`,
		in, in, in, out, out, out, in, out, now, id, port, in, out); err != nil {
		return fmt.Errorf("record sing-box traffic: %w", err)
	}
	// From here on the node may no longer be handed out, even while the machine
	// has yet to stop it.
	if _, err := tx.ExecContext(ctx, `UPDATE singbox_users SET quota_paused_at = ?
		WHERE id = ? AND enabled = 1 AND quota_paused_at IS NULL
		AND base_quota_bytes > 0 AND used_in + used_out >= base_quota_bytes + top_up_bytes`, now, id); err != nil {
		return fmt.Errorf("record sing-box quota: %w", err)
	}
	return nil
}

// PortClaimed checks both Realm hops and sing-box users because both bind on
// the same node namespace but live in different tables.
func (s *Store) PortClaimed(ctx context.Context, nodeID int64, port int, exceptUserID int64) (bool, error) {
	var n int
	if err := s.db.QueryRowContext(ctx, `SELECT count(*) FROM route_hops WHERE node_id=? AND relay_port=?`, nodeID, port).Scan(&n); err != nil {
		return false, err
	}
	if n > 0 {
		return true, nil
	}
	if err := s.db.QueryRowContext(ctx, `SELECT count(*) FROM singbox_users WHERE node_id=? AND port=? AND id<>?`, nodeID, port, exceptUserID).Scan(&n); err != nil {
		return false, err
	}
	return n > 0, nil
}

func nullableExpiry(t time.Time) any {
	if t.IsZero() {
		return nil
	}
	return t
}
