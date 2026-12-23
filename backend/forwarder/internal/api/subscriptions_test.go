package api

import (
	"context"
	"crypto/sha256"
	"strings"
	"testing"
)

func TestSubscriptionHTTPRevocationAndPrivacy(t *testing.T) {
	srv, st := newTestServer(t)
	h := srv.Handler()
	ctx := context.Background()
	token := strings.Repeat("A", 43)
	hash := sha256.Sum256([]byte(token))
	v := seedSubscription(t, st, hash[:], nil)
	next := sha256.Sum256([]byte(strings.Repeat("C", 43)))
	if e := st.ResetSubscriptionToken(ctx, v.ID, next[:], nil); e != nil {
		t.Fatal(e)
	}
	var first string
	for _, secret := range []string{"invalid", token, strings.Repeat("B", 43)} {
		w := call(t, h, "GET", "/sub/"+secret, "", "192.0.2.2", nil)
		if w.Code != 404 {
			t.Fatalf("unavailable token response %d %s", w.Code, w.Body)
		}
		if first == "" {
			first = w.Body.String()
		} else if w.Body.String() != first {
			t.Fatal("uniform 404 violated")
		}
	}
	w := call(t, h, "GET", "/api/subscriptions", "admin", "192.0.2.3", nil)
	if w.Code != 200 || strings.Contains(w.Body.String(), token) || strings.Contains(w.Body.String(), "token_hash") {
		t.Fatalf("list leaked or failed %s", w.Body)
	}
	for i := 0; i < 11; i++ {
		w = call(t, h, "GET", "/sub/invalid", "", "192.0.2.4", nil)
	}
	if w.Code != 429 {
		t.Fatalf("public downloads not rate limited: %d", w.Code)
	}
}
