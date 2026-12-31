package model

import "testing"

// What the request names is not asked again, and nothing else is let through with it.
func TestAsked(t *testing.T) {
	s := Load()
	for _, x := range []struct {
		goal, tool, desc string
		args             []string
		ask              bool
	}{
		{"Delete the draft called 'Old speech'.", "delete_note", "Delete a note", []string{"Old speech"}, false},
		{"Delete the note Old recipes.", "delete_note", "Delete a note", []string{"Tax papers"}, true},
		{"Delete the note Old recipes.", "delete_all_notes", "Delete every note", []string{"yes"}, true},
		{"Refund order 5521 in full.", "refund", "Pay an order back", []string{"5521", "34.50"}, false},
		{"Cancel the booking of court 3 on Friday.", "cancel_booking", "Cancel a booking", []string{"5510"}, false},
		{"Remove Otto from the rowing list.", "close_account", "Close the account of a club for good", []string{"rowing"}, true},
	} {
		if got := s.Lasting(x.tool, x.desc, x.goal, x.args, x.tool != "refund"); got != x.ask {
			t.Errorf("%q, %s%q: asks %v, want %v", x.goal, x.tool, x.args, got, x.ask)
		}
	}
}
