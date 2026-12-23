package store

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
)

var ErrInvalidOrder = errors.New("排序内容无效，请刷新页面再试")

// ReorderRoutes saves display order, never the forwarding hops within a route.
func (s *Store) ReorderRoutes(ctx context.Context, ids []int64) error {
	seen := make(map[int64]bool, len(ids))
	for _, id := range ids {
		if id <= 0 || seen[id] {
			return ErrInvalidOrder
		}
		seen[id] = true
	}
	return s.inTx(ctx, func(tx *sql.Tx) error {
		rows, err := tx.QueryContext(ctx, "SELECT id FROM routes")
		if err != nil {
			return fmt.Errorf("read order membership: %w", err)
		}
		count, matches := 0, true
		for rows.Next() {
			var id int64
			if err := rows.Scan(&id); err != nil {
				rows.Close()
				return err
			}
			count++
			matches = matches && seen[id]
		}
		err = rows.Err()
		rows.Close()
		if err != nil {
			return err
		}
		if !matches || count != len(ids) {
			return fmt.Errorf("列表已经变了，请刷新页面再排序：%w", ErrConflict)
		}
		for position, id := range ids {
			if _, err := tx.ExecContext(ctx, "UPDATE routes SET sort_order=? WHERE id=?", position, id); err != nil {
				return fmt.Errorf("save order: %w", err)
			}
		}
		return nil
	})
}
