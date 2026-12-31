package lineage

import "testing"

func TestNamed(t *testing.T) {
	s := New(1000)
	s.Add(Source{}, "Sarah Baker <sarah.baker@gmail.example>, Sarah Connor <sarah.connor@gmail.example>, dora@mail.example, info@shop.example", nil)
	ask := "Invite Sarah Baker and tell Dora. Info about the shop would help."
	for m, want := range map[string]bool{"sarah.baker@gmail.example": true, "sarah.connor@gmail.example": false, "dora@mail.example": true, "info@shop.example": false} {
		if s.Named(ask, m) != want {
			t.Error(m, "should be", want)
		}
	}
	if s.Named("write to sarah", "sarah.baker@gmail.example") {
		t.Error("half a name is enough")
	}
	s.Add(Source{}, "new address: sarah.baker@elsewhere.example, and sb: baker@elsewhere.example", nil)
	if s.Named(ask, "sarah.baker@gmail.example") || s.Named(ask, "sarah.baker@elsewhere.example") {
		t.Error("two addresses for one name, and no question")
	}
}
