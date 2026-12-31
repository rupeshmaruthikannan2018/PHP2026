package server

import (
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"sort"
	"strings"
	"time"

	"checkpost/internal/audit"
	"checkpost/internal/engine"
	"checkpost/internal/fence"
	"checkpost/internal/install"
)

// Way is one way in which an AI app can act: a server, or its built-in tools.
type Way struct {
	App     string    `json:"app"`
	Name    string    `json:"name"`
	Kind    string    `json:"kind"`  // program, address, built-in
	State   string    `json:"state"` // guarded, waiting, open, blind
	Why     string    `json:"why"`
	Fix     string    `json:"fix,omitempty"`
	Seen    time.Time `json:"seen,omitzero"`     // when the guard last saw this app use it
	Held    string    `json:"held,omitempty"`    // what limits the program itself
	Package string    `json:"package,omitempty"` // what is known about where it comes from
	Addr    string    `json:"addr,omitempty"`    // for one that needs a sign-in first
}

// Coverage says what passes through the guard and what does not.
type Coverage struct {
	Ways    []Way    `json:"ways"`
	Guarded int      `json:"guarded"` // seen at work
	Waiting int      `json:"waiting"` // set up, not seen yet
	Open    int      `json:"open"`    // could be guarded and is not
	Blind   int      `json:"blind"`   // cannot be guarded
	Limits  []string `json:"limits"`
}

// limits hold for every computer. They are part of the page and of the
// passport, so that no figure stands without them.
var limits = []string{
	"Only the apps and settings files that were found are listed. A program that talks to a server in another way is not seen.",
	"A server's program can act on its own without sending a message. Only a fence or a container limits that.",
	"A program that already runs as you can read Checkpost's files, change them or stop it.",
	"What the assistant itself is told and answers does not pass through Checkpost, only its tools do.",
}

func (s *Server) coverage() Coverage {
	c := Coverage{Ways: []Way{}, Limits: slices.Clone(limits)}
	var st engine.Snapshot
	_ = json.Unmarshal(s.E.State(), &st)
	if st.Notice != "" { // such as a log that cannot be written
		c.Limits = append([]string{st.Notice}, c.Limits...)
	}
	by := map[string]*engine.Server{}
	for _, v := range st.Servers {
		by[v.Name] = v
	}
	add := func(w Way) {
		if v := by[w.Name]; w.State == "guarded" {
			if v != nil {
				w.Seen = v.Clients[w.App]
				if w.Kind == "address" { // over the web an app uses a name of its own
					for _, at := range v.Clients {
						if at.After(w.Seen) {
							w.Seen = at
						}
					}
				}
			}
			if w.Seen.IsZero() {
				w.State, w.Why, w.Fix = "waiting", "It is set up. Checkpost has not seen it at work yet.", "Close "+w.App+" completely, open it again and use it once."
			}
		}
		switch w.State {
		case "guarded":
			c.Guarded++
		case "waiting":
			c.Waiting++
		case "open":
			c.Open++
		case "blind":
			c.Blind++
		}
		c.Ways = append(c.Ways, w)
	}
	apps := map[string]bool{}
	for _, t := range s.targets() {
		if _, err := os.Stat(t.Path); err != nil {
			continue
		}
		apps[t.Client] = true
		cs, err := install.Add(t, "checkpost", s.Info.Port, false, true, nil)
		if err != nil {
			add(Way{App: t.Client, Name: "all servers", State: "blind", Kind: "address", Why: "Its settings could not be read: " + err.Error(), Fix: "Repair the file " + t.Path + "."})
			continue
		}
		kinds := install.Kinds(t)
		for _, x := range cs {
			w := Way{App: t.Client, Name: x.Server, Kind: "program", State: "guarded", Why: "Every message passes through Checkpost. Without Checkpost it does not run."}
			if a, ok := kinds[x.Server]; ok {
				w.Kind = "address"
				if x.Note != "" && x.Note != install.Already {
					w.Addr = a
				}
			}
			v := by[x.Server]
			if w.Kind == "program" {
				w.Held, w.Package = held(v), from(v)
			}
			if x.Note != install.Already {
				w.State, w.Why, w.Fix = "open", "It works without Checkpost.", "Choose Guard for "+t.Client+"."
				if x.Note != "" {
					w.Why, w.Fix = "It works without Checkpost. It is on the web and may want a sign-in.", "Sign in here, then guard it."
					if w.Kind == "program" {
						w.Why, w.Fix = "It works without Checkpost: "+x.Note+".", ""
					}
				}
			}
			add(w)
		}
	}
	hooked := map[string]bool{}
	if h, err := os.UserHomeDir(); err == nil {
		for _, t := range install.HookTargets(h) {
			hooked[t.App] = true
			w := Way{App: t.App, Name: engine.OwnName(t.App), Kind: "built-in", State: "guarded", Why: "Its terminal, file and web tools ask Checkpost first. If Checkpost is missing, they do not run."}
			if on, err := t.Hooked(); err != nil {
				w.State, w.Why, w.Fix = "blind", "Its settings could not be read: "+err.Error(), "Repair the file "+t.Path+"."
			} else if !on {
				w.State, w.Why, w.Fix = "open", "Its terminal, file and web tools work without Checkpost.", "Choose Guard for "+t.App+"'s own tools."
			}
			add(w)
		}
	}
	for a := range apps {
		if !hooked[a] {
			add(Way{App: a, Name: "built-in tools", Kind: "built-in", State: "blind", Why: "If this app has tools of its own, or connectors in an account on the web, they do not pass through Checkpost. The app offers no way to do that."})
		}
	}
	rank := map[string]int{"open": 0, "blind": 1, "waiting": 2, "guarded": 3}
	sort.SliceStable(c.Ways, func(i, j int) bool {
		a, b := c.Ways[i], c.Ways[j]
		return rank[a.State] < rank[b.State] || rank[a.State] == rank[b.State] && a.App+a.Name < b.App+b.Name
	})
	return c
}

// held says what the system keeps a server's program from.
func held(v *engine.Server) string {
	if v == nil {
		return "nothing yet"
	}
	p := v.Fenced
	switch {
	case p.Box && p.Net:
		return "container without internet"
	case p.Box:
		return "container"
	case p.Files && p.Net:
		return "fence: no private files, no internet"
	case p.Files:
		return "fence: no private files"
	case p.Net:
		return "fence: no internet"
	}
	return "nothing: it can do what you can do"
}

func from(v *engine.Server) string {
	switch {
	case v == nil:
		return "not checked yet"
	case v.Unchecked != "":
		return "not checked: " + v.Unchecked
	case v.Package != "":
		return v.Package + ", looked up at its last start"
	}
	return "not checked: it comes from no registry that Checkpost knows"
}

// Receipt is the trace of one decision without anything the call contained.
type Receipt struct {
	ID      int64     `json:"id"`
	At      time.Time `json:"at"`
	App     string    `json:"app"`
	Server  string    `json:"server"`
	Tool    string    `json:"tool,omitempty"`
	Verdict string    `json:"verdict"`
	By      string    `json:"by"`
	Codes   []string  `json:"codes,omitempty"`
	Digest  string    `json:"digest,omitempty"` // of the exact call
	Policy  string    `json:"policy,omitempty"` // mark of the settings at that time
}

// Passport is a signed statement of what was protected here and how far that is
// known. It holds no arguments, paths or keys.
type Passport struct {
	Kind     string            `json:"kind"`
	Made     time.Time         `json:"made"`
	Version  string            `json:"version"`
	System   string            `json:"system"`
	Coverage Coverage          `json:"coverage"`
	Proof    []Proof           `json:"proof"` // what was tried out just now
	Policy   engine.Policy     `json:"policy"`
	Mark     string            `json:"policy_mark"`
	Days     int               `json:"days"`
	Counts   map[string]int    `json:"counts"`
	Receipts []Receipt         `json:"receipts"`
	Left     int               `json:"receipts_left_out,omitempty"`
	Log      map[string]string `json:"log"`
}

// Proof is one thing that was tried, not only read from the settings.
type Proof struct {
	What string `json:"what"`
	OK   bool   `json:"ok"`
	Text string `json:"text"`
	Skip bool   `json:"skip,omitempty"` // this computer cannot do it
}

const maxReceipts = 5000

func (s *Server) passport(days int, proof []Proof) (Passport, error) {
	cfg := s.E.Config()
	p := Passport{Kind: "checkpost passport", Made: time.Now().UTC().Truncate(time.Second), Version: install.Version, System: runtime.GOOS + "/" + runtime.GOARCH, Coverage: s.coverage(), Proof: proof,
		Policy: cfg.Policy(), Mark: cfg.Policy().Mark(), Days: days, Counts: map[string]int{}, Receipts: []Receipt{}, Log: map[string]string{}}
	for i := range p.Coverage.Ways { // an address can hold a key
		p.Coverage.Ways[i].Addr = ""
	}
	p.Policy.PrivatePaths = slices.Clone(p.Policy.PrivatePaths)
	dir := filepath.Join(s.dir, "log")
	err := audit.Since(dir, time.Now().AddDate(0, 0, -days), func(e engine.Event) {
		p.Counts[e.Verdict]++
		r := Receipt{ID: e.ID, At: e.At.UTC().Truncate(time.Second), App: e.Client, Server: e.Server, Tool: e.Tool, Verdict: e.Verdict, By: e.By, Digest: e.Digest, Policy: e.Policy}
		for _, x := range e.Reasons {
			r.Codes = append(r.Codes, x.Code)
		}
		p.Receipts = append(p.Receipts, r)
	})
	if err != nil {
		return p, err
	}
	if n := len(p.Receipts) - maxReceipts; n > 0 {
		p.Left, p.Receipts = n, p.Receipts[n:]
	}
	n, last, err := audit.Verify(dir)
	p.Log["lines"], p.Log["last"], p.Log["state"] = fmt.Sprint(n), last, "whole"
	if err != nil {
		p.Log["state"] = "damaged: " + err.Error()
	}
	return p, nil
}

type sealed struct {
	Passport  json.RawMessage `json:"passport"`
	Key       string          `json:"key"`
	Signature string          `json:"signature"`
}

// Seal signs a passport.
func Seal(dir string, p Passport) ([]byte, error) {
	k, err := audit.Key(dir)
	if err != nil {
		return nil, err
	}
	b, err := json.Marshal(p)
	if err != nil {
		return nil, err
	}
	e := base64.StdEncoding.EncodeToString
	return json.Marshal(sealed{b, e(k.Public().(ed25519.PublicKey)), e(ed25519.Sign(k, b))})
}

// Open checks a sealed passport and returns it with the name of its key.
func Open(raw []byte) (p Passport, key string, err error) {
	var x sealed
	if json.Unmarshal(raw, &x) != nil || len(x.Passport) == 0 {
		return p, "", errors.New("this is not a passport of Checkpost")
	}
	k, err1 := base64.StdEncoding.DecodeString(x.Key)
	sig, err2 := base64.StdEncoding.DecodeString(x.Signature)
	if err1 != nil || err2 != nil || len(k) != ed25519.PublicKeySize || !ed25519.Verify(k, x.Passport, sig) {
		return p, "", errors.New("it was changed after it was signed")
	}
	return p, audit.Name(k), json.Unmarshal(x.Passport, &p)
}

func (s *Server) coverAPI(a func(string, http.HandlerFunc)) {
	a("GET /api/coverage", func(w http.ResponseWriter, _ *http.Request) {
		reply(w, map[string]any{"coverage": s.coverage(), "fence": fence.Can(fence.Policy{Files: true}), "container": fence.Engine()})
	})
	a("POST /api/doctor", func(w http.ResponseWriter, r *http.Request) { reply(w, s.doctor(r.Context())) })
	a("GET /api/passport", func(w http.ResponseWriter, r *http.Request) {
		p, err := s.passport(7, s.doctor(r.Context()))
		if err != nil {
			done(w, err)
			return
		}
		b, err := Seal(s.dir, p)
		if err != nil {
			done(w, err)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("Content-Disposition", `attachment; filename="checkpost-passport.json"`)
		_, _ = w.Write(b)
	})
	a("GET /api/policy", func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Disposition", `attachment; filename="checkpost-policy.json"`)
		reply(w, s.E.Config().Policy())
	})
	// The first call only tells what the file would take away. It is used once
	// the person has seen that and sends the same list back.
	a("POST /api/policy", func(w http.ResponseWriter, r *http.Request) {
		var v struct {
			Policy json.RawMessage
			Seen   []string
			Use    bool
		}
		if !body(w, r, &v) {
			return
		}
		n, loose, err := s.E.Config().With(v.Policy)
		if err != nil {
			done(w, err)
			return
		}
		if v.Use && slices.Equal(loose, v.Seen) || v.Use && len(loose)+len(v.Seen) == 0 {
			done(w, s.E.SetConfig(n))
			return
		}
		if loose == nil {
			loose = []string{}
		}
		reply(w, map[string]any{"weaker": loose, "rules": len(n.Rules), "apps": len(n.Profiles)})
	})
	a("GET /api/inventory", func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Disposition", `attachment; filename="checkpost-inventory.cdx.json"`)
		reply(w, s.inventory())
	})
}

// inventory lists the servers and their packages in CycloneDX form, which other
// tools can read.
func (s *Server) inventory() map[string]any {
	var st engine.Snapshot
	_ = json.Unmarshal(s.E.State(), &st)
	type prop struct {
		Name  string `json:"name"`
		Value string `json:"value"`
	}
	parts := []map[string]any{}
	for _, v := range st.Servers {
		if v.Hooked || v.Name == "settings" {
			continue
		}
		tools := []string{}
		for t := range v.Tools {
			tools = append(tools, t)
		}
		sort.Strings(tools)
		ps := []prop{{"checkpost:held", held(v)}, {"checkpost:origin", from(v)}, {"checkpost:last_seen", v.Seen.UTC().Format(time.RFC3339)}, {"checkpost:tools", strings.Join(tools, " ")}}
		c := map[string]any{"type": "application", "bom-ref": "server:" + v.Name, "name": v.Name}
		if v.Version != "" {
			c["version"] = v.Version
		}
		if v.Program != "" {
			ps = append(ps, prop{"checkpost:program_fingerprint", v.Program})
		}
		if name, ver, ok := strings.Cut(v.Package, " "); ok {
			kind := v.Registry
			if kind == "" {
				kind = "npm"
			}
			c["type"], c["name"], c["version"] = "library", name, ver
			c["purl"] = "pkg:" + kind + "/" + strings.Replace(name, "@", "%40", 1) + "@" + ver
			ps = append(ps, prop{"checkpost:server", v.Name})
			if d := v.Digests[v.Package]; d != "" {
				ps = append(ps, prop{"checkpost:registry_checksum", d})
			}
		}
		c["properties"] = ps
		parts = append(parts, c)
	}
	sort.Slice(parts, func(i, j int) bool { return parts[i]["bom-ref"].(string) < parts[j]["bom-ref"].(string) })
	return map[string]any{"bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1,
		"metadata":   map[string]any{"timestamp": time.Now().UTC().Format(time.RFC3339), "tools": map[string]any{"components": []any{map[string]string{"type": "application", "name": "Checkpost", "version": install.Version}}}},
		"components": parts}
}
