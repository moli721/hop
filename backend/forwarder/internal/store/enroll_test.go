package store

import (
	"errors"
	"testing"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/storetest"
)

func TestEnrollTokenLifecycle(t *testing.T) {
	ctx := t.Context()
	st := openTemp(t)
	jump := seedNode(t, st)
	machine, err := storetest.AddMachine(ctx, st, "new machine")
	if err != nil {
		t.Fatal(err)
	}
	add := func(token string, expires time.Duration) {
		t.Helper()
		err := st.CreateEnrollToken(ctx, &EnrollToken{
			Token: token, NodeID: machine, SSHUser: "root", PortStart: 1, PortEnd: 2, ViaNodeID: &jump.ID,
			PrivateKey: []byte("sealed"), AuthorizedKey: "public", ExpiresAt: time.Now().Add(expires),
		})
		if err != nil {
			t.Fatal(err)
		}
	}

	// A machine has one ticket: a new one replaces it.
	add("first", time.Hour)
	add("second", time.Hour)
	if _, err := st.EnrollTokenByValue(ctx, "first"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("replaced ticket: %v", err)
	}
	got, err := st.EnrollTokenByValue(ctx, "second")
	if err != nil || got.NodeID != machine || got.NodeName != "new machine" || got.ViaNodeID == nil || *got.ViaNodeID != jump.ID || !got.Usable(time.Now()) {
		t.Fatalf("ticket %+v, %v", got, err)
	}

	// It works once, and says afterwards that it was used, without the keys.
	if err := st.MarkEnrollTokenUsed(ctx, "second"); err != nil {
		t.Fatal(err)
	}
	if err := st.MarkEnrollTokenUsed(ctx, "second"); !errors.Is(err, ErrConflict) {
		t.Fatalf("used twice: %v", err)
	}
	if err := st.PurgeExpiredEnrollTokens(ctx); err != nil {
		t.Fatal(err)
	}
	spent, err := st.EnrollTokenByValue(ctx, "second")
	if err != nil || spent.Usable(time.Now()) || len(spent.PrivateKey) != 0 || spent.AuthorizedKey != "" {
		t.Fatalf("spent ticket %+v, %v", spent, err)
	}

	add("old", -25*time.Hour)
	if err := st.PurgeExpiredEnrollTokens(ctx); err != nil {
		t.Fatal(err)
	}
	if _, err := st.EnrollTokenByValue(ctx, "old"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expired ticket: %v", err)
	}
}
