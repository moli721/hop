package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
)

// Setting returns the value the panel stores under key, and whether there is one.
func (s *Store) Setting(ctx context.Context, key string) (string, bool, error) {
	var value string
	err := s.db.QueryRowContext(ctx, `SELECT value FROM app_settings WHERE key = ?`, key).Scan(&value)
	if errors.Is(err, sql.ErrNoRows) {
		return "", false, nil
	}
	if err != nil {
		return "", false, fmt.Errorf("read setting %s: %w", key, err)
	}
	return value, true, nil
}

// SetSetting stores value under key, replacing any earlier value.
func (s *Store) SetSetting(ctx context.Context, key, value string) error {
	_, err := s.db.ExecContext(ctx,
		`INSERT INTO app_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value`,
		key, value)
	if err != nil {
		return fmt.Errorf("write setting %s: %w", key, err)
	}
	return nil
}

// reinstallKey names the machines whose agent an upgrade left to be installed again.
const reinstallKey = "forwarding_reinstall_agents"

// AgentsToReinstall lists the machines still waiting for a new agent.
func (s *Store) AgentsToReinstall(ctx context.Context) ([]int64, error) {
	raw, ok, err := s.Setting(ctx, reinstallKey)
	if err != nil || !ok {
		return nil, err
	}
	var ids []int64
	if err := json.Unmarshal([]byte(raw), &ids); err != nil {
		return nil, fmt.Errorf("read %s: %w", reinstallKey, err)
	}
	return ids, nil
}

// SetAgentsToReinstall replaces that list; an empty one removes the setting.
func (s *Store) SetAgentsToReinstall(ctx context.Context, ids []int64) error {
	if len(ids) == 0 {
		_, err := s.db.ExecContext(ctx, `DELETE FROM app_settings WHERE key = ?`, reinstallKey)
		return err
	}
	raw, err := json.Marshal(ids)
	if err != nil {
		return err
	}
	return s.SetSetting(ctx, reinstallKey, string(raw))
}
