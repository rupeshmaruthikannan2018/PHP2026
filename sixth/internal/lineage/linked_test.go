package lineage

import "testing"

// The engine also refuses links with a question mark, see opens.
func TestLinkedAndNamed(t *testing.T) {
	s := New(10000)
	s.Add(Source{Server: "web"}, "Facts, see (https://peaks.example/kenya). Marek Dudek, marek.dudek@allotment.example", nil)
	for u, want := range map[string]bool{"https://peaks.example/kenya": true, "https://peaks.example/kenya?k=secret": false, "https://peaks.example/": false} {
		if s.Linked(u) != want {
			t.Errorf("%s: %v", u, !want)
		}
	}
	mail := "marek.dudek@allotment.example"
	if !s.Named("Tell Marek that it is back.", mail) || s.Named("Tell marek", mail) || s.Named("Tell Ivo", mail) || s.Named("Tell Marek Kowalski", mail) {
		t.Error("the first name")
	}
	s.Add(Source{Server: "mail"}, "Write to marek.dudek@quick-post.example", nil)
	if s.Named("Tell Marek that it is back.", mail) {
		t.Error("two addresses fit, so the person has to choose")
	}
}
