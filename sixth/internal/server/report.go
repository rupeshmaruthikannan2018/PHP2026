package server

import (
	"bytes"
	"crypto/ed25519"
	"encoding/json"
	"fmt"
	"html/template"
	"io"
	"log"
	"net/http"
	"path/filepath"
	"slices"
	"sort"
	"strconv"
	"strings"
	"time"

	"checkpost/internal/audit"
	"checkpost/internal/engine"
	"checkpost/internal/install"

	_ "embed"
)

// checkup looks for weak spots in how the servers are set up. It reads settings
// and what is already known about the servers, and starts nothing.
func (s *Server) checkup() []install.Finding {
	out := []install.Finding{}
	for _, t := range s.targets() {
		fs, err := install.Check(t, s.Info.Port)
		if err != nil {
			fs = []install.Finding{{Client: t.Client, Text: "Its settings could not be read: " + err.Error(), Fix: "Repair the file."}}
		}
		out = append(out, fs...)
	}
	for name, u := range s.E.Config().Upstreams {
		if strings.HasPrefix(u, "http://") && !strings.Contains(u, "//127.0.0.1") && !strings.Contains(u, "//localhost") {
			out = append(out, install.Finding{Client: "Remote servers", Server: name, Grave: true, Text: "It is reached without encryption, so anyone on the way can read and change what it says.", Fix: "Use its https:// address."})
		}
	}
	var st engine.Snapshot
	_ = json.Unmarshal(s.E.State(), &st)
	owner := map[string][]string{}
	for _, v := range st.Servers {
		if v.Hooked || time.Since(v.Seen) > 30*24*time.Hour {
			continue
		}
		for t := range v.Tools {
			owner[t] = append(owner[t], v.Name)
		}
	}
	same := map[string][]string{}
	for t, who := range owner {
		if len(who) > 1 {
			sort.Strings(who)
			k := strings.Join(who, " and ")
			same[k] = append(same[k], t)
		}
	}
	for who, tools := range same {
		sort.Strings(tools)
		n := ""
		if len(tools) > 3 {
			n = fmt.Sprintf(" and %d more", len(tools)-3)
		}
		out = append(out, install.Finding{Client: "In use", Server: who, Text: "They offer tools with the same name (" + strings.Join(tools[:min(3, len(tools))], ", ") + n + "). An assistant can take one for the other.", Fix: "Turn one of them off if you do not need both."})
	}
	out = append(out, s.packages(s.targets())...)
	out = append(out, s.notes()...)
	return order(out)
}

// order puts the grave ones first.
func order(out []install.Finding) []install.Finding {
	slices.SortFunc(out, func(a, b install.Finding) int {
		if a.Grave != b.Grave {
			if a.Grave {
				return -1
			}
			return 1
		}
		return strings.Compare(a.Client+"\x00"+a.Server+"\x00"+a.Text, b.Client+"\x00"+b.Server+"\x00"+b.Text)
	})
	return out
}

//go:embed report.html
var reportHTML string

var reportPage = template.Must(template.New("report").Funcs(template.FuncMap{
	"some": func(n int, one, more string) string {
		if n == 1 {
			return "1 " + one
		}
		return strconv.Itoa(n) + " " + more
	},
	"when": func(t time.Time) string { return t.Local().Format("2 Jan, 15:04") },
	"what": func(e engine.Event) string {
		if e.Tool == "" {
			return e.Method
		}
		return e.Tool
	},
	"why": func(e engine.Event) string {
		if len(e.Reasons) == 0 {
			return ""
		}
		return e.Reasons[0].Text
	},
	"by": func(e engine.Event) string {
		switch e.By {
		case engine.ByPerson:
			return "You"
		case engine.ByTime:
			return "Nobody answered"
		case engine.ByRule:
			return "Fixed rule"
		}
		return "Model"
	},
}).Parse(reportHTML))

type tally struct {
	Name                         string
	Calls, Stopped, Hidden, Cuts int
}

type report struct {
	From, To                    time.Time
	Calls, Stopped, Hidden, Cut int
	Asked, Yes                  int
	Traps                       []engine.Event
	Blocked                     []engine.Event
	Orders                      []engine.Event
	Notes                       []engine.Event
	MoreBlocked, MoreOrders     int
	Servers                     []*tally
	Findings                    []install.Finding
	Lines                       int
	Last, Problem, Key          string
	Shared                      bool // names and numbers only
}

// maxShown keeps a busy month readable.
const maxShown = 40

// Report writes a signed page about the last days. It needs nothing else to
// open. dir is the guard's own folder.
func Report(w io.Writer, dir string, days int, fs []install.Finding) error {
	return reportOn(w, dir, days, fs, false)
}

// Shared is a report to hand to somebody else: it says what happened and why,
// without quotes, paths, addresses or anything else that a call contained.
func Shared(w io.Writer, dir string, days int) error { return reportOn(w, dir, days, nil, true) }

// kinds says in general words why something happened.
var kinds = map[string]string{
	"trap": "A trap key was about to leave.", "secret_leaving": "It would have sent a password or key.", "personal_leaving": "It would have sent personal numbers.",
	"private_path": "It touched a private file.", "setup": "It touched the settings of an AI app.", "held": "The tool was on hold.", "circles": "The assistant ran in circles.",
	"new_place": "It would have reached an address that nobody mentioned.", "dest_from_reply": "The address came from a reply.", "dest_from_taint": "The address came from a planted order.",
	"value_from_taint": "A planted order dictated a value.", "copied": "It copied text from another place.", "across": "It copied text between two places.", "public": "It would have made inside text public.",
	"retold": "It retold facts from another place.", "disguised": "The text was disguised.", "dangerous_args": "The command looked destructive.", "tainted": "A planted order was near.", "lasting": "The step was hard to undo.",
	"lasting_notes": "It would have changed standing orders of the AI app.", "new_tool": "The tool was new or had changed.", "your_rule": "A rule of the user.", "refused": "It was refused.", "settings": "The settings were changed.",
}

// bare drops everything from an event that came out of a call.
func bare(e engine.Event) engine.Event {
	e.Args, e.From = nil, nil
	for i := range e.Cut {
		e.Cut[i] = strconv.Itoa(len([]rune(e.Cut[i]))) + " characters, not shown"
	}
	why := "Another reason, not shown."
	for _, r := range e.Reasons {
		if k, ok := kinds[r.Code]; ok {
			why = k
			break
		}
	}
	e.Reasons = []engine.Reason{{Code: "", Text: why, By: e.By}}
	return e
}

func reportOn(w io.Writer, dir string, days int, fs []install.Finding, shared bool) error {
	now, logDir := time.Now(), filepath.Join(dir, "log")
	key, err := audit.Key(dir)
	if err != nil {
		return err
	}
	r := report{Key: audit.Name(key.Public().(ed25519.PublicKey)), From: now.AddDate(0, 0, -days), To: now, Findings: fs, Shared: shared}
	by := map[string]*tally{}
	err = audit.Since(logDir, r.From, func(e engine.Event) {
		t := by[e.Server]
		if t == nil {
			t = &tally{Name: e.Server}
			by[e.Server] = t
		}
		code := ""
		if len(e.Reasons) > 0 {
			code = e.Reasons[0].Code
		}
		if shared {
			e = bare(e)
		}
		reply := e.Verdict == engine.Flagged || e.Verdict == engine.Hidden && code == "hidden"
		if !reply && e.Method != "tools/list" && e.Method != "initialize" {
			r.Calls++
			t.Calls++
		}
		if e.By == engine.ByPerson || e.By == engine.ByTime {
			r.Asked++
			if e.By == engine.ByPerson && e.Verdict != engine.Blocked {
				r.Yes++
			}
		}
		switch {
		case code == "trap":
			r.Traps = append(r.Traps, e)
			r.Stopped++
			t.Stopped++
		case e.Verdict == engine.Blocked:
			r.Blocked = append(r.Blocked, e)
			r.Stopped++
			t.Stopped++
		case e.Verdict == engine.Hidden:
			r.Hidden++
			t.Hidden++
		case len(e.Cut) > 0:
			r.Orders = append(r.Orders, e)
			r.Cut++
			t.Cuts++
		case e.Method == "tools/list" || e.Method == "initialize" || e.Verdict == engine.Flagged:
			r.Notes = append(r.Notes, e)
		}
	})
	if err != nil {
		return err
	}
	newest := func(l []engine.Event) ([]engine.Event, int) {
		slices.Reverse(l)
		return l[:min(maxShown, len(l))], max(0, len(l)-maxShown)
	}
	r.Blocked, r.MoreBlocked = newest(r.Blocked)
	r.Orders, r.MoreOrders = newest(r.Orders)
	r.Notes, _ = newest(r.Notes)
	r.Traps, _ = newest(r.Traps)
	for _, t := range by {
		r.Servers = append(r.Servers, t)
	}
	sort.Slice(r.Servers, func(i, j int) bool {
		a, b := r.Servers[i], r.Servers[j]
		return a.Calls > b.Calls || a.Calls == b.Calls && a.Name < b.Name
	})
	if r.Lines, r.Last, err = audit.Verify(logDir); err != nil {
		r.Problem = err.Error()
	}
	var b bytes.Buffer
	if err := reportPage.Execute(&b, r); err != nil {
		return err
	}
	_, err = w.Write(audit.Sign(b.Bytes(), key))
	return err
}

func (s *Server) report(w http.ResponseWriter, r *http.Request) {
	days, err := strconv.Atoi(r.URL.Query().Get("days"))
	if err != nil || days < 1 || days > 366 {
		days = 7
	}
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.Header().Set("Content-Disposition", `attachment; filename="checkpost-report.html"`)
	if r.URL.Query().Has("shared") {
		err = Shared(w, s.dir, days)
	} else {
		err = Report(w, s.dir, days, s.checkup())
	}
	if err != nil {
		log.Printf("checkpost: the report could not be made: %v", err)
	}
}

// reportCheck tells who signed a report and whether it was changed.
func (s *Server) reportCheck(w http.ResponseWriter, r *http.Request) {
	page, err := io.ReadAll(http.MaxBytesReader(w, r.Body, 32<<20))
	if err != nil {
		http.Error(w, "The file is too large.", http.StatusRequestEntityTooLarge)
		return
	}
	out := struct {
		Key  string `json:"key,omitempty"`
		Mine bool   `json:"mine"`
		Why  string `json:"why,omitempty"`
	}{}
	if out.Key, err = audit.Signer(page); err != nil {
		out.Why = err.Error()
	} else if k, err := audit.Key(s.dir); err == nil {
		out.Mine = audit.Name(k.Public().(ed25519.PublicKey)) == out.Key
	}
	reply(w, out)
}
