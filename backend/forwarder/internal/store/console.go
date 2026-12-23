package store

import (
	"context"
	"fmt"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/model"
)

func (s *Store) ListConsoleCommands(ctx context.Context) ([]*model.ConsoleCommand, error) {
	rows, err := s.db.QueryContext(ctx,
		`SELECT id, name, command, created_at FROM console_commands ORDER BY name`)
	if err != nil {
		return nil, fmt.Errorf("query console commands: %w", err)
	}
	defer rows.Close()

	var out []*model.ConsoleCommand
	for rows.Next() {
		c := &model.ConsoleCommand{}
		if err := rows.Scan(&c.ID, &c.Name, &c.Command, &c.CreatedAt); err != nil {
			return nil, fmt.Errorf("scan console command: %w", err)
		}
		out = append(out, c)
	}
	return out, rows.Err()
}

func (s *Store) CreateConsoleCommand(ctx context.Context, c *model.ConsoleCommand) error {
	c.CreatedAt = time.Now().UTC()
	res, err := s.db.ExecContext(ctx,
		`INSERT INTO console_commands (name, command, created_at) VALUES (?,?,?)`,
		c.Name, c.Command, c.CreatedAt)
	if err != nil {
		return fmt.Errorf("insert console command: %w", err)
	}
	id, err := res.LastInsertId()
	if err != nil {
		return fmt.Errorf("console command id: %w", err)
	}
	c.ID = id
	return nil
}

func (s *Store) DeleteConsoleCommand(ctx context.Context, id int64) error {
	res, err := s.db.ExecContext(ctx, `DELETE FROM console_commands WHERE id = ?`, id)
	if err != nil {
		return fmt.Errorf("delete console command: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("delete console command: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}
