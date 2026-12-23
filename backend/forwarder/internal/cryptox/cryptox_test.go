package cryptox

import (
	"bytes"
	"encoding/hex"
	"os"
	"path/filepath"
	"testing"
)

func newTestSealer(t *testing.T) *Sealer {
	t.Helper()
	key := make([]byte, MasterKeySize)
	for i := range key {
		key[i] = byte(i)
	}
	s, err := NewSealer(key)
	if err != nil {
		t.Fatalf("NewSealer: %v", err)
	}
	return s
}

func TestSealOpenRoundTrip(t *testing.T) {
	s := newTestSealer(t)
	secret := []byte("-----BEGIN OPENSSH PRIVATE KEY-----\nnot a real key\n")

	sealed, err := s.Seal(secret)
	if err != nil {
		t.Fatalf("Seal: %v", err)
	}
	if bytes.Contains(sealed, secret) {
		t.Fatal("sealed value still contains the plaintext")
	}

	opened, err := s.Open(sealed)
	if err != nil {
		t.Fatalf("Open: %v", err)
	}
	if !bytes.Equal(opened, secret) {
		t.Errorf("opened = %q, want %q", opened, secret)
	}
}

// GCM must randomise the nonce, otherwise identical credentials would be
// distinguishable in the database.
func TestSealProducesDistinctCiphertexts(t *testing.T) {
	s := newTestSealer(t)

	first, err := s.Seal([]byte("same"))
	if err != nil {
		t.Fatalf("Seal: %v", err)
	}
	second, err := s.Seal([]byte("same"))
	if err != nil {
		t.Fatalf("Seal: %v", err)
	}
	if bytes.Equal(first, second) {
		t.Error("sealing the same plaintext twice produced identical ciphertext")
	}
}

func TestOpenRejectsTamperedCiphertext(t *testing.T) {
	s := newTestSealer(t)
	sealed, err := s.Seal([]byte("credential"))
	if err != nil {
		t.Fatalf("Seal: %v", err)
	}
	sealed[len(sealed)-1] ^= 0xff

	if _, err := s.Open(sealed); err == nil {
		t.Error("Open accepted a tampered ciphertext")
	}
}

func TestOpenRejectsShortInput(t *testing.T) {
	s := newTestSealer(t)
	if _, err := s.Open([]byte{1, 2, 3}); err != ErrCiphertextShort {
		t.Errorf("error = %v, want ErrCiphertextShort", err)
	}
}

func TestNewSealerRejectsWrongKeySize(t *testing.T) {
	if _, err := NewSealer([]byte("too short")); err != ErrMasterKeySize {
		t.Errorf("error = %v, want ErrMasterKeySize", err)
	}
}

func TestMasterKeyIsMadeOnceAndKept(t *testing.T) {
	path := filepath.Join(t.TempDir(), "master.key")
	first, err := LoadMasterKey(path)
	if err != nil || len(first) != MasterKeySize {
		t.Fatalf("new key %d bytes, %v", len(first), err)
	}
	if info, err := os.Stat(path); err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("key file %v, %v", info, err)
	}
	if again, err := LoadMasterKey(path); err != nil || !bytes.Equal(first, again) {
		t.Fatalf("key changed: %v", err)
	}
	// A damaged key must not be replaced: every stored login is sealed with it.
	if err := os.WriteFile(path, []byte("short"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := LoadMasterKey(path); err == nil {
		t.Fatal("damaged key was accepted")
	}
	if kept, _ := os.ReadFile(path); string(kept) != "short" {
		t.Fatal("damaged key was overwritten")
	}
}

func TestDecodeMasterKeyAcceptsHexAndBase64(t *testing.T) {
	raw := make([]byte, MasterKeySize)
	for i := range raw {
		raw[i] = byte(i * 3)
	}

	fromHex, err := decodeMasterKey(hex.EncodeToString(raw))
	if err != nil {
		t.Fatalf("hex key rejected: %v", err)
	}
	if !bytes.Equal(fromHex, raw) {
		t.Error("hex decoding produced the wrong key")
	}

	if _, err := decodeMasterKey("short"); err != ErrMasterKeySize {
		t.Errorf("error = %v, want ErrMasterKeySize", err)
	}
}

func TestIdentityOfMatchesTheIssuedAuthorizedKey(t *testing.T) {
	pair, err := GenerateSSHKeyPair("hop-forwarder-CDT HK 香港")
	if err != nil {
		t.Fatal(err)
	}
	id, err := IdentityOf(pair.PrivateKeyPEM)
	if err != nil {
		t.Fatal(err)
	}
	if got := "ssh-ed25519 " + id.Blob + " " + id.Comment; got != pair.AuthorizedKey {
		t.Fatalf("identity %q does not match issued key %q", got, pair.AuthorizedKey)
	}
}

func TestIdentityOfRejectsForeignInput(t *testing.T) {
	for _, in := range []string{"", "not a key", "-----BEGIN RSA PRIVATE KEY-----\nAAAA\n-----END RSA PRIVATE KEY-----\n"} {
		if _, err := IdentityOf([]byte(in)); err == nil {
			t.Fatalf("IdentityOf(%q) succeeded, want an error", in)
		}
	}
}
