// Package proxy wraps a local MCP server that talks over stdin and stdout.
package proxy

import (
	"bufio"
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"os/signal"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"

	"checkpost/internal/engine"
	"checkpost/internal/fence"
	"checkpost/internal/install"
	"checkpost/internal/secrets"
	"checkpost/internal/server"
)

// Options describe one wrapped server.
type Options struct {
	Name, Client string
	Command      []string
	Find         func() (server.Info, error) // finds the background process, starting it if needed
}

type link struct {
	o    Options
	mu   sync.Mutex
	in   server.Info
	conn string
	http *http.Client

	print string       // fingerprint of the server's program
	fence fence.Policy // what it must be kept away from

	packages bool // look at the package before the start
	days     int  // how long new versions wait

	up  bool              // the server runs already
	env map[string]string // what the app's settings give this server
	no  string            // why it may not start
}

func (l *link) open() error {
	in, err := l.o.Find()
	if err != nil {
		return err
	}
	var v struct {
		Conn     string
		Fence    fence.Policy
		Packages bool
		Days     int
		No       string
	}
	names := []string{}
	for k, v := range l.env {
		if len(secrets.Find(k+"="+v)) == 0 { // a new key is no news
			k += "=" + v
		}
		names = append(names, k)
	}
	// Servers started by the same app share its process id, so what one server
	// returned can be held against a call to another.
	err = server.Call(in, "POST", "/shim/open", map[string]any{"agent": l.agent(), "client": l.o.Client, "server": l.o.Name, "program": l.print, "command": l.o.Command, "env": names, "start": !l.up}, &v)
	l.in, l.conn, l.fence, l.packages, l.days, l.no = in, v.Conn, v.Fence, v.Packages, v.Days, v.No
	return err
}

// given returns the variables that the app's settings name for this server.
func given(o Options) map[string]string {
	home, _ := os.UserHomeDir()
	dir, _ := os.Getwd()
	for _, t := range install.Targets(home, dir) {
		if t.Client != o.Client {
			continue
		}
		for _, s := range install.Commands(t) {
			if s.Server == o.Name && slices.Equal(s.Command, o.Command) {
				return s.Env
			}
		}
	}
	return nil
}

func (l *link) agent() string {
	window := os.Getenv("CHECKPOST_SESSION") // set where one app holds several separate conversations
	if window == "" {
		window = strconv.Itoa(os.Getppid())
	}
	return l.o.Client + "/" + window
}

// ask sends one message to the background process. If that process was
// restarted, it connects again once.
func (l *link) ask(side string, msg []byte) (engine.Out, error) {
	var out engine.Out
	for try := 0; ; try++ {
		l.mu.Lock()
		in, conn := l.in, l.conn
		l.mu.Unlock()
		req, err := http.NewRequest("POST", fmt.Sprintf("http://127.0.0.1:%d/shim/%s", in.Port, side), bytes.NewReader(msg))
		if err != nil {
			return out, err
		}
		req.Header.Set("X-Checkpost-Token", in.Token)
		req.Header.Set("X-Conn", conn)
		res, err := l.http.Do(req)
		if err == nil && res.StatusCode == 200 {
			err = json.NewDecoder(res.Body).Decode(&out)
			res.Body.Close()
			return out, err
		}
		if err == nil {
			res.Body.Close()
			err = fmt.Errorf("status %d", res.StatusCode)
			if res.StatusCode == http.StatusRequestEntityTooLarge {
				return out, errors.New("the message is too large")
			}
		}
		if try == 1 {
			return out, err
		}
		l.mu.Lock()
		if l.conn == conn {
			err = l.open()
		}
		l.mu.Unlock()
		if err != nil {
			return out, err
		}
	}
}

// Run starts the server and passes messages through until one side ends. The
// return value is the server's exit code.
func Run(o Options, stdin io.Reader, stdout, stderr io.Writer) (int, error) {
	l := &link{o: o, http: &http.Client{Transport: &http.Transport{Proxy: nil, MaxIdleConnsPerHost: 64}}, print: fingerprint(o.Command), env: given(o)}
	if err := l.open(); err != nil {
		return 1, fmt.Errorf("the background process could not be reached, so nothing was started: %w", err)
	}
	if l.no != "" {
		return 1, fmt.Errorf("%s was not started: %s", o.Name, l.no)
	}
	l.up = true
	extra, later, err := l.vet()
	if err != nil {
		return 1, fmt.Errorf("%s was not started: %w", o.Name, err)
	}
	environ := append(os.Environ(), extra...)
	cmd := exec.Command(o.Command[0], o.Command[1:]...)
	cmd.Env = environ
	if l.fence.Box {
		b, err := box(fence.Engine(), l.fence, o.Command, l.env, extra)
		if err != nil {
			return 1, fmt.Errorf("%s was not started: %w", o.Name, err)
		}
		cmd = exec.Command(b.cmd[0], b.cmd[1:]...)
		defer b.end()
		later = nil // what it fetches stays in the container
	} else if l.fence.On() {
		self, err := os.Executable()
		if err != nil {
			return 1, err
		}
		in, env, err := fence.Wrap(self, l.fence, o.Command)
		if err != nil {
			return 1, fmt.Errorf("%s was not started: %w", o.Name, err)
		}
		cmd = exec.Command(in[0], in[1:]...)
		cmd.Env = append(environ, env)
	}
	cmd.Stderr = stderr
	group(cmd)
	in, err := cmd.StdinPipe()
	if err != nil {
		return 1, err
	}
	out, err := cmd.StdoutPipe()
	if err != nil {
		return 1, err
	}
	if err := cmd.Start(); err != nil {
		return 1, fmt.Errorf("%s could not be started: %w", o.Command[0], err)
	}
	sig := make(chan os.Signal, 1)
	signal.Notify(sig, stopSignals...)
	defer signal.Stop(sig)
	go func() {
		for s := range sig {
			if cmd.Process.Signal(s) != nil {
				_ = cmd.Process.Kill()
			}
		}
	}()

	if later != nil {
		go func() {
			if later() {
				end(cmd)
			}
		}()
	}

	toServer, toClient := &lines{w: in}, &lines{w: stdout}
	var waiting sync.WaitGroup

	handle := func(side string, msg []byte) {
		same, back := toServer, toClient
		if side == "server" {
			same, back = toClient, toServer
		}
		r, err := l.ask(side, msg)
		if err != nil {
			// Without the guard nothing passes. Requests get an answer so the app
			// does not hang.
			if side == "client" {
				if e := unavailable(msg); e != nil {
					toClient.write(e)
				}
			}
			fmt.Fprintf(stderr, "checkpost: a message was held back: %v\n", err)
			return
		}
		if r.Forward != nil {
			same.write(r.Forward)
		}
		if r.Reply != nil {
			back.write(r.Reply)
		}
	}
	pump := func(side string, r io.Reader) {
		br := bufio.NewReaderSize(r, 64<<10)
		for {
			b, err := br.ReadBytes('\n')
			if b = bytes.TrimSpace(b); len(b) > 0 {
				if mayWait(side, b) { // others keep flowing while a person decides
					waiting.Add(1)
					go func() { defer waiting.Done(); handle(side, b) }()
				} else {
					handle(side, b)
				}
			}
			if err != nil {
				return
			}
		}
	}
	go func() {
		pump("client", stdin)
		finished := make(chan struct{})
		go func() { waiting.Wait(); close(finished) }()
		select {
		case <-finished:
		case <-time.After(5 * time.Second): // the app is gone; nobody is left to answer to
		}
		in.Close()
		time.Sleep(5 * time.Second)
		_ = cmd.Process.Kill()
	}()
	pump("server", out)
	err = cmd.Wait()
	_ = server.Call(l.in, "POST", "/shim/close", nil, nil)
	var x *exec.ExitError
	if errors.As(err, &x) {
		return max(x.ExitCode(), 1), nil
	}
	return 0, nil
}

type lines struct {
	mu sync.Mutex
	w  io.Writer
}

func (l *lines) write(b []byte) {
	l.mu.Lock()
	defer l.mu.Unlock()
	_, _ = l.w.Write(append(b, '\n'))
}

// mayWait tells which messages can lead to a question for the person.
func mayWait(side string, b []byte) bool {
	if b[0] == '[' {
		return true
	}
	var m struct {
		ID     json.RawMessage `json:"id"`
		Method string          `json:"method"`
	}
	_ = json.Unmarshal(b, &m)
	if side == "server" {
		return m.Method != "" && m.ID != nil || bytes.Contains(b, []byte(`"inputRequests"`))
	}
	return strings.HasPrefix(m.Method, "tools/call") || strings.HasPrefix(m.Method, "resources/") || strings.HasPrefix(m.Method, "prompts/get") || m.Method == "completion/complete"
}

func unavailable(b []byte) []byte {
	var m struct {
		ID     json.RawMessage `json:"id"`
		Method string          `json:"method"`
	}
	if json.Unmarshal(b, &m) != nil || m.ID == nil || m.Method == "" {
		return nil
	}
	e, _ := json.Marshal(map[string]any{"jsonrpc": "2.0", "id": m.ID, "error": map[string]any{"code": -32000, "message": "Checkpost is not running, so this was not passed on."}})
	return e
}
