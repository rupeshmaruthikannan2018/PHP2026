// Package audit keeps the log. Every line carries the hash of the line before
// it, so a line that is changed or removed later is noticed.
package audit

import (
	"bufio"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"time"

	"checkpost/internal/engine"
)

type line struct {
	Prev  string          `json:"prev"`
	Hash  string          `json:"hash"`
	Event json.RawMessage `json:"event"`
}

// Log appends to one file per day and removes files older than keep.
type Log struct {
	mu   sync.Mutex
	dir  string
	keep time.Duration
	day  string
	f    *os.File
	prev string
}

func Open(dir string) (*Log, error) {
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, err
	}
	l := &Log{dir: dir}
	fs, err := files(dir)
	if err != nil {
		return nil, err
	}
	// The newest line that can be read is continued. A line cut short by a
	// power cut must not stop the guard; Verify still reports it.
	for i := len(fs) - 1; i >= 0 && l.prev == ""; i-- {
		last, whole, err := lastLine(fs[i])
		if err != nil {
			return nil, err
		}
		l.prev = last.Hash
		if !whole {
			if err := endLine(fs[i]); err != nil {
				return nil, err
			}
		}
	}
	return l, nil
}

// Keep sets how long files stay; zero keeps them for good.
func (l *Log) Keep(d time.Duration) { l.mu.Lock(); l.keep = d; l.mu.Unlock() }

// endLine closes an unfinished last line, so the next one starts on its own.
func endLine(path string) error {
	f, err := os.OpenFile(path, os.O_APPEND|os.O_WRONLY, 0o600)
	if err != nil {
		return err
	}
	_, err = f.WriteString("\n")
	return errors.Join(err, f.Close())
}

func files(dir string) ([]string, error) {
	fs, err := filepath.Glob(filepath.Join(dir, "20??-??-??.jsonl"))
	sort.Strings(fs)
	return fs, err
}

func sum(prev string, ev []byte) string {
	h := sha256.New()
	io.WriteString(h, prev)
	h.Write(ev)
	return hex.EncodeToString(h.Sum(nil))
}

// Write adds an event.
func (l *Log) Write(e engine.Event) error {
	b, err := json.Marshal(e)
	if err != nil {
		return err
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	if d := time.Now().Format("2006-01-02"); d != l.day {
		if l.f != nil {
			l.f.Close()
		}
		if l.f, err = os.OpenFile(filepath.Join(l.dir, d+".jsonl"), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600); err != nil {
			return err
		}
		l.day = d
		l.clean()
	}
	n := line{Prev: l.prev, Hash: sum(l.prev, b), Event: b}
	out, err := json.Marshal(n)
	if err != nil {
		return err
	}
	if _, err := l.f.Write(append(out, '\n')); err != nil {
		return err
	}
	l.prev = n.Hash
	return nil
}

func (l *Log) clean() {
	if l.keep <= 0 {
		return
	}
	fs, _ := files(l.dir)
	old := time.Now().Add(-l.keep).Format("2006-01-02")
	for _, f := range fs {
		if strings.TrimSuffix(filepath.Base(f), ".jsonl") < old {
			os.Remove(f)
		}
	}
}

func (l *Log) Close() error {
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.f == nil {
		return nil
	}
	l.day = ""
	return l.f.Close()
}

func each(path string, f func(n int, l line) error) error {
	r, err := os.Open(path)
	if err != nil {
		return err
	}
	defer r.Close()
	br := bufio.NewReader(r)
	for n := 1; ; n++ {
		b, err := br.ReadBytes('\n')
		if len(b) > 0 {
			var l line
			if e := json.Unmarshal(b, &l); e != nil {
				return fmt.Errorf("%s line %d cannot be read", filepath.Base(path), n)
			}
			if e := f(n, l); e != nil {
				return e
			}
		}
		if errors.Is(err, io.EOF) {
			return nil
		}
		if err != nil {
			return err
		}
	}
}

// lastLine returns the last line that can be read, and whether the file ends
// with a finished line.
func lastLine(path string) (last line, whole bool, err error) {
	r, err := os.Open(path)
	if err != nil {
		return last, false, err
	}
	defer r.Close()
	whole = true
	for br := bufio.NewReader(r); ; {
		b, err := br.ReadBytes('\n')
		var l line
		if len(b) > 0 {
			whole = b[len(b)-1] == '\n'
			if json.Unmarshal(b, &l) == nil && l.Hash != "" {
				last = l
			}
		}
		if errors.Is(err, io.EOF) {
			return last, whole, nil
		}
		if err != nil {
			return last, whole, err
		}
	}
}

// Verify checks the whole chain and returns the number of lines and the last
// hash. Anyone who keeps that hash elsewhere can also notice a rewritten log.
func Verify(dir string) (int, string, error) {
	fs, err := files(dir)
	if err != nil {
		return 0, "", err
	}
	total, prev := 0, ""
	for i, f := range fs {
		err := each(f, func(n int, l line) error {
			if i == 0 && n == 1 {
				prev = l.Prev // older files may have been removed by age
			}
			if l.Prev != prev || sum(l.Prev, l.Event) != l.Hash {
				return fmt.Errorf("%s line %d was changed, or a line before it is missing", filepath.Base(f), n)
			}
			prev = l.Hash
			total++
			return nil
		})
		if err != nil {
			return total, prev, err
		}
	}
	return total, prev, nil
}

// Since hands every event after a moment to f, oldest first. Lines that cannot
// be read are skipped; Verify is there to report them.
func Since(dir string, from time.Time, f func(engine.Event)) error {
	fs, err := files(dir)
	if err != nil {
		return err
	}
	for _, p := range fs {
		if strings.TrimSuffix(filepath.Base(p), ".jsonl") < from.Format("2006-01-02") {
			continue
		}
		r, err := os.Open(p)
		if err != nil {
			return err
		}
		br := bufio.NewReader(r)
		for {
			b, err := br.ReadBytes('\n')
			var l line
			var e engine.Event
			if json.Unmarshal(b, &l) == nil && json.Unmarshal(l.Event, &e) == nil && !e.At.Before(from) {
				f(e)
			}
			if err != nil {
				break
			}
		}
		r.Close()
	}
	return nil
}
