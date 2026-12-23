// Package storetest makes throwaway databases that look like the hop.sqlite3
// the panel creates.
package storetest

import (
	"context"
	"database/sql"
	"os"
	"path/filepath"
	"runtime"
	"testing"

	_ "modernc.org/sqlite"

	"github.com/moli721/hop/backend/forwarder/internal/model"
)

// The part of the panel's own tables that forwarding reads.
const panelTables = `
CREATE TABLE nodes (id INTEGER PRIMARY KEY, name TEXT NOT NULL, sort_order INTEGER NOT NULL DEFAULT 0,
	public_ipv4 TEXT, public_ipv6 TEXT, uptime_seconds INTEGER, hardware_json TEXT, metrics_json TEXT, metrics_at INTEGER);
CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);`

// Path creates an empty database and returns where it is.
func Path(t testing.TB) string {
	t.Helper()
	_, here, _, _ := runtime.Caller(0)
	schema, err := os.ReadFile(filepath.Join(filepath.Dir(here), "../../../server/hop/forwarding/schema.sql"))
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(t.TempDir(), "hop.sqlite3")
	db, err := sql.Open("sqlite", path)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	if _, err := db.Exec(panelTables + string(schema)); err != nil {
		t.Fatal(err)
	}
	return path
}

// Store is what CreateNode needs of store.Store, which cannot be imported
// here because its own tests use this package.
type Store interface {
	DB() *sql.DB
	CreateNode(context.Context, *model.Node) error
}

// AddMachine adds a machine to the panel's list and returns its id.
func AddMachine(ctx context.Context, st Store, name string) (int64, error) {
	res, err := st.DB().ExecContext(ctx, `INSERT INTO nodes (name) VALUES (?)`, name)
	if err != nil {
		return 0, err
	}
	return res.LastInsertId()
}

// CreateNode adds n to the panel's list and turns forwarding on for it.
func CreateNode(ctx context.Context, st Store, n *model.Node) error {
	id, err := AddMachine(ctx, st, n.Name)
	if err != nil {
		return err
	}
	n.ID = id
	return st.CreateNode(ctx, n)
}
