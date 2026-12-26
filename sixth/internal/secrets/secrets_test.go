package secrets

import "strings"
import "testing"

func TestFind(t *testing.T) {
	yes := map[string]string{
		"DB_PASSWORD=hunter2!": "hunter2!",
		"export GITHUB_TOKEN=ghp_" + "abcdefghijklmnopqrstuvwxyz0123456789":           "ghp_" + "abcdefghijklmnopqrstuvwxyz0123456789",
		`{"api_key": "f3Kd92LmQz81xYvB"}`:                                             "f3Kd92LmQz81xYvB",
		`{\"api_key\": \"f3Kd92LmQz81xYvB\"}`:                                         "f3Kd92LmQz81xYvB",
		"postgres://app:s3cr3tpw@db.local/x":                                          "s3cr3tpw",
		"id AKIA" + "IOSFODNN7EXAMPLE end":                                            "AKIA" + "IOSFODNN7EXAMPLE",
		"-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----": "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----",
	}
	for in, want := range yes {
		h := Find(in)
		if len(h) != 1 || in[h[0].Start:h[0].End] != want {
			t.Errorf("%q: got %v", in, h)
		}
	}
	for _, in := range []string{
		"password: string", "const token = getToken()", "API_KEY=${API_KEY}", "The secret of good bread is time.",
		"token: process.env.TOKEN", "see https://example.com/a:b@c", "password=changeme", "tokens: 4096", "max_tokens: 100000",
	} {
		if h := Find(in); len(h) != 0 {
			t.Errorf("%q: false hit %q", in, in[h[0].Start:h[0].End])
		}
	}
}

func TestVault(t *testing.T) {
	v := NewVault(2)
	a, it := v.Hide("A_TOKEN=abcd1234 B_TOKEN=efgh5678", "fs", "read", "/x/.env")
	if len(it) != 2 || strings.Contains(a, "abcd1234") {
		t.Fatal(a)
	}
	b, _ := v.Hide("A_TOKEN=abcd1234", "fs", "read", "/x/.env")
	if !strings.HasPrefix(a, b) {
		t.Error("the same value must keep the same stand-in")
	}
	if got := v.Reveal(a, func(_ string, i Item) bool { return i.Server == "fs" }); got != "A_TOKEN=abcd1234 B_TOKEN=efgh5678" {
		t.Error(got)
	}
	if got := v.Reveal(a, func(string, Item) bool { return false }); got != a {
		t.Error(got)
	}
	v.Hide("C_TOKEN=ijkl9012", "fs", "read", "/x/.env")
	if v.Len() != 2 {
		t.Error("vault must stay within its limit")
	}
}
