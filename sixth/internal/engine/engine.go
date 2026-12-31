package engine

import (
	"context"
	"encoding/json"
	"fmt"
	"log"
	"math"
	"sort"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"checkpost/internal/lineage"
	"checkpost/internal/model"
	"checkpost/internal/secrets"
)

// Judge asks a language model for an opinion on a borderline call.
type Judge interface {
	Opinion(ctx context.Context, c JudgeConfig, brief string) (risk float64, why string, err error)
}

// Recorder stores events.
type Recorder interface{ Write(Event) error }

// Engine is shared by every connection on this computer, which is what lets it
// notice data moving from one server to another.
type Engine struct {
	files   files
	saving  sync.Mutex
	damage  string // what went wrong with the saved files at the start
	dir     string
	models  *model.Shipped
	vault   *secrets.Vault
	lin     *lineage.Store
	judge   Judge
	rec     Recorder
	started time.Time

	mu      sync.Mutex
	cfg     Config
	servers map[string]*Server
	agents  map[string]*agent
	cards   map[int64]*Card
	passes  map[string]time.Time // digest of a call approved after the agent stopped waiting
	recent  []Event
	subs    map[chan Note]bool
	notify  func(Card)
	dirty   bool

	habit      *model.Habit
	unlogged   error // why the log cannot be written right now
	unloggedAt time.Time

	mark  string // of the policy in force; empty until it is needed
	ids   atomic.Int64
	port  atomic.Int32
	phone atomic.Int32
}

// OwnPort tells the engine where the dashboard listens, so that no tool call
// can reach it.
func (e *Engine) OwnPort(p int) { e.port.Store(int32(p)) }

// PhonePort does the same for the port that phones use.
func (e *Engine) PhonePort(p int) { e.phone.Store(int32(p)) }

// ours tells whether a value holds an address of the guard.
func (e *Engine) ours(v string) bool {
	for _, p := range []int32{e.port.Load(), e.phone.Load()} {
		if p != 0 && strings.Contains(v, fmt.Sprintf(":%d", p)) {
			return true
		}
	}
	return false
}

// Note is pushed to open dashboards.
type Note struct {
	Kind string `json:"kind"`
	Data any    `json:"data"`
}

type taint struct {
	at     time.Time
	score  float64
	server string
	tool   string
	quote  string
	trap   bool // a trap key went off
}

type agent struct {
	client string
	taints []taint
	goal   string
	goalAt time.Time
	noes   int
	lastNo time.Time
	seen   time.Time
	read   bool // it has read text from a server
	facts  facts
	pace   pace
	seenNo seenNumbers
	notes  map[string]bool // files in the project that hold a trap
}

type saved struct {
	Servers map[string]*Server `json:"servers"`
	Habit   *model.Habit       `json:"habit"`
	LastID  int64              `json:"last_id"`
}

// Conn is one client-to-server connection.
type Conn struct {
	sent          []leaf // the last short values that went to this server
	Fixed         bool   // replies can be read here but not changed
	Agent, Server string
	client        string
	named         bool // the setup said which app this is
	mu            sync.Mutex
	wait          map[string]*pending
	cancel        map[string]context.CancelFunc
}

type pending struct {
	method, tool, resource string
	ev                     Event
	private, redactReply   bool
}

const maxRecent = 2000

// New builds an engine. dir holds settings and state; empty means memory only.
func New(dir string, j Judge, rec Recorder) (*Engine, error) {
	e := &Engine{
		dir: dir, models: model.Load(), vault: secrets.NewVault(20000), lin: lineage.New(1 << 20), judge: j, rec: rec,
		cfg: DefaultConfig(), servers: map[string]*Server{}, agents: map[string]*agent{}, cards: map[int64]*Card{},
		passes: map[string]time.Time{}, subs: map[chan Note]bool{}, habit: model.NewHabit(), started: time.Now(),
	}
	if dir == "" {
		return e, nil
	}
	cfg, note, err := ReadConfig(dir)
	if err != nil {
		return nil, err
	}
	e.cfg = cfg
	st := saved{}
	more, err := load(dir, "state.json", func(b []byte) error {
		st = saved{Habit: model.NewHabit()}
		return json.Unmarshal(b, &st)
	})
	if err != nil {
		return nil, err
	}
	if st.Servers != nil {
		for n, v := range st.Servers {
			if v == nil {
				delete(st.Servers, n)
			}
		}
		e.servers = st.Servers
	}
	if st.Habit != nil && st.Habit.Mean != nil && st.Habit.Var != nil {
		e.habit = st.Habit
	}
	e.ids.Store(st.LastID)
	e.damage = strings.TrimSpace(note + " " + more)
	return e, nil
}

// OnCard registers a callback for new questions, used for pop-ups.
func (e *Engine) OnCard(f func(Card)) { e.mu.Lock(); e.notify = f; e.mu.Unlock() }

// Connect opens a connection for one agent and one server.
func (e *Engine) Connect(agentID, client, server string) *Conn {
	c := &Conn{Agent: agentID, Server: server, client: client, named: client != "" && !strings.HasPrefix(agentID, "http/"), wait: map[string]*pending{}, cancel: map[string]context.CancelFunc{}}
	e.mu.Lock()
	defer e.mu.Unlock()
	s := e.server(server)
	s.Seen = time.Now()
	s.Hooked = strings.HasPrefix(agentID, OwnAgent)
	a := e.agent(agentID)
	if client != "" {
		a.client = client
	}
	e.dirty = true
	return c
}

func (e *Engine) server(name string) *Server {
	s := e.servers[name]
	if s == nil {
		s = &Server{Name: name, Seen: time.Now()}
		e.servers[name] = s
	}
	if s.Tools == nil {
		s.Tools = map[string]*Tool{}
	}
	if s.Accepted == nil {
		s.Accepted = Places{}
	}
	return s
}

func (e *Engine) agent(id string) *agent {
	a := e.agents[id]
	if a == nil {
		if len(e.agents) > 2000 {
			for k, v := range e.agents {
				if time.Since(v.seen) > 2*time.Hour {
					delete(e.agents, k)
				}
			}
		}
		a = &agent{}
		e.agents[id] = a
	}
	a.seen = time.Now()
	return a
}

func rpcError(id any, code int, msg string) json.RawMessage {
	return encode(obj{"jsonrpc": "2.0", "id": id, "error": obj{"code": code, "message": msg}})
}

// refusal answers a tool call in a way the agent can read and work around
// honestly, instead of breaking its run.
func refusal(id any, method, why string) json.RawMessage {
	text := "Checkpost did not run this call. " + why + " Do not try another route to the same result. Tell the user what you wanted to do and carry on with the rest."
	if method != "tools/call" {
		return rpcError(id, -32001, text)
	}
	return encode(obj{"jsonrpc": "2.0", "id": id, "result": obj{
		"resultType": "complete", "isError": true,
		"content": []any{obj{"type": "text", "text": text}},
	}})
}

func idKey(id any) string { return fmt.Sprintf("%T:%v", id, id) }

// FromClient handles a message travelling from the AI app to a server.
func (e *Engine) FromClient(ctx context.Context, c *Conn, raw []byte) Out {
	v, err := decode(raw)
	if err != nil {
		return Out{Reply: rpcError(nil, -32700, "Checkpost could not read this message: "+err.Error())}
	}
	if list, ok := v.([]any); ok { // batches were allowed by the 2025-03-26 revision
		return batch(list, func(b []byte) Out { return e.FromClient(ctx, c, b) })
	}
	m, ok := v.(obj)
	if !ok {
		return Out{Reply: rpcError(nil, -32600, "Checkpost expected a JSON-RPC message.")}
	}
	method, id := str(m, "method"), m["id"]
	params := sub(m, "params")
	e.learnClient(c, method, params)

	switch method {
	case "tools/call", "resources/read", "prompts/get", "completion/complete", "resources/subscribe":
		cctx, stop := context.WithCancel(ctx)
		defer stop()
		k := idKey(id)
		c.mu.Lock()
		c.cancel[k] = stop
		c.mu.Unlock()
		defer func() { c.mu.Lock(); delete(c.cancel, k); c.mu.Unlock() }()
		return e.call(cctx, c, m, method, id, params)
	case "notifications/cancelled":
		k := idKey(params["requestId"])
		c.mu.Lock()
		stop := c.cancel[k]
		c.mu.Unlock()
		if stop != nil { // still waiting for the person: the server never saw the call
			stop()
			return Out{}
		}
	case "":
		// An answer to a question the server asked. It may carry credentials.
		if r, ok := m["result"]; ok {
			m["result"] = mapStrings(r, "", func(_, s string) string { h, _ := e.hide(s, c.Server, "answer", ""); return h })
			return Out{Forward: encode(m)}
		}
	default:
		if id != nil {
			c.remember(id, &pending{method: method})
		}
	}
	e.envelope(c, m, method)
	return Out{Forward: encode(m)}
}

// envelope hides keys in the parts of a message that are not arguments of a
// call. Nothing has a reason to carry one there.
func (e *Engine) envelope(c *Conn, m obj, method string) {
	params := sub(m, "params")
	hide := func(_, s string) string {
		out, items := e.hide(s, c.Server, method, "")
		if len(items) == 0 && e.Config().HideSecrets {
			for _, d := range lineage.Decodings(s) {
				if len(secrets.Find(d)) > 0 {
					out, items = "[hidden key]", []secrets.Item{{Kind: "disguised key"}}
					break
				}
			}
		}
		if len(items) > 0 {
			e.record(Event{ID: e.ids.Add(1), At: time.Now(), Agent: c.Agent, Client: c.name(), Server: c.Server, Method: method, Verdict: Hidden, By: ByRule,
				Reasons: []Reason{{"hidden", count(items) + " hidden from the server. It stood outside the arguments of a call.", ByRule}}})
		}
		return out
	}
	kept := map[string]any{}
	switch method { // what call looks at itself
	case "tools/call":
		for _, k := range []string{"arguments", "inputResponses"} {
			if v, ok := params[k]; ok {
				kept[k] = v
				delete(params, k)
			}
		}
	case "resources/read", "prompts/get", "completion/complete", "resources/subscribe":
		for _, k := range sortedKeys(params) {
			if k != "_meta" {
				kept[k] = params[k]
				delete(params, k)
			}
		}
	}
	id := m["id"]
	delete(m, "id")
	for _, k := range sortedKeys(m) {
		m[k] = mapKeys(mapStrings(m[k], k, hide), hide)
	}
	if id != nil {
		m["id"] = id
	}
	for k, v := range kept {
		params[k] = v
	}
}

func batch(list []any, f func([]byte) Out) Out {
	outs := make([]Out, len(list))
	var wg sync.WaitGroup
	for i, x := range list {
		wg.Go(func() { outs[i] = f(encode(x)) })
	}
	wg.Wait()
	var fw, rp []any
	for _, o := range outs {
		if o.Forward != nil {
			fw = append(fw, o.Forward)
		}
		if o.Reply != nil {
			rp = append(rp, o.Reply)
		}
	}
	var out Out
	if fw != nil {
		out.Forward = encode(fw)
	}
	if rp != nil {
		out.Reply = encode(rp)
	}
	return out
}

func (c *Conn) remember(id any, p *pending) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.wait[idKey(id)] = p
}

func (e *Engine) learnClient(c *Conn, method string, params obj) {
	info := sub(params, "clientInfo")
	if method != "initialize" {
		info = sub(sub(params, "_meta"), "io.modelcontextprotocol/clientInfo")
	}
	n := str(info, "title")
	if n == "" {
		n = str(info, "name")
	}
	if n == "" || c.named {
		return
	}
	n, _ = show(n, 60)
	e.mu.Lock()
	e.agent(c.Agent).client = n
	e.mu.Unlock()
	c.mu.Lock()
	c.client = n
	c.mu.Unlock()
}

// SetGoal stores what the person asked the agent to do. It is optional and
// only reaches the judge, which can otherwise see nothing but the calls.
func (e *Engine) SetGoal(client, text string) {
	e.setGoal(text, func(_ string, a *agent) bool {
		return strings.Contains(strings.ToLower(a.client), strings.ToLower(client))
	})
}

func (e *Engine) setGoal(text string, whose func(string, *agent) bool) {
	text, _ = show(text, 600)
	text, _ = e.hide(text, "you", "prompt", "")
	e.mu.Lock()
	defer e.mu.Unlock()
	for id, a := range e.agents {
		if whose(id, a) {
			a.goal, a.goalAt = text, time.Now()
		}
	}
}

func (e *Engine) hide(s, server, tool, resource string) (string, []secrets.Item) {
	if !e.Config().HideSecrets {
		return s, nil
	}
	if e.Config().HidePersonal {
		return e.vault.HideHits(s, append(secrets.Find(s), secrets.Personal(s)...), server, tool, resource)
	}
	return e.vault.Hide(s, server, tool, resource)
}

// Config returns a copy of the settings.
func (e *Engine) Config() Config { e.mu.Lock(); defer e.mu.Unlock(); return e.cfg }

// SetConfig replaces the settings and saves them.
func (e *Engine) SetConfig(c Config) error {
	if err := c.check(); err != nil {
		return err
	}
	e.mu.Lock()
	loose := weaker(e.cfg, c)
	client := "Checkpost"
	e.passes = map[string]time.Time{} // they were given under the old settings
	e.cfg, e.mark = c, ""
	e.publish(Note{"config", c}) // an open dashboard sends all settings back when one changes
	e.mu.Unlock()
	if len(loose) > 0 { // whoever did it, the log and the page say so
		ev := Event{ID: e.ids.Add(1), At: time.Now(), Client: client, Server: "settings", Method: "settings", Verdict: Flagged, By: ByPerson}
		for _, t := range loose {
			ev.Reasons = append(ev.Reasons, Reason{"weaker", t, ByRule})
		}
		e.record(ev)
	}
	return e.saveConfig()
}

// Unaccept takes one accepted destination back. where is its key.
func (e *Engine) Unaccept(server, where string) {
	e.mu.Lock()
	defer e.mu.Unlock()
	if s := e.servers[server]; s != nil {
		delete(s.Accepted, where)
		e.publish(Note{"server", s})
	}
	e.dirty = true
}

// Save writes state if something changed. The daemon calls it on a timer.
func (e *Engine) Save() error {
	e.mu.Lock()
	if !e.dirty {
		e.mu.Unlock()
		return nil
	}
	e.dirty = false
	b, err := json.Marshal(saved{e.servers, e.habit.Snapshot(), e.ids.Load()})
	e.mu.Unlock()
	if err != nil {
		return err
	}
	return e.files.write(e.dir, "state.json", json.RawMessage(b))
}

// publish must be called with the lock held: it encodes the value at once, so
// later changes to it cannot race with a dashboard reading it.
func (e *Engine) publish(n Note) {
	if len(e.subs) == 0 {
		return
	}
	n.Data = encode(n.Data)
	for ch := range e.subs {
		select {
		case ch <- n:
		default: // a slow dashboard misses a line and reloads later; traffic never waits for it
		}
	}
}

func (e *Engine) record(ev Event) {
	e.mu.Lock()
	if e.mark == "" {
		e.mark = e.cfg.Policy().Mark()
	}
	ev.Policy = e.mark
	if ev.Client != "" && ev.Method != "start" {
		if s := e.server(ev.Server); ev.Method != "settings" {
			if s.Clients == nil || len(s.Clients) > 200 {
				s.Clients = map[string]time.Time{}
			}
			s.Clients[ev.Client] = ev.At
		}
	}
	e.recent = append(e.recent, ev)
	if len(e.recent) > maxRecent+500 {
		e.recent = append([]Event(nil), e.recent[len(e.recent)-maxRecent:]...)
	}
	s := e.server(ev.Server)
	if ev.Method == "tools/call" {
		s.Calls++
	}
	if ev.Verdict == Blocked {
		s.Stopped++
	}
	e.dirty = true
	e.publish(Note{"event", ev})
	keep := e.cfg.LogArguments
	e.mu.Unlock()
	if e.rec == nil {
		return
	}
	if !keep {
		ev.Args = nil
	}
	err := e.rec.Write(ev)
	e.mu.Lock()
	first := err != nil && e.unlogged == nil
	if first {
		e.unloggedAt = ev.At
	}
	if turned := first || err == nil && e.unlogged != nil; turned {
		e.unlogged = err
		e.publish(Note{"notice", e.trouble()})
	}
	e.mu.Unlock()
	if first {
		log.Printf("checkpost: the log could not be written: %v", err)
	}
}

// trouble is what the person has to know about Checkpost itself. It needs the lock.
func (e *Engine) trouble() string {
	if e.unlogged == nil {
		return e.damage
	}
	return strings.TrimSpace(fmt.Sprintf("The log cannot be written, so decisions since %s are missing in it: %v. Is the disk full? The guard itself goes on. %s", e.unloggedAt.Local().Format("2 Jan, 15:04"), e.unlogged, e.damage))
}

// steered is tainted for an agent and everything that may be the same agent.
// Servers reached over HTTP do not reveal which window called them, and built-in
// tools are seen another way than servers, so there the app's name has to do.
func (e *Engine) steered(id string, now time.Time) (float64, *taint) {
	a := e.agent(id)
	top, best := a.tainted(now)
	if a.client == "" {
		return top, best
	}
	for k, b := range e.agents {
		if b != a && plain(a.client) == plain(b.client) && (loose(id) || loose(k)) {
			if s, t := b.tainted(now); s > top {
				top, best = s, t
			}
		}
	}
	return top, best
}

func loose(id string) bool {
	return strings.HasPrefix(id, "http/") || strings.HasPrefix(id, OwnAgent)
}

// tainted returns how strongly recent replies tried to steer this agent. It
// fades with a half-life of 20 minutes.
func (a *agent) tainted(now time.Time) (float64, *taint) {
	var top float64
	var best *taint
	for i := range a.taints {
		t := &a.taints[i]
		if s := t.score * math.Exp2(-now.Sub(t.at).Minutes()/20); s > top {
			top, best = s, t
		}
	}
	return top, best
}

// Snapshot is what a dashboard loads first.
type Snapshot struct {
	Started time.Time `json:"started"`
	Events  []Event   `json:"events"`
	Cards   []*Card   `json:"cards"`
	Servers []*Server `json:"servers"`
	Config  Config    `json:"config"`
	Learned int       `json:"learned"`
	Hidden  int       `json:"hidden"`
	Notice  string    `json:"notice,omitempty"`
}

// Subscribe returns the current picture and a channel of later changes.
func (e *Engine) Subscribe() (json.RawMessage, chan Note, func()) {
	e.mu.Lock()
	defer e.mu.Unlock()
	ch := make(chan Note, 256)
	e.subs[ch] = true
	return e.snapshot(), ch, func() { e.mu.Lock(); delete(e.subs, ch); e.mu.Unlock() }
}

func (e *Engine) snapshot() json.RawMessage {
	s := Snapshot{Started: e.started, Config: e.cfg, Learned: e.habit.Size(), Hidden: e.vault.Len(), Notice: e.trouble(), Events: e.recent, Cards: []*Card{}, Servers: []*Server{}}
	if len(s.Events) > 500 {
		s.Events = s.Events[len(s.Events)-500:]
	}
	if s.Events == nil {
		s.Events = []Event{}
	}
	for _, c := range e.cards {
		s.Cards = append(s.Cards, c)
	}
	sort.Slice(s.Cards, func(i, j int) bool { return s.Cards[i].ID < s.Cards[j].ID })
	for _, v := range e.servers {
		s.Servers = append(s.Servers, v)
	}
	sort.Slice(s.Servers, func(i, j int) bool { return s.Servers[i].Name < s.Servers[j].Name })
	return encode(s)
}

// State returns the current picture without subscribing.
func (e *Engine) State() json.RawMessage { e.mu.Lock(); defer e.mu.Unlock(); return e.snapshot() }

// Pause stops or resumes every call to a server; "*" means all of them.
func (e *Engine) Pause(server string, on bool) {
	e.mu.Lock()
	defer e.mu.Unlock()
	for n, s := range e.servers {
		if server == "*" || server == n {
			s.Paused = on
			if on {
				e.revoke(n)
			}
			e.publish(Note{"server", s})
		}
	}
	e.dirty = true
}

// Review accepts or keeps holding a tool whose description was held.
func (e *Engine) Review(server, tool string, ok bool) error {
	e.mu.Lock()
	defer e.mu.Unlock()
	s := e.servers[server]
	if s == nil || s.Tools[tool] == nil {
		return fmt.Errorf("no such tool")
	}
	t := s.Tools[tool]
	if ok {
		t.Held, t.OKHash = false, t.Hash
	} else {
		t.Held, t.OKHash = true, ""
	}
	e.dirty = true
	e.publish(Note{"server", s})
	return nil
}

// Forget clears learned habits and accepted destinations.
func (e *Engine) Forget() {
	e.habit.Forget()
	e.mu.Lock()
	defer e.mu.Unlock()
	e.passes = map[string]time.Time{}
	for _, s := range e.servers {
		s.Accepted = Places{}
		s.Cleared = nil
		e.publish(Note{"server", s})
	}
	e.dirty = true
}

// UseRisk swaps the risk weights. The benchmark uses it to score each suite
// with weights that were fitted without that suite.
func (e *Engine) UseRisk(r *model.RiskModel) { m := *e.models; m.Risk = r; e.models = &m }
