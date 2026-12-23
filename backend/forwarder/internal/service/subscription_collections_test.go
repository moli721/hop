package service

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"github.com/moli721/hop/backend/forwarder/internal/cryptox"
	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/singbox"
	"github.com/moli721/hop/backend/forwarder/internal/store"
	"github.com/moli721/hop/backend/forwarder/internal/storetest"
	"log/slog"
	"strings"
	"sync"
	"testing"
	"time"
)

func subscriptionTestService(t *testing.T) (*Service, *model.Node) {
	t.Helper()
	st, e := store.Open(context.Background(), storetest.Path(t))
	if e != nil {
		t.Fatal(e)
	}
	t.Cleanup(func() { st.Close() })
	n := &model.Node{Name: "machine", Host: "127.0.0.1", SSHPort: 22, SSHUser: "root", AuthType: model.AuthPassword, AuthSecret: []byte("x"), PortStart: 10000, PortEnd: 10100}
	if e = storetest.CreateNode(context.Background(), st, n); e != nil {
		t.Fatal(e)
	}
	sealer, e := cryptox.NewSealer(bytes.Repeat([]byte{9}, cryptox.MasterKeySize))
	if e != nil {
		t.Fatal(e)
	}
	s := &Service{store: st, sealer: sealer, log: slog.Default()}
	s.jobs = newRouteJobs(s)
	return s, n
}

func collectionUser(t *testing.T, s *Service, nodeID int64, port int) *model.SingBoxUser {
	t.Helper()
	b, e := singbox.Generate(model.SingBoxSS2022, "selected", port, "/etc/test", "")
	if e != nil {
		t.Fatal(e)
	}
	return seedExportBundle(t, s, nodeID, b, fmt.Sprintf("selected-%d", port))
}
func TestCollectionLocalLifecycleAndNodePolicy(t *testing.T) {
	ctx := context.Background()
	s, n := subscriptionTestService(t)
	u := collectionUser(t, s, n.ID, 10001)
	other := collectionUser(t, s, n.ID, 10002)
	original := append([]byte(nil), u.ConfigBlob...)
	v, token, e := s.CreateSubscription(ctx, SubscriptionInput{Name: "collection", UserIDs: []int64{u.ID, other.ID}})
	if e != nil {
		t.Fatal(e)
	}
	if v.Mode != "collection" {
		t.Fatal(v)
	}
	if _, e = s.UpdateSubscription(ctx, v.ID, SubscriptionPatch{}); !errors.Is(e, ErrSubscriptionPolicy) {
		t.Fatal(e)
	}
	u.Name = "renamed"
	u.BaseQuotaBytes = 10
	if e = s.store.UpdateSingBoxUser(ctx, u); e != nil {
		t.Fatal(e)
	}
	other.Enabled = false
	if e = s.store.UpdateSingBoxUser(ctx, other); e != nil {
		t.Fatal(e)
	}
	result, e := s.RenderSubscription(ctx, 0, token, "clash")
	if e != nil || result.IncludedCount != 1 || !strings.Contains(string(result.Content), "renamed") {
		t.Fatalf("%+v %v", result, e)
	}
	// The disabled member is no longer served but still counted, and being
	// unlimited it leaves the subscription unlimited.
	if result.Name != "collection" || result.Usage.Total != 0 || result.Usage.Expire != nil {
		t.Fatalf("usage %+v name %q", result.Usage, result.Name)
	}
	updated, e := s.store.RecordSingBoxTraffic(ctx, u.ID, 20, 20)
	if e != nil || updated.QuotaPausedAt == nil {
		t.Fatal(updated, e)
	}
	// With no node left to serve, the link still answers with one placeholder
	// saying why, behind a direct default so the person keeps their connection.
	result, e = s.RenderSubscription(ctx, 0, token, "clash")
	if e != nil || result.IncludedCount != 1 || result.Usage.Upload+result.Usage.Download != 40 ||
		!strings.Contains(string(result.Content), "DIRECT") || !strings.Contains(string(result.Content), "节点暂不可用") {
		t.Fatalf("%+v %v", result, e)
	}
	if _, e = s.ExportSingBoxUser(ctx, u.ID, ""); e != nil {
		t.Fatal("being in a subscription blocked standalone export", e)
	}
	if e = s.DeleteSubscription(ctx, v.ID); e != nil {
		t.Fatal(e)
	}
	remaining, e := s.store.SingBoxUserByID(ctx, u.ID)
	if e != nil || !bytes.Equal(remaining.ConfigBlob, original) {
		t.Fatal("node changed", e)
	}
	if _, _, e = s.CreateSubscription(ctx, SubscriptionInput{Name: "freed", UserIDs: []int64{u.ID}}); e != nil {
		t.Fatal(e)
	}
	if e = s.store.DeleteSingBoxUser(ctx, u.ID); e != nil {
		t.Fatal(e)
	}
}

// A node can be in any number of collections, and leaving one does not touch
// the others. A refused selection leaves nothing behind.
func TestCollectionsShareNodesAndRollBack(t *testing.T) {
	ctx := context.Background()
	s, n := subscriptionTestService(t)
	u := collectionUser(t, s, n.ID, 10001)
	other := collectionUser(t, s, n.ID, 10002)
	var wg sync.WaitGroup
	out := make(chan error, 2)
	for i := 0; i < 2; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			_, _, e := s.CreateSubscription(ctx, SubscriptionInput{Name: "shared", UserIDs: []int64{u.ID}})
			out <- e
		}()
	}
	wg.Wait()
	close(out)
	for e := range out {
		if e != nil {
			t.Fatal(e)
		}
	}
	for _, ids := range [][]int64{{other.ID, 99999}, {other.ID, other.ID}} {
		if _, _, e := s.CreateSubscription(ctx, SubscriptionInput{Name: "rollback", UserIDs: ids}); e == nil {
			t.Fatal("invalid accepted")
		}
	}
	all, e := s.ListSubscriptions(ctx)
	if e != nil || len(all) != 2 || len(all[0].Members) != 1 || len(all[1].Members) != 1 {
		t.Fatal("partial subscription", e)
	}
	candidates, e := s.SubscriptionCandidates(ctx)
	if e != nil || len(candidates) != 2 || candidates[0].Owned {
		t.Fatal("a shared node must be listed once and stay free", candidates, e)
	}
	if e = s.DeleteSubscription(ctx, all[0].ID); e != nil {
		t.Fatal(e)
	}
	kept, e := s.store.SubscriptionByID(ctx, all[1].ID)
	if e != nil || len(kept.Members) != 1 {
		t.Fatal("deleting one collection emptied another", e)
	}
	u.Source = model.SingBoxExternal
	if e = s.store.UpdateSingBoxUser(ctx, u); e != nil {
		t.Fatal(e)
	}
	if _, _, e = s.CreateSubscription(ctx, SubscriptionInput{Name: "external", UserIDs: []int64{u.ID}}); !errors.Is(e, store.ErrConflict) {
		t.Fatal(e)
	}
	// Deleting the node takes it out of every collection.
	if e = s.store.DeleteSingBoxUser(ctx, u.ID); e != nil {
		t.Fatal(e)
	}
}
func TestCollectionRegularSamplerProcessesMember(t *testing.T) {
	ctx := context.Background()
	s, n := subscriptionTestService(t)
	u := collectionUser(t, s, n.ID, 10001)
	_, _, e := s.CreateSubscription(ctx, SubscriptionInput{Name: "collection", UserIDs: []int64{u.ID}})
	if e != nil {
		t.Fatal(e)
	}
	u.Enabled = false
	u.ExpiresAt = time.Now().Add(-time.Hour)
	if e = s.store.UpdateSingBoxUser(ctx, u); e != nil {
		t.Fatal(e)
	}
	if e = s.CollectSingBoxTraffic(ctx); e != nil {
		t.Fatal(e)
	}
	u, e = s.store.SingBoxUserByID(ctx, u.ID)
	if e != nil || u.Status != model.SingBoxStatusExpired {
		t.Fatal(u, e)
	}
}
