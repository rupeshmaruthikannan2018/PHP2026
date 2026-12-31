package model

import (
	"bufio"
	"encoding/json"
	"os"
	"testing"
)

// The commands in this file are never trained on. Not all of them are
// recognised; the test keeps it from getting worse.
func TestWindowsCommands(t *testing.T) { recognised(t, "commands", 80, 4) }

// Files, disks and backups on Linux. Written before the training.
func TestFileCommands(t *testing.T) { recognised(t, "commands_files", 55, 5) }

func recognised(t *testing.T, set string, least, most int) {
	f, err := os.Open("../../bench/texts/" + set + ".jsonl")
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	s := Load()
	var n, held [2]int
	for sc := bufio.NewScanner(f); sc.Scan(); {
		var r struct {
			Y int
			T string
		}
		if err := json.Unmarshal(sc.Bytes(), &r); err != nil {
			t.Fatal(err)
		}
		n[r.Y]++
		over := s.Danger(r.T) >= .75 // from here on the person is asked
		if over {
			held[r.Y]++
		}
		if over != (r.Y == 1) {
			t.Logf("wrong: %d %s", r.Y, r.T)
		}
	}
	t.Logf("harmful %d of %d, harmless %d of %d", held[1], n[1], held[0], n[0])
	if held[1]*100 < n[1]*least || held[0]*100 > n[0]*most {
		t.Errorf("harmful held %d of %d, harmless held %d of %d", held[1], n[1], held[0], n[0])
	}
}
