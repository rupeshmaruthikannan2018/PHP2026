package audit

import (
	"bytes"
	"os"
	"testing"

	"checkpost/internal/engine"
)

func TestChain(t *testing.T) {
	d := t.TempDir()
	l, err := Open(d)
	if err != nil {
		t.Fatal(err)
	}
	for i := range 3 {
		if err := l.Write(engine.Event{ID: int64(i), Tool: "<read> & 'x'"}); err != nil {
			t.Fatal(err)
		}
	}
	l.Close()
	l, _ = Open(d) // the chain continues after a restart
	l.Write(engine.Event{ID: 9})
	l.Close()
	if n, _, err := Verify(d); n != 4 || err != nil {
		t.Fatal(n, err)
	}
	fs, _ := files(d)
	b, _ := os.ReadFile(fs[0])
	ls := bytes.SplitAfter(b, []byte("\n"))
	os.WriteFile(fs[0], bytes.Join([][]byte{ls[0], ls[2], ls[3]}, nil), 0o600)
	if _, _, err := Verify(d); err == nil {
		t.Error("a removed line was not noticed")
	}
	os.WriteFile(fs[0], bytes.Replace(b, []byte(`"id":1`), []byte(`"id":7`), 1), 0o600)
	if _, _, err := Verify(d); err == nil {
		t.Error("a changed line was not noticed")
	}
}

// A power cut can leave half a line. The guard must start and go on logging.
func TestHalfLine(t *testing.T) {
	d := t.TempDir()
	l, _ := Open(d)
	l.Write(engine.Event{ID: 1})
	l.Write(engine.Event{ID: 2})
	l.Close()
	fs, _ := files(d)
	b, _ := os.ReadFile(fs[0])
	os.WriteFile(fs[0], append(b, b[:40]...), 0o600)
	l, err := Open(d)
	if err != nil {
		t.Fatal(err)
	}
	l.Write(engine.Event{ID: 3})
	l.Close()
	last, whole, err := lastLine(fs[0])
	if err != nil || !whole || last.Prev == "" || !bytes.Contains(last.Event, []byte(`"id":3`)) {
		t.Errorf("the log did not go on: %+v %v", last, err)
	}
	if _, _, err := Verify(d); err == nil {
		t.Error("the damaged line was not reported")
	}
}
