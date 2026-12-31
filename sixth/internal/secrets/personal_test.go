package secrets

import (
	"fmt"
	"math/rand"
	"testing"
)

func kinds(s string) (out []string) {
	for _, h := range Personal(s) {
		out = append(out, h.Kind+"="+s[h.Start:h.End])
	}
	return
}

func TestPersonal(t *testing.T) {
	// Public test numbers of the card networks, the IBAN registry and UIDAI.
	for in, want := range map[string]string{
		"card 4242 4242 4242 4242, exp 12/29":         "[payment card number=4242 4242 4242 4242]",
		"card 5555-5555-5555-4444":                    "[payment card number=5555-5555-5555-4444]",
		"card 4444 4444 4444 4444":                    "[]",
		"pay with 4012888888881881 please":            "[payment card number=4012888888881881]",
		"amex 378282246310005.":                       "[payment card number=378282246310005]",
		"IBAN DE89 3704 0044 0532 0130 00 BIC":        "[bank account number=DE89 3704 0044 0532 0130 00]",
		"GB29NWBK60161331926819":                      "[bank account number=GB29NWBK60161331926819]",
		"GB29NWBK60161331926818":                      "[]",
		"Aadhaar: 999941057058":                       "[Aadhaar number=999941057058]",
		"id 9999 4105 7058 of the resident":           "[Aadhaar number=9999 4105 7058]",
		"order 999941057058":                          "[]",
		"Aadhaar 9999 4105 7059":                      "[]",
		"PAN ABCPE1234F":                              "[PAN=ABCPE1234F]",
		"build ABCDE1234F":                            "[]",
		"SSN 219-09-9999":                             "[social security number=219-09-9999]",
		"call 000-12-3456":                            "[]",
		"id 4242-4242-4242-4242-aa":                   "[]",
		"https://x.example/?c=4012888888881881&z=1":   "[payment card number=4012888888881881]",
		"time 1766650000000, trace 1766650000000123":  "[]",
		"commit 4b825dc642cb6eb9a060e54bf8d69288fbee": "[]",
	} {
		if got := fmt.Sprint(kinds(in)); got != want {
			t.Errorf("%q: %s, want %s", in, got, want)
		}
	}
	// Ordinary ids and times must almost never look like one.
	r, n := rand.New(rand.NewSource(1)), 0
	for range 20000 {
		n += len(Personal(fmt.Sprintf("id %d at %d for %012d, v%d.%d", r.Int63n(1e17), 1700000000000+r.Int63n(1e11), r.Int63n(1e12), r.Intn(99), r.Int63n(1e13))))
	}
	if n > 300 { // sixteen digits that start like a card pass one time in ten
		t.Errorf("%d of 20000 ordinary lines hit", n)
	}
	t.Log(n)
}
