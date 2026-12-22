// Package store persists nodes, routes, operator accounts and audit records
// in a single SQLite file.
package store

import (
	"context"
	"database/sql"
	_ "embed"
	"errors"
	"fmt"
	"os"

	_ "modernc.org/sqlite"
)

var (
	ErrNotFound = errors.New("not found")
	ErrConflict = errors.New("conflicts with an existing record")
)

// Store owns the database handle and exposes typed accessors.
type Store struct {
	db *sql.DB
}

// Open prepares the database at path, creating and migrating it as needed.
func Open(ctx context.Context, path string) (*Store, error) {
	// busy_timeout keeps concurrent writers from failing outright; foreign_keys
	// is off by default in SQLite and must be enabled per connection.
	// synchronous NORMAL is SQLite's recommendation under WAL: a commit no
	// longer waits for the disk, and a power cut can lose the last commits
	// but never corrupts the database. With FULL every one of the panel's
	// small periodic writes was a flush of its own.
	dsn := path + "?_pragma=journal_mode(WAL)&_pragma=synchronous(NORMAL)&_pragma=busy_timeout(5000)&_pragma=foreign_keys(1)"
	db, err := sql.Open("sqlite", dsn)
	if err != nil {
		return nil, fmt.Errorf("open database: %w", err)
	}
	// SQLite tolerates one writer; a larger pool only produces lock contention.
	db.SetMaxOpenConns(1)

	if err := db.PingContext(ctx); err != nil {
		db.Close()
		return nil, fmt.Errorf("ping database: %w", err)
	}

	s := &Store{db: db}
	if err := s.migrate(ctx); err != nil {
		db.Close()
		return nil, fmt.Errorf("migrate: %w", err)
	}

	// SQLite creates the file with the process umask, which commonly yields
	// 0644. The rows hold encrypted node credentials and session tokens, so
	// the file is restricted to its owner regardless of umask. WAL and shared
	// memory sidecars carry the same data and need the same treatment.
	for _, suffix := range []string{"", "-wal", "-shm"} {
		if err := os.Chmod(path+suffix, 0o600); err != nil && !os.IsNotExist(err) {
			db.Close()
			return nil, fmt.Errorf("restrict database permissions: %w", err)
		}
	}
	return s, nil
}

func (s *Store) Close() error { return s.db.Close() }

// DB exposes the handle for callers that need a transaction.
func (s *Store) DB() *sql.DB { return s.db }

//go:embed schema.sql
var schema string

// schemaVersion is the version schema.sql describes. No Hop database is older.
const schemaVersion = 101

// migrations follow schema.sql in order; each runs exactly once. Never edit or
// remove a migration that has shipped, append a new one instead.
var migrations = []string{
	// A node can be in several subscriptions, so membership is keyed by both.
	`CREATE TABLE subscription_members_v2 (
		subscription_id INTEGER NOT NULL REFERENCES subscriptions(id) ON DELETE RESTRICT,
		user_id         INTEGER NOT NULL REFERENCES singbox_users(id) ON DELETE RESTRICT,
		node_id         INTEGER NOT NULL REFERENCES nodes(id) ON DELETE RESTRICT,
		protocol        TEXT NOT NULL,
		last_in         INTEGER NOT NULL DEFAULT 0,
		last_out        INTEGER NOT NULL DEFAULT 0,
		PRIMARY KEY (subscription_id, user_id)
	);
	INSERT INTO subscription_members_v2 SELECT subscription_id, user_id, node_id, protocol, last_in, last_out FROM subscription_members;
	DROP TABLE subscription_members;
	ALTER TABLE subscription_members_v2 RENAME TO subscription_members;
	CREATE INDEX idx_subscription_members_user ON subscription_members(user_id);`,

	// Hop 2.0 names its services, folders and keys on every machine
	// hop-forwarder; deploy/upgrade-from-v1.sh renames them there.
	`UPDATE singbox_users SET service_name = 'hop-forwarder-' || substr(service_name, 10) WHERE service_name LIKE 'fluxlite-%';
	UPDATE singbox_users SET config_path = '/etc/hop-forwarder/' || substr(config_path, 15) WHERE config_path LIKE '/etc/fluxlite/%';
	UPDATE enroll_tokens SET authorized_key = replace(authorized_key, ' fluxlite-', ' hop-forwarder-');
	UPDATE audit_logs SET actor = 'hop' WHERE actor = 'pulse';`,
}

// migrate creates the tables in a new database and brings an existing one up
// to date. Every step commits together with the version it reaches.
func (s *Store) migrate(ctx context.Context) error {
	if _, err := s.db.ExecContext(ctx,
		`CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)`); err != nil {
		return fmt.Errorf("create schema_version: %w", err)
	}
	var current int
	err := s.db.QueryRowContext(ctx, `SELECT version FROM schema_version`).Scan(&current)
	if errors.Is(err, sql.ErrNoRows) {
		current = schemaVersion
		err = s.inTx(ctx, func(tx *sql.Tx) error {
			if _, err := tx.ExecContext(ctx, schema); err != nil {
				return err
			}
			_, err := tx.ExecContext(ctx, `INSERT INTO schema_version (version) VALUES (?)`, current)
			return err
		})
		if err != nil {
			return fmt.Errorf("create tables: %w", err)
		}
	} else if err != nil {
		return fmt.Errorf("read schema_version: %w", err)
	}

	// Starting on a database this build does not know would skip or repeat
	// migrations, with nothing to say so.
	latest := schemaVersion + len(migrations)
	if current > latest {
		return fmt.Errorf("database version %d is newer than %d, the latest this build knows", current, latest)
	}
	if current < schemaVersion {
		return fmt.Errorf("database version %d is older than %d, the first Hop used", current, schemaVersion)
	}
	for ; current < latest; current++ {
		err := s.inTx(ctx, func(tx *sql.Tx) error {
			if _, err := tx.ExecContext(ctx, migrations[current-schemaVersion]); err != nil {
				return err
			}
			_, err := tx.ExecContext(ctx, `UPDATE schema_version SET version = ?`, current+1)
			return err
		})
		if err != nil {
			return fmt.Errorf("apply migration %d: %w", current+1, err)
		}
	}
	return nil
}

// inTx runs fn inside a transaction, rolling back on error.
func (s *Store) inTx(ctx context.Context, fn func(*sql.Tx) error) error {
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return fmt.Errorf("begin transaction: %w", err)
	}
	if err := fn(tx); err != nil {
		// The rollback error is deliberately discarded: the caller needs the
		// original failure, not the cleanup outcome.
		_ = tx.Rollback()
		return err
	}
	if err := tx.Commit(); err != nil {
		return fmt.Errorf("commit: %w", err)
	}
	return nil
}
