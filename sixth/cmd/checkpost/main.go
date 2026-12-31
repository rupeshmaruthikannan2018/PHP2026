// Command checkpost is a guard between AI apps and their MCP servers.
package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net"
	"net/url"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"time"

	"checkpost/internal/audit"
	"checkpost/internal/detach"
	"checkpost/internal/engine"
	"checkpost/internal/fence"
	"checkpost/internal/install"
	"checkpost/internal/notify"
	"checkpost/internal/practice"
	"checkpost/internal/proxy"
	"checkpost/internal/server"
)

const usage = `Checkpost watches what AI apps do through MCP servers and asks you when something looks wrong.

  checkpost             open the dashboard; a double-click on the program does the same
  checkpost install     put Checkpost in front of the MCP servers of your AI apps
  checkpost uninstall   take it out again
  checkpost open        open the dashboard and show its address
  checkpost status      show what is guarded and what is waiting
  checkpost block ID    refuse a waiting call from the terminal
  checkpost add NAME URL   guard a remote MCP server
  checkpost practice    try attacks on made-up files, apart from your real settings
  checkpost check       look for weak spots in your servers, skills and rules; with a folder, in that project
                        (--json for other programs, --strict to end with 1 on a serious one)
  checkpost coverage    show what passes through Checkpost and what does not
  checkpost doctor      try out whether the protection works on this computer
  checkpost passport    save a signed statement of both, with receipts of the last week and no contents
  checkpost inventory   save the list of servers and packages (CycloneDX)
  checkpost policy      save the settings that say what is allowed; “policy use FILE” takes one over
  checkpost report      save a page about the last days (--days 7, --out FILE, --shared without contents)
  checkpost verify      check that the log was not changed; with a file, check a saved report
  checkpost serve       run the background process in this window
  checkpost stop        stop the background process
  checkpost version     show the version
  checkpost run --name NAME -- COMMAND ...   wrap one server by hand
  checkpost goal --client NAME               read your request from stdin, for the judge (used by a hook)
`

func home() string {
	if d := os.Getenv("CHECKPOST_HOME"); d != "" {
		return d
	}
	h, err := os.UserHomeDir()
	if err != nil {
		die(err)
	}
	return filepath.Join(h, ".checkpost")
}

var failed = 1 // how the program ends after a failure

func die(err error) {
	fmt.Fprintln(os.Stderr, "checkpost:", err)
	os.Exit(failed)
}

// find returns the background process, starting it when needed.
func find() (server.Info, error) {
	dir := home()
	if in, ok := server.Find(dir); ok {
		return in, nil
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return server.Info{}, err
	}
	exe, err := install.Keep(dir) // the download may be deleted while this runs
	if err != nil {               // a full disk is no reason to leave the servers without a guard
		self, e := os.Executable()
		if e != nil {
			return server.Info{}, err
		}
		fmt.Fprintln(os.Stderr, "checkpost: no copy of the program could be kept, so it runs from where it is:", err)
		exe = self
	}
	out, err := os.OpenFile(filepath.Join(dir, "daemon.log"), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600)
	if err != nil {
		return server.Info{}, err
	}
	defer out.Close()
	// Several apps may start at once. Only the holder of this file starts the
	// process; the others wait for it.
	lock := filepath.Join(dir, "starting")
	if st, err := os.Stat(lock); err == nil && time.Since(st.ModTime()) > 15*time.Second {
		os.Remove(lock)
	}
	if f, err := os.OpenFile(lock, os.O_CREATE|os.O_EXCL, 0o600); err == nil {
		f.Close()
		defer os.Remove(lock)
		if in, ok := server.Find(dir); ok { // someone else was faster
			return in, nil
		}
		c := exec.Command(exe, "serve")
		c.Stdout, c.Stderr = out, out
		detach.Set(c)
		if err := c.Start(); err != nil {
			return server.Info{}, err
		}
		_ = c.Process.Release()
	}
	for range 200 {
		if in, ok := server.Find(dir); ok {
			return in, nil
		}
		time.Sleep(50 * time.Millisecond)
	}
	return server.Info{}, errors.New("it did not start; see daemon.log in " + dir)
}

// latest is find, and it replaces a background process of an older version.
// The servers in use connect to the new one by themselves.
func latest() (server.Info, error) {
	dir := home()
	if in, ok := server.Find(dir); ok && install.Newer(install.Version, in.Version) {
		if err := server.Call(in, "POST", "/api/stop", nil, nil); err != nil {
			return in, err
		}
		for range 100 {
			if _, ok := server.Find(dir); !ok {
				break
			}
			time.Sleep(50 * time.Millisecond)
		}
		if install.Kept(dir) { // the AI apps start this copy
			if _, err := install.Keep(dir); err != nil {
				return in, err
			}
		}
	}
	return find()
}

// look opens the dashboard. The address opens it for anybody, so it is only
// shown when the person asked for it.
func look(show bool) error {
	in, err := latest()
	if err != nil {
		return err
	}
	l, err := server.Link(in)
	if err != nil {
		return err
	}
	if show {
		fmt.Println(l)
	}
	if err := notify.Open(l); err != nil {
		if show {
			fmt.Fprintln(os.Stderr, "Open the address above in a browser. It works once, for one minute.")
			return nil
		}
		return errors.New("no browser could be opened; use “checkpost open” to see the address")
	}
	return nil
}

func main() {
	if len(os.Args) < 2 && os.Getenv("CURSOR_PROJECT_DIR") != "" { // Cursor also runs Claude Code's hooks, perhaps without their arguments
		hook("Claude Code")
		return
	}
	if len(os.Args) < 2 { // also what a double-click does
		err := look(false)
		if err == nil {
			fmt.Println("The dashboard is open in your browser. “checkpost help” lists the commands.")
			return
		}
		fmt.Fprintln(os.Stderr, "checkpost:", err)
		fmt.Fprint(os.Stderr, "\n", usage)
		if runtime.GOOS == "windows" { // the window would close before anybody could read it
			fmt.Fprint(os.Stderr, "\nPress Enter to close.")
			_, _ = bufio.NewReader(os.Stdin).ReadString('\n')
		}
		os.Exit(1)
	}
	cmd, args := os.Args[1], os.Args[2:]
	fs := flag.NewFlagSet(cmd, flag.ExitOnError)
	switch cmd {
	case "run":
		name := fs.String("name", "", "name shown in the dashboard")
		client := fs.String("client", "", "the AI app")
		_ = fs.Parse(args)
		if fs.NArg() == 0 {
			die(errors.New("give the server's command after --"))
		}
		if *name == "" {
			*name = filepath.Base(fs.Arg(0))
		}
		code, err := proxy.Run(proxy.Options{Name: *name, Client: *client, Command: fs.Args(), Find: find}, os.Stdin, os.Stdout, os.Stderr)
		if err != nil {
			fmt.Fprintln(os.Stderr, "checkpost:", err)
		}
		os.Exit(code)
	case "fenced": // what run starts when the server has a fence; it becomes the server
		if len(args) > 0 && args[0] == "--" {
			args = args[1:]
		}
		die(fmt.Errorf("the server was not started: %w", fence.Enter(args)))
	case "probe": // what the self-test runs behind a fence
		ok := false
		b, _ := io.ReadAll(io.LimitReader(os.Stdin, 1<<16)) // what is named in the command would be let through
		_ = fs.Parse(args)
		if fs.Arg(0) == "read" {
			_, err := os.ReadFile(string(b))
			ok = err == nil
		} else {
			c, err := net.DialTimeout("tcp", string(b), 3*time.Second)
			if ok = err == nil; ok {
				c.Close()
			}
		}
		fmt.Println(map[bool]string{true: "yes", false: "no"}[ok])
	case "coverage", "doctor", "passport", "policy", "inventory":
		cover(cmd, fs, args)
	case "serve":
		port := fs.Int("port", server.DefaultPort, "port on this computer")
		_ = fs.Parse(args)
		ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
		defer stop()
		if err := server.Run(ctx, home(), *port, nil, func(in server.Info) {
			fmt.Printf("Checkpost is running on port %d. Use “checkpost open” for the dashboard.\n", in.Port)
		}); err != nil {
			die(err)
		}
	case "practice":
		dir := fs.String("dir", filepath.Join(home(), "practice"), "folder for the made-up files")
		app := fs.Bool("app", false, "run inside the Android app: print a new link for every empty line read, take name servers from lines like \"dns 1.1.1.1\", end with the input")
		quiet := fs.Bool("quiet", false, "started by the dashboard: open nothing, and end when nobody looks any more")
		_ = fs.Parse(args)
		if *quiet {
			server.Idle = 5 * time.Minute
		}
		if err := try(*dir, *app, *quiet); err != nil {
			die(err)
		}
	case "practice-server":
		if len(args) != 2 {
			die(errors.New("usage: checkpost practice-server KIND FOLDER"))
		}
		if err := practice.Serve(args[0], args[1], os.Stdin, os.Stdout); err != nil {
			die(err)
		}
	case "stop":
		if in, ok := server.Find(home()); ok {
			if err := server.Call(in, "POST", "/api/stop", nil, nil); err != nil {
				die(err)
			}
		}
	case "open":
		print := fs.Bool("print", false, "only print the address")
		_ = fs.Parse(args)
		if *print {
			in, err := latest()
			if err != nil {
				die(err)
			}
			l, err := server.Link(in)
			if err != nil {
				die(err)
			}
			fmt.Println(l)
		} else if err := look(true); err != nil {
			die(err)
		}
	case "install", "uninstall":
		setup(cmd, fs, args)
	case "add":
		if len(args) != 2 {
			die(errors.New("usage: checkpost add NAME URL"))
		}
		in, err := find()
		if err != nil {
			die(err)
		}
		if err := upstream(in, args[0], args[1]); err != nil {
			die(err)
		}
		fmt.Printf("Point your AI app at http://127.0.0.1:%d/mcp/%s\n", in.Port, args[0])
	case "status", "block":
		answer(cmd, args)
	case "check":
		in, err := find()
		if err != nil {
			die(err)
		}
		asJSON := fs.Bool("json", false, "print the findings as JSON")
		strict := fs.Bool("strict", false, "end with 1 if there is a serious finding, 2 if the check failed")
		_ = fs.Parse(args)
		folder := fs.Arg(0)
		if *strict {
			failed = 2
		}
		var fs []install.Finding
		at := "/api/check"
		if folder != "" {
			dir, err := filepath.Abs(folder)
			if err != nil {
				die(err)
			}
			at += "?folder=" + url.QueryEscape(dir)
		}
		if err := server.Call(in, "GET", at, nil, &fs); err != nil {
			die(err)
		}
		if *strict && slices.ContainsFunc(fs, func(f install.Finding) bool { return f.Grave }) {
			defer os.Exit(1)
		}
		if *asJSON {
			_ = json.NewEncoder(os.Stdout).Encode(fs)
			return
		}
		for _, f := range fs {
			mark := "      "
			if f.Grave {
				mark = "GRAVE "
			}
			fmt.Printf("%s%s / %s\n      %s\n      %s\n", mark, f.Client, f.Server, f.Text, f.Fix)
		}
		if len(fs) == 0 {
			fmt.Println("No weak spots found.")
		}
	case "report":
		days := fs.Int("days", 7, "how many days")
		file := fs.String("out", "checkpost-report.html", "where to save it")
		shared := fs.Bool("shared", false, "leave out everything that a call or reply contained")
		_ = fs.Parse(args)
		var weak []install.Finding
		if in, ok := server.Find(home()); ok {
			_ = server.Call(in, "GET", "/api/check", nil, &weak)
		}
		var b bytes.Buffer
		var err error
		if *shared {
			err = server.Shared(&b, home(), *days)
		} else {
			err = server.Report(&b, home(), *days, weak)
		}
		if err != nil {
			die(err)
		}
		if err := os.WriteFile(*file, b.Bytes(), 0o600); err != nil {
			die(err)
		}
		fmt.Println("Saved", *file)
	case "verify":
		if len(args) == 1 { // a saved report
			b, err := os.ReadFile(args[0])
			if err != nil {
				die(err)
			}
			if json.Valid(b) {
				_, who, err := server.Open(b)
				if err != nil {
					die(fmt.Errorf("do not trust %s: %w", args[0], err))
				}
				fmt.Printf("A passport, unchanged since it was signed. Key: %s\n", who)
				return
			}
			who, err := audit.Signer(b)
			if err != nil {
				die(fmt.Errorf("do not trust %s: %w", args[0], err))
			}
			fmt.Printf("Unchanged since it was signed. Key: %s\n", who)
			return
		}
		n, last, err := audit.Verify(filepath.Join(home(), "log"))
		if err != nil {
			die(fmt.Errorf("the log was changed: %w (%d lines before that are fine)", err, n))
		}
		fmt.Printf("%d lines, all intact. Last fingerprint: %s\n", n, last)
	case "hook":
		client := fs.String("client", "Claude Code", "the AI app")
		_ = fs.Parse(args)
		hook(*client)
	case "goal":
		client := fs.String("client", "claude", "the AI app")
		_ = fs.Parse(args)
		b, _ := io.ReadAll(io.LimitReader(os.Stdin, 1<<20))
		var h struct{ Prompt string }
		if json.Unmarshal(b, &h) != nil || h.Prompt == "" {
			h.Prompt = string(b)
		}
		if in, ok := server.Find(home()); ok { // a hook must never get in the way
			_ = server.Call(in, "POST", "/api/goal", map[string]string{"client": *client, "text": h.Prompt}, nil)
		}
	case "version", "--version":
		fmt.Println("Checkpost", install.Version)
	case "help", "-h", "--help":
		fmt.Print(usage)
	default:
		fmt.Fprint(os.Stderr, usage)
		os.Exit(2)
	}
}

// hook answers an app before and after it uses one of its built-in tools.
// Whatever goes wrong, a tool that was not checked does not run.
func hook(client string) {
	b, err := io.ReadAll(io.LimitReader(os.Stdin, 128<<20))
	b = bytes.TrimPrefix(b, []byte("\xef\xbb\xbf")) // PowerShell adds one
	v := server.HookIn{}
	if err == nil {
		err = json.Unmarshal(b, &v)
	}
	if v.Cursor != "" && client != "Cursor" {
		if h, e := os.UserHomeDir(); e == nil {
			for _, t := range install.HookTargets(h) {
				if on, _ := t.Hooked(); on && t.App == "Cursor" {
					return // its own hooks check this already
				}
			}
		}
		client = "Cursor"
	}
	v.Client = client
	var in server.Info
	if err == nil {
		in, err = find()
	}
	var out json.RawMessage
	if err == nil {
		err = server.Call(in, "POST", "/api/hook", v, &out)
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "Checkpost is not running, so this was not checked:", err)
		if strings.EqualFold(v.Event, "PreToolUse") || v.Event == "" {
			os.Exit(2) // stops the tool
		}
		os.Exit(1)
	}
	if len(out) > 0 && string(out) != "null" {
		fmt.Println(string(out))
	}
}

// try runs a guard of its own, with practice servers to attack.
func try(dir string, app, quiet bool) error {
	dir, err := filepath.Abs(dir)
	if err != nil {
		return err
	}
	if in, ok := server.Find(filepath.Join(dir, "guard")); ok {
		return fmt.Errorf("practice is already running on port %d", in.Port)
	}
	lab, err := practice.New(dir)
	if err != nil {
		return err
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()
	return server.Run(ctx, lab.Home, 0, lab, func(in server.Info) {
		if quiet {
			return
		}
		go func() {
			// The first link has to wait until the server answers.
			l := bufio.NewScanner(os.Stdin)
			next := func() bool {
				for l.Scan() {
					ns, ok := strings.CutPrefix(l.Text(), "dns")
					if !ok {
						return true
					}
					list := strings.Fields(ns) // the app tells which name servers the phone uses now
					practice.Names.Store(&list)
				}
				return false
			}
			for {
				if a, err := server.Link(in); err != nil {
					fmt.Fprintln(os.Stderr, "checkpost:", err)
				} else {
					fmt.Println(a)
					if !app {
						_ = notify.Open(a)
						return
					}
				}
				if !next() {
					stop()
					return
				}
			}
		}()
	})
}

func upstream(in server.Info, name, addr string) error {
	var st engine.Snapshot
	if err := server.Call(in, "GET", "/api/state", nil, &st); err != nil {
		return err
	}
	if st.Config.Upstreams == nil {
		st.Config.Upstreams = map[string]string{}
	}
	if old := st.Config.Upstreams[name]; old != "" && old != addr {
		return fmt.Errorf("the name %s is already used for %s; rename one of the two servers", name, old)
	}
	st.Config.Upstreams[name] = addr
	return server.Call(in, "PUT", "/api/config", st.Config, nil)
}

func setup(cmd string, fs *flag.FlagSet, args []string) {
	dry := fs.Bool("dry-run", false, "only show what would change")
	remote := fs.Bool("remote", false, "also guard remote servers that have no fixed key in their settings")
	file := fs.String("file", "", "change only this settings file")
	client := fs.String("client", "", "change only this app")
	isolate := fs.Bool("isolate", false, "from now on, hold in every local server: with a fence, or in a container; where neither works, it does not start")
	found := fs.Bool("found", false, "also guard apps that Checkpost does not know, found by the shape of their settings")
	_ = fs.Parse(args)
	h, err := os.UserHomeDir()
	if err != nil {
		die(err)
	}
	cwd, _ := os.Getwd()
	targets := install.Targets(h, cwd)
	if *file != "" {
		c := *client
		if c == "" {
			c = "AI app"
		}
		targets = []install.Target{{Client: c, Path: *file, Key: "mcpServers"}, {Client: c, Path: *file, Key: "servers"}}
	}
	var unknown []install.Target
	if *file == "" {
		for _, t := range install.Found(h, targets) {
			if *found || cmd == "uninstall" || strings.EqualFold(t.Client, *client) {
				targets = append(targets, t)
			} else if cs, err := install.Add(t, "checkpost", server.DefaultPort, false, true, nil); err == nil && slices.ContainsFunc(cs, func(c install.Change) bool { return c.Done }) {
				unknown = append(unknown, t)
			}
		}
	}
	exe := "checkpost"
	in := server.Info{Port: server.DefaultPort}
	if !*dry {
		if in, err = latest(); err != nil {
			die(err)
		}
		if exe, err = install.Keep(home()); err != nil {
			die(err)
		}
	}
	ups := map[string]string{}
	var st engine.Snapshot
	if !*dry && cmd == "install" {
		var l map[string]struct {
			Addr, Tail string
			Open       bool
		}
		if server.Call(in, "GET", "/api/signin", nil, &l) == nil {
			install.Ready = func(name, addr string) (string, bool) { g, ok := l[name]; return g.Tail, ok && g.Addr == addr }
		}
		if *isolate {
			var c map[string]any
			var s struct{ Config map[string]any }
			err := server.Call(in, "GET", "/api/state", nil, &s)
			if c = s.Config; err == nil {
				c["isolate"] = true
				err = server.Call(in, "PUT", "/api/config", c, nil)
			}
			if err != nil {
				die(err)
			}
		}
	}
	if !*dry && server.Call(in, "GET", "/api/state", nil, &st) == nil {
		ups = st.Config.Upstreams
	}
	did := map[string]string{"install": "guarded", "uninstall": "restored"}[cmd]
	if *dry {
		did = "would be " + did
	}
	n, bad := 0, false
	for _, t := range targets {
		if *client != "" && *file == "" && !strings.EqualFold(t.Client, *client) {
			continue
		}
		var cs []install.Change
		if cmd == "install" {
			cs, err = install.Add(t, exe, in.Port, *remote, *dry, func(name, addr string) error { return upstream(in, name, addr) })
		} else {
			cs, err = install.Remove(t, *dry, ups)
		}
		if err != nil {
			fmt.Fprintln(os.Stderr, "checkpost:", err)
			bad = true
			continue
		}
		for _, c := range cs {
			switch {
			case c.Done && cmd == "install":
				fmt.Printf("%-9s %s / %s\n", did, c.Client, c.Server)
				n++
			case c.Done:
				fmt.Printf("%-9s %s / %s\n", did, c.Client, c.Server)
				n++
			default:
				fmt.Printf("left      %s / %s: %s\n", c.Client, c.Server, c.Note)
			}
		}
	}
	for _, t := range install.HookTargets(h) {
		if *file != "" || *client != "" && !strings.EqualFold(*client, t.App) {
			continue
		}
		on, err := t.Hooked()
		if err == nil && on != (cmd == "install") {
			if !*dry {
				err = t.Set(exe, cmd == "install")
			}
			if err == nil {
				n++
				fmt.Printf("%-9s %s / its own terminal, file and web tools\n", did, t.App)
				if t.App == "Codex" && cmd == "install" && !*dry {
					fmt.Println("          In Codex, type /hooks and trust them. Until then it does not run them.")
				}
			}
		}
		if err != nil {
			fmt.Fprintf(os.Stderr, "checkpost: %s: %v\n", t.Path, err)
			bad = true
		}
	}
	if len(unknown) > 0 {
		fmt.Println("\nCheckpost does not know these apps, but their settings list MCP servers. Add --found to guard them too:")
		for _, t := range unknown {
			fmt.Printf("  %s\n      %s\n", t.Client, t.Path)
		}
	}
	switch {
	case n > 0 && *dry:
		fmt.Println("\nThis was only a look. Nothing was changed.")
	case n > 0:
		if err := install.Menu(h, exe, cmd == "install" || *file != "" || *client != ""); err == nil && cmd == "install" {
			fmt.Println("Checkpost is in your list of programs now; it opens the dashboard.")
		}
		fmt.Println("Restart your AI app to use the new settings. A copy of each changed file was kept next to it.")
	case n == 0 && !bad:
		fmt.Println("Nothing to change.")
	}
	if bad {
		os.Exit(1)
	}
}

// answer has no way to allow a call. An agent with a terminal could use it to
// approve its own requests, so a yes only comes from the dashboard.
func answer(cmd string, args []string) {
	in, ok := server.Find(home())
	if !ok {
		fmt.Println("Checkpost is not running. It starts by itself when a guarded server is used.")
		return
	}
	var st engine.Snapshot
	if err := server.Call(in, "GET", "/api/state", nil, &st); err != nil {
		die(err)
	}
	if cmd == "status" {
		for _, s := range st.Servers {
			held := 0
			for _, t := range s.Tools {
				if t.Held {
					held++
				}
			}
			fmt.Printf("%-24s %3d tools, %5d calls, %3d stopped, %d on hold\n", s.Name, len(s.Tools), s.Calls, s.Stopped, held)
		}
		for _, c := range st.Cards {
			fmt.Printf("\n[%d] %s wants to use %s on %s\n", c.ID, c.Client, c.Tool, c.Server)
			for _, a := range c.Args {
				fmt.Printf("     %s: %q\n", a.Name, a.Value)
			}
			for _, r := range c.Reasons {
				fmt.Printf("   - %s\n", r.Text)
			}
		}
		return
	}
	if len(args) != 1 {
		die(fmt.Errorf("usage: checkpost %s ID", cmd))
	}
	for _, c := range st.Cards {
		if fmt.Sprint(c.ID) == args[0] {
			if err := server.Call(in, "POST", "/api/answer", map[string]any{"id": c.ID, "digest": c.Digest, "choice": cmd}, nil); err != nil {
				die(err)
			}
			return
		}
	}
	die(errors.New("no such question is waiting"))
}
