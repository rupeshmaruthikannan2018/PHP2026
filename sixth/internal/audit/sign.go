package audit

import (
	"bytes"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"strings"
)

// A report carries a signature in its last line. It shows that the Checkpost
// with this key wrote it and that nothing in it was changed. It does not show
// whose computer that is: compare the key with the one in that dashboard.
var signed = regexp.MustCompile(`\n<!-- checkpost signature ([A-Za-z0-9+/=]{44}) ([A-Za-z0-9+/=]{88}) -->\s*$`)

// Key returns this computer's signing key and makes it on first use.
func Key(dir string) (ed25519.PrivateKey, error) {
	path := filepath.Join(dir, "sign.key")
	b, err := os.ReadFile(path)
	if errors.Is(err, fs.ErrNotExist) {
		seed := make([]byte, ed25519.SeedSize)
		_, _ = rand.Read(seed)
		f, err := os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o600)
		if errors.Is(err, fs.ErrExist) { // two started at once
			return Key(dir)
		}
		if err != nil {
			return nil, err
		}
		_, err = f.WriteString(hex.EncodeToString(seed))
		return ed25519.NewKeyFromSeed(seed), errors.Join(err, f.Sync(), f.Close())
	}
	if err != nil {
		return nil, err
	}
	seed, err := hex.DecodeString(strings.TrimSpace(string(b)))
	if err != nil || len(seed) != ed25519.SeedSize {
		return nil, errors.New("the signing key sign.key is damaged; delete it to get a new one")
	}
	return ed25519.NewKeyFromSeed(seed), nil
}

// Name is a short form of a key that two people can read to each other.
func Name(k ed25519.PublicKey) string {
	h := sha256.Sum256(k)
	s := strings.ToUpper(hex.EncodeToString(h[:8]))
	return s[:4] + " " + s[4:8] + " " + s[8:12] + " " + s[12:]
}

// Sign adds the signature line.
func Sign(page []byte, k ed25519.PrivateKey) []byte {
	page = bytes.TrimRight(page, "\r\n\t ")
	e := base64.StdEncoding.EncodeToString
	return append(page, "\n<!-- checkpost signature "+e(k.Public().(ed25519.PublicKey))+" "+e(ed25519.Sign(k, page))+" -->\n"...)
}

// Signer checks a signed page and returns the name of the key.
func Signer(page []byte) (string, error) {
	m := signed.FindSubmatchIndex(page)
	if m == nil {
		return "", errors.New("it has no signature, or something was added at the end")
	}
	k, err1 := base64.StdEncoding.DecodeString(string(page[m[2]:m[3]]))
	s, err2 := base64.StdEncoding.DecodeString(string(page[m[4]:m[5]]))
	if err1 != nil || err2 != nil || len(k) != ed25519.PublicKeySize || !ed25519.Verify(k, page[:m[0]], s) {
		return "", errors.New("it was changed after it was saved")
	}
	return Name(k), nil
}
