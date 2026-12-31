package engine

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"sync"
)

// files writes settings and state one at a time, so a file is always whole.
type files struct{ mu sync.Mutex }

// write replaces a file in one step and keeps the version before it as .bak.
func (f *files) write(dir, name string, v any) error {
	if dir == "" {
		return nil
	}
	b, err := json.MarshalIndent(v, "", "  ")
	if err != nil {
		return err
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	path := filepath.Join(dir, name)
	if err := flush(path+".tmp", b); err != nil {
		return err
	}
	if old, err := os.ReadFile(path); err == nil && json.Valid(old) {
		if err := flush(path+".bak.tmp", old); err != nil {
			return err
		}
		if err := os.Rename(path+".bak.tmp", path+".bak"); err != nil {
			return err
		}
	}
	return os.Rename(path+".tmp", path)
}

// flush writes a file and waits until it is on the disk, so a power cut
// cannot leave an empty one behind.
func flush(path string, b []byte) error {
	f, err := os.OpenFile(path, os.O_CREATE|os.O_TRUNC|os.O_WRONLY, 0o600)
	if err != nil {
		return err
	}
	_, err = f.Write(b)
	return errors.Join(err, f.Sync(), f.Close())
}

// load reads a file, or the version before it if the file is damaged. A
// damaged file is set aside, not deleted. The note says what happened.
func load(dir, name string, read func([]byte) error) (note string, err error) {
	path := filepath.Join(dir, name)
	b, err := os.ReadFile(path)
	if errors.Is(err, fs.ErrNotExist) {
		return "", nil
	}
	if err != nil {
		return "", err
	}
	if read(b) == nil {
		return "", nil
	}
	if err := os.Rename(path, path+".damaged"); err != nil {
		return "", err
	}
	if old, err := os.ReadFile(path + ".bak"); err == nil && read(old) == nil {
		return fmt.Sprintf("%s was damaged, so Checkpost uses the version saved before it. Check that your latest changes are still there.", name), flush(path, old)
	}
	_ = read([]byte("{}"))
	return fmt.Sprintf("%s was damaged and there was no earlier version, so Checkpost started with its standard settings. The damaged file is kept as %s.damaged.", name, name), nil
}

// ReadConfig returns the saved settings, or the standard ones.
func ReadConfig(dir string) (Config, string, error) {
	c := DefaultConfig()
	note, err := load(dir, "config.json", func(b []byte) error {
		c = DefaultConfig()
		if err := json.Unmarshal(b, &c); err != nil {
			return err
		}
		if c.AskSeconds < 1 || c.AskSeconds > 24*3600 { // only the dashboard is strict about odd values
			c.AskSeconds = DefaultConfig().AskSeconds
		}
		return nil
	})
	return c, note, err
}

func (c *Config) check() error {
	if c.AskSeconds < 5 || c.AskSeconds > 3600 {
		return fmt.Errorf("the waiting time must be between 5 and 3600 seconds")
	}
	if c.Judge.Seconds < 1 || c.Judge.Seconds > 120 {
		c.Judge.Seconds = 12
	}
	c.RepeatLimit, c.CallLimit = max(0, c.RepeatLimit), max(0, c.CallLimit)
	c.PackageDays = min(max(0, c.PackageDays), 365)
	if c.RepeatLimit == 1 {
		c.RepeatLimit = 2
	}
	for _, r := range c.Rules {
		if r.Action != "allow" && r.Action != "ask" && r.Action != "block" {
			return fmt.Errorf("a rule's action must be allow, ask or block")
		}
	}
	return nil
}

// saveConfig writes the settings as they are now, so two changes at the same
// moment cannot leave the older one on the disk.
func (e *Engine) saveConfig() error {
	e.saving.Lock()
	defer e.saving.Unlock()
	e.mu.Lock()
	c := e.cfg
	e.mu.Unlock()
	return e.files.write(e.dir, "config.json", c)
}
