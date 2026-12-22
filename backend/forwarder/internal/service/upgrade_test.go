package service

import (
	"bytes"
	"context"
	"encoding/json"
	"strings"
	"testing"

	"github.com/moli721/hop/backend/forwarder/internal/singbox"
)

func TestUpgradeV1ConfigsRenamesFolderAndTag(t *testing.T) {
	ctx := context.Background()
	s, node := subscriptionTestService(t)
	bundle, err := singbox.Generate("hysteria2", "mine", 10001, "/etc/fluxlite/singbox/6", "")
	if err != nil {
		t.Fatal(err)
	}
	saved, err := json.Marshal(bundle)
	if err != nil {
		t.Fatal(err)
	}
	saved = bytes.ReplaceAll(saved, []byte("hop-forwarder-mine"), []byte("fluxlite-mine"))
	if err := json.Unmarshal(saved, bundle); err != nil {
		t.Fatal(err)
	}
	u := seedExportBundle(t, s, node.ID, bundle, "mine")
	for range 2 {
		if err := s.UpgradeV1Configs(ctx); err != nil {
			t.Fatal(err)
		}
		got, err := s.store.SingBoxUserByID(ctx, u.ID)
		if err != nil {
			t.Fatal(err)
		}
		plain, err := s.sealer.Open(got.ConfigBlob)
		if err != nil {
			t.Fatal(err)
		}
		if strings.Contains(string(plain), "fluxlite") || !strings.Contains(string(plain), "/etc/hop-forwarder/singbox/6/server.crt") ||
			!strings.Contains(string(plain), `"hop-forwarder-mine"`) {
			t.Fatalf("saved config still has old names: %s", plain)
		}
	}
}
