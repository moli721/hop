package store

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"strings"
	"testing"

	"github.com/moli721/hop/backend/forwarder/internal/storetest"
)

// A subscription's link survives a restart, stops working once it is reset,
// and never shows up in what the panel lists.
func TestSubscriptionCredentialLifecycle(t *testing.T) {
	ctx := context.Background()
	path := storetest.Path(t)
	st, e := Open(ctx, path)
	if e != nil {
		t.Fatal(e)
	}
	ids := seedSingBoxUsers(t, st, "a")
	old, next := sha256.Sum256([]byte("old")), sha256.Sum256([]byte("next"))
	v := &Subscription{Name: "saved"}
	if e = st.CreateSubscription(ctx, v, ids, old[:], []byte("sealed old")); e != nil {
		t.Fatal(e)
	}
	st.Close()
	if st, e = Open(ctx, path); e != nil {
		t.Fatal(e)
	}
	defer st.Close()
	hash, secret, e := st.SubscriptionTokenMaterial(ctx, v.ID)
	if e != nil || !bytes.Equal(hash, old[:]) || string(secret) != "sealed old" {
		t.Fatal("reopen lost credential", e)
	}
	if e = st.ResetSubscriptionToken(ctx, v.ID, next[:], []byte("sealed next")); e != nil {
		t.Fatal(e)
	}
	if _, e = st.SubscriptionByHash(ctx, old[:]); e == nil {
		t.Fatal("old link remained valid")
	}
	got, e := st.SubscriptionByHash(ctx, next[:])
	if e != nil || got.ID != v.ID || !got.LinkAvailable {
		t.Fatal(got, e)
	}
	if b, _ := json.Marshal(got); strings.Contains(string(b), "token") || strings.Contains(string(b), "hash") || strings.Contains(string(b), "sealed") {
		t.Fatalf("credential leak %s", b)
	}
}
