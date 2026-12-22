package service

import (
	"bytes"
	"context"
	"fmt"

	"github.com/moli721/hop/backend/forwarder/internal/model"
)

// UpgradeV1Configs gives the node configs Hop 1.x saved the folder and tag 2.0 uses.
//
// They are sealed, so the database migration cannot reach the certificate paths
// inside them, and the next port change would write the old folder back to the
// node.
func (s *Service) UpgradeV1Configs(ctx context.Context) error {
	users, err := s.store.ListSingBoxUsers(ctx)
	if err != nil {
		return err
	}
	for _, u := range users {
		if u.Source != model.SingBoxManaged || len(u.ConfigBlob) == 0 {
			continue
		}
		plain, err := s.sealer.Open(u.ConfigBlob)
		if err != nil {
			return fmt.Errorf("open config of %s: %w", u.Name, err)
		}
		renamed := bytes.ReplaceAll(plain, []byte("/etc/fluxlite/"), []byte("/etc/hop-forwarder/"))
		renamed = bytes.ReplaceAll(renamed, []byte(`"fluxlite-`), []byte(`"hop-forwarder-`))
		if bytes.Equal(renamed, plain) {
			continue
		}
		sealed, err := s.sealer.Seal(renamed)
		if err != nil {
			return err
		}
		if err := s.store.CompareAndSwapSingBoxConfig(ctx, u.ID, u.ConfigBlob, sealed); err != nil {
			return fmt.Errorf("save config of %s: %w", u.Name, err)
		}
	}
	return nil
}
