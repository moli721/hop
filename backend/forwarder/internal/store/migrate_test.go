package store

import (
	"context"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func openTemp(t *testing.T) *Store {
	t.Helper()
	st, err := Open(context.Background(), filepath.Join(t.TempDir(), "forwarder.db"))
	if err != nil {
		t.Fatalf("open: %v", err)
	}
	t.Cleanup(func() { st.Close() })
	return st
}

func TestMigrateCreatesEnrollTokenColumns(t *testing.T) {
	st := openTemp(t)

	tok := &EnrollToken{
		Token:         "t1",
		Name:          "台北落地",
		Host:          "vps.taotao99.xyz",
		SSHPort:       22,
		SSHUser:       "root",
		PortStart:     1,
		PortEnd:       65535,
		SkipUDPProbe:  true,
		PrivateKey:    []byte("key"),
		AuthorizedKey: "ssh-ed25519 AAAA",
		ExpiresAt:     time.Now().Add(time.Hour),
	}
	if err := st.CreateEnrollToken(context.Background(), tok); err != nil {
		t.Fatalf("create enroll token: %v", err)
	}

	got, err := st.EnrollTokenByValue(context.Background(), "t1")
	if err != nil {
		t.Fatalf("read back: %v", err)
	}
	if !got.SkipUDPProbe {
		t.Error("skip_udp_probe did not round-trip")
	}
}

func versionOf(t *testing.T, st *Store) int {
	t.Helper()
	var version int
	if err := st.db.QueryRow(`SELECT version FROM schema_version`).Scan(&version); err != nil {
		t.Fatalf("read schema_version: %v", err)
	}
	return version
}

// A new database and one opened again both end at the latest version, and a
// migration appended later runs on a database that already had all the others.
func TestMigrateRunsEachStepOnce(t *testing.T) {
	ctx := context.Background()
	path := filepath.Join(t.TempDir(), "forwarder.db")
	for i := 0; i < 2; i++ {
		st, err := Open(ctx, path)
		if err != nil {
			t.Fatalf("open %d: %v", i, err)
		}
		if got := versionOf(t, st); got != schemaVersion+len(migrations) {
			t.Errorf("version %d, want %d", got, schemaVersion+len(migrations))
		}
		st.Close()
	}

	full := migrations
	t.Cleanup(func() { migrations = full })
	migrations = append(append([]string(nil), full...), `CREATE TABLE added_later (id INTEGER)`)
	st, err := Open(ctx, path)
	if err != nil {
		t.Fatal(err)
	}
	defer st.Close()
	if _, err := st.db.Exec(`INSERT INTO added_later VALUES (1)`); err != nil {
		t.Errorf("the appended migration did not run: %v", err)
	}
}

// A step that fails leaves neither its changes nor its version behind, so the
// next start runs it again from the beginning.
func TestMigrateFailedStepLeavesNothing(t *testing.T) {
	ctx := context.Background()
	path := filepath.Join(t.TempDir(), "forwarder.db")
	st, err := Open(ctx, path)
	if err != nil {
		t.Fatal(err)
	}
	st.Close()

	full := migrations
	t.Cleanup(func() { migrations = full })
	migrations = append(append([]string(nil), full...), `CREATE TABLE half_done (id INTEGER); INSERT INTO no_such_table VALUES (1)`)
	if st, err = Open(ctx, path); err == nil {
		st.Close()
		t.Fatal("a failed migration was accepted")
	}
	migrations = full
	if st, err = Open(ctx, path); err != nil {
		t.Fatal(err)
	}
	defer st.Close()
	if _, err := st.db.Exec(`SELECT * FROM half_done`); err == nil {
		t.Error("the failed migration left a table behind")
	}
}

// Versions this build does not know are refused instead of silently skipping
// or repeating migrations.
func TestMigrateRefusesUnknownVersions(t *testing.T) {
	ctx := context.Background()
	for version, want := range map[int]string{schemaVersion + len(migrations) + 1: "newer than", schemaVersion - 1: "older than"} {
		path := filepath.Join(t.TempDir(), "forwarder.db")
		st, err := Open(ctx, path)
		if err != nil {
			t.Fatal(err)
		}
		if _, err := st.db.Exec(`UPDATE schema_version SET version = ?`, version); err != nil {
			t.Fatal(err)
		}
		st.Close()
		st, err = Open(ctx, path)
		if err == nil {
			st.Close()
			t.Fatalf("version %d accepted", version)
		}
		if !strings.Contains(err.Error(), want) {
			t.Errorf("version %d: %v", version, err)
		}
	}
}

// 券里带了目标节点就必须能存能取。这个字段错了不会报错，只会让重装悄悄
// 变成「新建了第二个节点」，而原节点连同链路仍然是坏的。
func TestEnrollTokenRoundTripsTargetNode(t *testing.T) {
	ctx := context.Background()
	st := openTemp(t)

	target := int64(7)
	tok := &EnrollToken{
		Token:         "reinstall-1",
		Name:          "香港中转",
		Host:          "203.0.113.9",
		SSHPort:       22,
		SSHUser:       "root",
		PortStart:     10000,
		PortEnd:       20000,
		PrivateKey:    []byte("sealed"),
		AuthorizedKey: "ssh-ed25519 AAAA hop-forwarder",
		ExpiresAt:     time.Now().UTC().Add(time.Hour),
		TargetNodeID:  &target,
	}
	if err := st.CreateEnrollToken(ctx, tok); err != nil {
		t.Fatalf("建券: %v", err)
	}

	got, err := st.EnrollTokenByValue(ctx, "reinstall-1")
	if err != nil {
		t.Fatalf("读券: %v", err)
	}
	if got.TargetNodeID == nil || *got.TargetNodeID != target {
		t.Fatalf("目标节点没有存下来: %v", got.TargetNodeID)
	}

	// 普通注册的券必须仍然是 nil，否则会误伤已有节点。
	plain := *tok
	plain.Token = "fresh-1"
	plain.TargetNodeID = nil
	if err := st.CreateEnrollToken(ctx, &plain); err != nil {
		t.Fatalf("建普通券: %v", err)
	}
	back, err := st.EnrollTokenByValue(ctx, "fresh-1")
	if err != nil {
		t.Fatalf("读普通券: %v", err)
	}
	if back.TargetNodeID != nil {
		t.Fatalf("普通注册的券不该带目标节点，实际 %v", *back.TargetNodeID)
	}
}

// 每个连接都要带上 WAL 下的 NORMAL 同步级别：驱动不认识的参数会被静默忽略，
// 那样每次提交仍要等磁盘，面板的小写入又会变回一次次刷盘。
func TestConnectionsSyncAtNormal(t *testing.T) {
	st, err := Open(context.Background(), filepath.Join(t.TempDir(), "forwarder.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer st.Close()
	var mode, level string
	if err := st.db.QueryRow(`PRAGMA journal_mode`).Scan(&mode); err != nil {
		t.Fatal(err)
	}
	if err := st.db.QueryRow(`PRAGMA synchronous`).Scan(&level); err != nil {
		t.Fatal(err)
	}
	if mode != "wal" || level != "1" {
		t.Fatalf("journal_mode=%s synchronous=%s，应为 wal 和 1（NORMAL）", mode, level)
	}
}
