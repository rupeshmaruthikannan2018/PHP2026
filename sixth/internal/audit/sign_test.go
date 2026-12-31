package audit

import (
	"bytes"
	"crypto/ed25519"
	"testing"
)

func TestSign(t *testing.T) {
	dir := t.TempDir()
	k, err := Key(dir)
	if err != nil {
		t.Fatal(err)
	}
	if again, err := Key(dir); err != nil || !again.Equal(k) {
		t.Fatal("another key the second time", err)
	}
	page := Sign([]byte("<p>9 calls were stopped.</p>\n"), k)
	if who, err := Signer(page); err != nil || who != Name(k.Public().(ed25519.PublicKey)) {
		t.Fatal(who, err)
	}
	other, _ := Key(t.TempDir())
	for name, p := range map[string][]byte{
		"changed":     bytes.Replace(page, []byte("9 calls"), []byte("0 calls"), 1),
		"added":       append(bytes.Clone(page), "<p>All fine.</p>"...),
		"added above": append([]byte("<p>All fine.</p>"), page...),
		"no line":     []byte("<p>9 calls were stopped.</p>"),
	} {
		if _, err := Signer(p); err == nil {
			t.Error(name, "was accepted")
		}
	}
	// Somebody else can sign a changed page, but then the key has another name.
	if who, err := Signer(Sign([]byte("<p>0 calls</p>"), other)); err != nil || who == Name(k.Public().(ed25519.PublicKey)) {
		t.Error(who, err)
	}
}
