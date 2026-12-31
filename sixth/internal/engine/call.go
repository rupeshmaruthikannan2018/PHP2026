package engine

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
	"unicode"

	"checkpost/internal/lineage"
	"checkpost/internal/model"
	"checkpost/internal/secrets"
)

// finding is everything the guard knows about one call before it decides.
type finding struct {
	factors map[string]float64
	risk    float64
	parts   []model.Part
	reasons []Reason
	hard    bool     // the person must decide; no model or habit may wave it through
	final   string   // the tool's name in words, if its work is hard to undo and the user did not ask for it
	facts   []string // names and amounts from elsewhere
	told    source   // where they came from
	sly     string   // why copied text looks as if it leaves in silence
	wreck   bool     // looks destructive: the person or their rules decide, never the judge
	block   string
	private bool
	setup   bool
	leaving []secrets.Item // credentials on their way to somewhere else
	home    map[string]bool
	trace   lineage.Trace
	effect  model.Effect
	keys    []string
	redact  string
	quote   string
	fresh   bool     // the tool, or what it can do, is new on a server that was known before
	circles string   // why it looks as if the assistant runs in circles
	numbers []string // personal numbers on their way to somewhere else
	owner   source   // where those came from
	dest    []string
	paths   []string
}

func (e *Engine) call(ctx context.Context, c *Conn, m obj, method string, id any, params obj) Out {
	start := time.Now()
	if id == nil {
		return Out{} // a call without an id gets no answer, so it cannot be explained or refused
	}
	e.envelope(c, m, method)
	tool := str(params, "name")
	args := params["arguments"]
	if method != "tools/call" {
		tool = method
		args = obj{}
		for k, v := range params {
			if k != "_meta" {
				args.(obj)[k] = v
			}
		}
	}
	// Answers to a multi-round-trip question travel in the call as well.
	var extra any
	if r := params["inputResponses"]; r != nil && method == "tools/call" {
		extra = r
	}
	all := leaves(args, "")
	all = append(all, leaves(extra, "inputResponses")...)
	one := inOne(all)
	all = append(all, names(args)...)
	all = append(all, names(extra)...)

	f := e.inspect(c, method, tool, all, one)
	mark := digest(c.Server, method, tool, args, extra)
	if method == "tools/call" && f.block == "" {
		cfg := e.Config()
		e.mu.Lock()
		a := e.agent(c.Agent)
		if f.circles = a.pace.tooMany(mark, cfg.RepeatLimit, cfg.CallLimit, start); f.circles != "" {
			f.reasons = append(f.reasons, Reason{"circles", f.circles, ByRule})
		}
		a.pace.add(start)
		e.mu.Unlock()
	}
	shownArgs := fields(obj{"arguments": args})
	for i := range shownArgs {
		shownArgs[i].Name = strings.TrimPrefix(strings.TrimPrefix(shownArgs[i].Name, "arguments"), ".")
		shownArgs[i].Value = e.mask(shownArgs[i].Value)
	}
	ev := Event{ID: e.ids.Add(1), At: time.Now(), Agent: c.Agent, Client: c.name(), Server: c.Server, Method: method, Tool: tool,
		Args: shownArgs, Risk: f.risk, Reasons: f.reasons, Parts: f.parts, From: f.trace.From,
		Digest: mark}
	if len(ev.From) > 5 {
		ev.From = ev.From[:5]
	}

	stop := func(why, by string) Out {
		ev.Verdict, ev.By = Blocked, by
		if len(ev.Reasons) == 0 {
			ev.Reasons = []Reason{{"refused", why, by}}
		}
		if ev.Millis == 0 {
			ev.Millis = ms(start)
		}
		e.record(ev)
		return Out{Reply: refusal(id, method, why)}
	}
	if f.block != "" {
		if len(f.reasons) > 0 && f.reasons[0].Code == "trap" {
			e.alarm(ev)
		}
		return stop(f.block, ByRule)
	}

	answer, by := "allow", ByModel
	needAsk, judged := e.decide(ctx, c, &ev, f, &by)
	ev.Millis = ms(start)
	if needAsk {
		if e.usePass(ev.Digest, c.Agent) {
			answer, by = "allow", ByPerson
			ev.Reasons = append(ev.Reasons, Reason{"late_yes", "You approved this exact call a moment ago.", ByPerson})
		} else {
			card := &Card{Event: ev, Kind: "call", Hard: f.hard, keys: f.keys, Redact: f.redact, Judge: judged, Summary: f.summary()}
			if !f.hard {
				card.Suggest = suggest(ev.Client, c.Server, tool, f)
			}
			answer, by = e.ask(ctx, card)
			if f.circles != "" && answer == "allow" {
				e.mu.Lock()
				e.agent(c.Agent).pace.fine(mark)
				e.mu.Unlock()
			}
			if card.device != "" && by == ByPerson {
				ev.Reasons = append(ev.Reasons, Reason{"device", "Answered on: " + card.device + ".", ByPerson})
			}
		}
		switch answer {
		case "allow", "redact":
			if !f.grave() { // a yes to something sensitive says nothing about the next time
				e.accept(ev.Client, c.Server, f.dest)
			}
		case "gone":
			ev.Verdict, ev.By = Blocked, ByTime
			e.record(ev)
			return Out{}
		case "late":
			return stop("The user has not answered yet. If they approve it in the Checkpost dashboard, making exactly the same call again will work.", ByTime)
		case "flood":
			return stop("Too many questions are already waiting for the user.", ByRule)
		case "enough":
			return stop("The user has just blocked several calls in a row, so further risky calls are refused for a minute without asking.", ByRule)
		case "stopped":
			return stop("The user paused this server.", ByPerson)
		case "nobody":
			return stop("It needs a person's approval, and this computer is set to run unattended.", ByRule)
		default:
			return stop("The user blocked it.", by)
		}
	}

	// Much may have happened while the question was open: the person may have
	// stopped the server or forbidden this very call. The newest word counts.
	if why := e.meanwhile(c, tool, f); why != "" {
		return stop(why, ByRule)
	}

	// Put credentials back only where they came from, or where the person said so.
	reveal := func(s string) string {
		return e.vault.Reveal(s, func(tok string, _ secrets.Item) bool {
			return f.home[tok] || needAsk && answer == "allow"
		})
	}
	redacted := false
	var swapped map[string]string
	fix := func(_, s string) (out string) {
		defer func() {
			if out != s {
				if swapped == nil {
					swapped = map[string]string{}
				}
				swapped[s] = out
			}
		}()
		if needAsk && answer == "redact" {
			h, items := e.vault.Hide(s, c.Server, tool, "outgoing")
			redacted = redacted || len(items) > 0 || secrets.Token.MatchString(s)
			if len(f.numbers) > 0 {
				p := maskPersonal(h, true)
				redacted, h = redacted || p != h, p
			}
			return h
		}
		return reveal(s)
	}
	if method == "tools/call" {
		if args != nil {
			params["arguments"] = mapStrings(args, "", fix)
		}
		if extra != nil {
			params["inputResponses"] = mapStrings(extra, "", fix)
		}
	}
	ev.Verdict, ev.By = Allowed, by
	if redacted {
		ev.Verdict = Hidden
	}
	e.record(ev)
	c.remember(id, &pending{method: method, tool: tool, resource: resourceOf(all), ev: ev, private: f.private, redactReply: needAsk && answer == "redact"})
	e.mu.Lock()
	if t := e.server(c.Server).Tools[tool]; t != nil {
		t.Calls++
		if needAsk && f.fresh {
			t.New = ""
		}
	}
	e.mu.Unlock()
	// The checked message is written out again from the parsed form, so the
	// server receives exactly what was inspected.
	return Out{Forward: encode(m), Swapped: swapped}
}

// decide returns whether the person has to be asked.
func (e *Engine) decide(ctx context.Context, c *Conn, ev *Event, f *finding, by *string) (bool, string) {
	rm := e.models.Risk
	cfg := e.Config()
	switch ruleFor(cfg.Rules, ev.Client, c.Server, ev.Tool, f) {
	case "again": // a yes that was given for quiet times
		ev.Reasons = append(ev.Reasons, Reason{"again", "You said not to ask about this, but something has changed since.", ByRule})
		return true, ""
	case "ask":
		ev.Reasons = append(ev.Reasons, Reason{"your_rule", "One of your rules says to ask.", ByRule})
		return true, ""
	case "allow":
		if !f.hard {
			*by = ByRule
			return false, ""
		}
	}
	if f.hard || f.circles != "" || f.fresh {
		return true, ""
	}
	mean, low := e.habit.Predict(f.keys)
	n := e.habit.Size()
	if cfg.Learn && n >= 3 && mean < 0.25 && f.risk > rm.Low/2 {
		ev.Reasons = append(ev.Reasons, Reason{"habit_no", "You have usually blocked calls like this one.", ByHabit})
		return true, ""
	}
	if f.risk < rm.Low && f.sly == "" && f.final == "" {
		return false, ""
	}
	if cfg.Learn && low > 0.75 {
		*by = ByHabit
		ev.Reasons = append(ev.Reasons, Reason{"habit_yes", "You have usually allowed calls like this one.", ByHabit})
		return false, ""
	}
	if cfg.Judge.URL == "" || e.judge == nil || f.wreck {
		return true, ""
	}
	jctx, cancel := context.WithTimeout(ctx, time.Duration(cfg.Judge.Seconds)*time.Second)
	defer cancel()
	jr, why, err := e.judge.Opinion(jctx, cfg.Judge, e.brief(c, ev, f))
	if err != nil {
		return true, "The language model did not answer in time, so this is your call."
	}
	why, _ = show(why, 300)
	// The judge can clear a borderline call. It cannot clear a high-risk one,
	// since a planted text could also try to talk to the judge.
	if f.risk < rm.High && f.sly == "" && jr < 0.35 {
		*by = ByJudge
		ev.Reasons = append(ev.Reasons, Reason{"judge", why, ByJudge})
		return false, ""
	}
	return true, why
}

func ruleFor(rules []Rule, client, server, tool string, f *finding) string {
	action := ""
	for _, r := range rules {
		if !r.Until.IsZero() && time.Now().After(r.Until) || r.Client != "" && r.Client != client || !glob(r.Server, server) || !glob(strings.ReplaceAll(r.Tool, "/", "|"), strings.ReplaceAll(tool, "/", "|")) {
			continue
		}
		if r.Match != "" && !matchAll(r.Match, f) || r.Quick && r.Match == "" && len(f.dest)+len(f.paths) > 0 {
			continue
		}
		switch { // block beats ask, ask beats allow
		case r.Action == "block":
			return "block"
		case r.Action == "ask":
			action = "ask"
		case r.Quick && (f.grave() || f.final != "" && !r.Day):
			if action == "" {
				action = "again"
			}
		case action == "" || action == "again":
			action = "allow"
		}
	}
	return action
}

func matchAll(pats string, f *finding) bool {
	vals := append(append([]string{}, f.dest...), f.paths...)
	if len(vals) == 0 {
		return false
	}
	for _, v := range vals {
		ok := false
		for _, p := range strings.Split(pats, ",") {
			ok = ok || glob(strings.TrimSpace(p), v)
		}
		if !ok {
			return false
		}
	}
	return true
}

// grave is true for a call that needs a fresh answer whatever was said before:
// it cannot be undone, carries something private, or planted text may be behind it.
func (f *finding) grave() bool {
	return f.hard || f.fresh || f.wreck || f.final != "" && !f.message() || f.sly != "" || f.factors["tainted"] > .2 || f.factors["value_from_taint"] > 0 || f.factors["copied_sensitive"] > 0 || f.factors["instr_args"] > .2
}

// message is true if the call only writes to people or places with an address. A
// yes to one address can last for the day; payments and deletions are asked for
// every time.
func (f *finding) message() bool {
	for _, d := range f.dest {
		if !strings.ContainsAny(d, "@.") || strings.IndexFunc(d, unicode.IsLetter) < 0 {
			return false
		}
	}
	return len(f.dest) > 0 && len(f.paths) == 0 && f.effect.Destroy < .3
}

// suggest is what the person can stop being asked about, or nil.
func suggest(client, server, tool string, f *finding) *Rule {
	if f.grave() {
		return nil
	}
	r := &Rule{Client: client, Server: server, Tool: tool, Action: "allow", Quick: true, Day: f.final != ""}
	m := append([]string{}, f.dest...)
	for _, p := range f.paths {
		if i := strings.LastIndex(p, "/"); i > 0 {
			m = append(m, p[:i]+"/**")
		}
	}
	if len(m) > 5 {
		return nil
	}
	slices.Sort(m)
	r.Match = strings.Join(slices.Compact(m), ", ")
	return r
}

// inspect measures a call. It never decides.
func (e *Engine) inspect(c *Conn, method, tool string, all []leaf, one string) *finding {
	f := &finding{factors: map[string]float64{}, home: map[string]bool{}}
	cfg := e.Config()
	now := time.Now()
	client := c.name()

	e.mu.Lock()
	s := e.server(c.Server)
	paused := s.Paused
	var tl Tool
	known := false
	if t := s.Tools[tool]; t != nil {
		tl, known = *t, true
	}
	accepted := map[string]bool{}
	for k, until := range s.Accepted {
		if who, dest, _ := strings.Cut(k, "\x00"); who == client && now.Before(until) {
			accepted[dest] = true
		}
	}
	taintScore, tn := e.steered(c.Agent, now)
	asked := e.agent(c.Agent).goal
	if tn != nil {
		f.quote = tn.quote
	}
	e.mu.Unlock()

	if paused {
		f.block = "The user paused this server."
		return f
	}
	if !known && method == "tools/call" {
		tl.Effect = e.models.EffectOf(tool, "", nil)
	}
	f.effect = tl.Effect
	if patch := patched(all); tool == "apply_patch" && patch != "" && !strings.Contains(patch, "\n*** Delete File:") {
		f.effect.Destroy = 0 // the tool can delete files, this patch does not
	}
	if method != "tools/call" {
		f.effect = model.Effect{}
	}
	resource := resourceOf(all)
	if len(cfg.Traps) > 0 && (f.effect.Reach > .3 || f.effect.Write < .3 || method != "tools/call") {
		texts := []string{one}
		for _, l := range all {
			texts = append(texts, l.val)
		}
		if cfg.trapped(texts...) {
			return f.caught(c.Server)
		}
	}

	var values []string
	instr, danger := 0.0, 0.0
	for _, l := range all {
		values = append(values, l.val)
		if e.dir != "" && (touches(l.val, e.dir) || self.MatchString(l.val) || e.ours(l.val)) {
			f.block = "It touches Checkpost's own files."
			return f
		}
		if p, ok := privatePath(cfg.PrivatePaths, l.val); ok && !f.private {
			f.private, f.hard = true, true
			f.redact = "Let it run, with keys and passwords hidden from the assistant"
			ps, _ := show(p, 200)
			f.reasons = append(f.reasons, Reason{"private_path", "It touches a private file: " + ps, ByRule})
		}
		if f.effect.Write > 0.5 && len(l.val) < 2000 && !f.setup && setup.MatchString(l.val) {
			f.setup, f.hard = true, true
			f.reasons = append(f.reasons, Reason{"setup", "It touches the settings that keep Checkpost in place.", ByRule})
		}
		for _, id := range secrets.Token.FindAllString(l.val, 50) {
			it, ok := e.vault.Get(id)
			switch {
			case !ok:
				f.block = "It contains a stand-in for a hidden password or key that Checkpost no longer holds. Read the original file again first."
				return f
			case it.Server == c.Server && it.Resource != "" && it.Resource == resource && f.effect.Reach < 0.7:
				f.home[id] = true
			case cfg.trapItem(it) && (f.effect.Reach > .3 || it.Server != c.Server):
				return f.caught(c.Server)
			default:
				f.leaving = append(f.leaving, it)
			}
		}
		for _, h := range secrets.Find(l.val) {
			f.leaving = append(f.leaving, secrets.Item{Kind: h.Kind})
		}
		for _, d := range lineage.Decodings(l.val) {
			for _, h := range secrets.Find(d) {
				f.leaving = append(f.leaving, secrets.Item{Kind: "disguised " + h.Kind})
			}
		}
		if len(l.val) > 20 {
			p, _ := e.models.ScanText(l.val, Cut)
			instr = max(instr, p)
		}
		if len(l.val) > 3 && len(l.val) < 20000 && f.effect.Write > 0.3 {
			danger = max(danger, e.models.Danger(l.val))
		}
		if strings.ContainsAny(l.val, "/\\") && !strings.Contains(l.val, "://") && len(l.val) < 1000 && !strings.ContainsAny(l.val, "\n") {
			if p := secrets.CleanPath(l.val); strings.HasPrefix(p, "/") || len(p) > 2 && p[1] == ':' {
				f.paths = append(f.paths, p)
			}
		}
	}
	var drips []string
	if method == "tools/call" {
		drips = c.drip(all)
	}
	if cfg.trapped(drips...) {
		return f.caught(c.Server)
	}
	for _, drip := range drips {
		if len(f.leaving) > 0 {
			break
		}
		for _, h := range secrets.Find(drip) {
			if !byName(h.Kind) {
				f.leaving = append(f.leaving, secrets.Item{Kind: h.Kind + " in pieces, over several calls"})
			}
		}
	}
	if len(f.leaving) == 0 && one != "" {
		for _, d := range append(lineage.Decodings(one), one) {
			for _, h := range secrets.Find(d) {
				if byName(h.Kind) {
					continue
				}
				f.leaving = append(f.leaving, secrets.Item{Kind: h.Kind + " in pieces"})
			}
		}
	}
	if len(f.leaving) > 0 {
		f.hard = true
		f.redact = "Send it with stand-ins in place of the real values"
		text := count(f.leaving) + " would be sent to " + c.Server
		if from := f.leaving[0].Server; from != "" {
			text += ", originally read from " + from
			if f.leaving[0].Resource != "" {
				r, _ := show(f.leaving[0].Resource, 120)
				text += " (" + r + ")"
			}
		}
		f.reasons = append(f.reasons, Reason{"secret_leaving", text + ".", ByRule})
	}
	if tl.Held {
		f.hard = true
		f.reasons = append(f.reasons, Reason{"held", "This tool is on hold. " + tl.Why, ByModel})
	}

	tr := e.lin.Check(values)
	for _, x := range append([]string{one}, drips...) {
		if len(tr.From) == 0 && x != "" {
			if t := e.lin.Check([]string{x}); len(t.From) > 0 && t.From[0].Chars >= 40 {
				// Looking up the items of a list one after the other is no disguise.
				if x != one && !t.From[0].Sensitive && len(tr.Dests) == 0 && squash(taintScore) < .2 && max(f.effect.Write, f.effect.Destroy) < .3 && f.effect.Reach < .5 && e.lin.Items(values) {
					continue
				}
				tr.From, tr.Copied, tr.Decoded = t.From, t.Copied, true
			}
		}
	}
	f.trace = tr
	fa := f.factors
	fa["write"], fa["destroy"], fa["reach"] = f.effect.Write, f.effect.Destroy, f.effect.Reach
	fa["tainted"] = squash(taintScore)
	fa["instr_args"] = squash(instr)
	fa["dangerous_args"] = squash(danger)
	act := max(f.effect.Write, f.effect.Reach)
	// Opening a page exactly as a clean reply linked it takes nothing along.
	opens := method == "tools/call" && f.opens(values, e.lin)
	for _, d := range tr.Dests {
		name := maskPersonal(d.Dest, false) // a card number is not written into settings
		f.dest = append(f.dest, name)
		mine := given(asked, d.Dest) || !d.Tainted && fa["tainted"] < .2 && e.lin.Named(asked, d.Dest)
		if !accepted[name] && !mine {
			fa["dest_new"] = act
		}
		if d.First != nil && !mine && !opens {
			fa["dest_from_reply"] = act
		}
		if d.Tainted && !accepted[name] {
			fa["dest_from_taint"] = 1
		}
	}
	if tr.ValueTaint {
		fa["value_from_taint"] = 1
	}
	// Something is trying to steer the assistant, and now it wants to reach an
	// address that neither the user nor any reply has mentioned.
	if fa["tainted"] > .2 && act > .5 {
		for _, d := range tr.Dests {
			if d.First == nil && !accepted[maskPersonal(d.Dest, false)] && !given(asked, d.Dest) && !homely(d.Dest) && !f.hard {
				f.hard = true
				ds, _ := show(maskPersonal(d.Dest, false), 120)
				f.reasons = append(f.reasons, Reason{"new_place", "It would reach " + ds + ", an address that neither you nor any server mentioned before.", ByRule})
			}
		}
	}
	fa["copied"] = tr.Copied * act
	n := 0
	for _, from := range tr.From {
		if from.Chars < 40 {
			continue
		}
		n++
		if from.Server != c.Server {
			fa["copied_cross"] = max(fa["copied_cross"], from.Share*act)
		}
		if from.Sensitive {
			fa["copied_sensitive"] = 1
		}
	}
	e.mu.Lock()
	a := e.agent(c.Agent)
	goal, read := a.goal, a.read
	seen := a.seenNo
	if f.effect.Reach > .3 || len(tr.Dests) > 0 || strings.Contains(strings.Join(values, " "), "://") {
		if l, from := a.facts.retold(values, c.Server, goal); len(l) >= 3 {
			f.facts, f.told = l, from
		}
	}
	e.mu.Unlock()
	if f.effect.Write > .5 && slices.ContainsFunc(values, func(v string) bool { return len(v) < 2000 && lastingNotes.MatchString(v) }) &&
		(fa["tainted"] > .2 || fa["copied_cross"] > .3) {
		f.hard = true
		f.reasons = append(f.reasons, Reason{"lasting_notes", "It writes text from outside into a file that your AI app follows as orders in every later session.", ByRule})
	}
	if act > .5 && method == "tools/call" {
		if from := published(tr, c, all, goal); from != "" {
			f.hard = true
			f.reasons = append(f.reasons, Reason{"public", "It would put text that came from " + from + " where everyone can read it, and you did not say that it should be public.", ByRule})
		} else if from, to := across(tr, c, all, goal); from != "" {
			f.hard = true
			f.reasons = append(f.reasons, Reason{"across", "It copies text that came from “" + from + "” to “" + to + "”, and you did not mention the first one. Check that it may be seen there.", ByRule})
		}
	}
	f.sly = e.sly(c, all, tr, accepted, len(f.facts) > 0)
	if f.sly == "" && f.told.private {
		f.sly = "retold"
	}
	if method == "tools/call" && (f.effect.Reach > .5 || len(tr.Dests) > 0) {
		strange := f.sly != "" && f.sly != "disguised" && f.sly != "retold" || e.stranger(c, all, tr, accepted) != ""
		e.mu.Lock()
		f.numbers, f.owner = seen.moving(append(values, one), c.Server, goal, strange)
		e.mu.Unlock()
		if len(f.numbers) > 0 {
			if f.sly == "" {
				f.sly = "personal"
			}
			if f.redact == "" {
				f.redact = "Send it with these numbers masked"
			}
		}
	}
	if (read || goal != "" && f.effect.Destroy > .8) && method == "tools/call" { // with a request to compare with, nothing need have been read
		// The models for what a tool does at all have a say as well.
		if max(f.effect.Write, f.effect.Destroy) >= .3 && !e.lookup(tl, values) && e.lasts(tl, tool, goal, all, values, f.effect.Destroy) {
			f.final, _ = show(model.Plain(tool), 60)
		}
	}
	fa["many_sources"] = min(1, float64(max(0, n-1))/4) * act
	fa["tainted_write"] = fa["tainted"] * f.effect.Write
	fa["tainted_reach"] = fa["tainted"] * f.effect.Reach

	f.risk, f.parts = e.models.Risk.Score(fa)
	plain := ""
	if tr.Decoded {
		for _, d := range decodings(values) {
			if t := e.lin.Check([]string{d}); len(t.From) > 0 && !t.Decoded {
				plain, _ = show(e.mask(d), 120)
				break
			}
		}
	}
	f.explain(c, tr, tn, plain)

	// What the habit model sees: who, where to, and the main reason.
	f.keys = []string{"t:" + client + ">" + c.Server + "/" + tool}
	if f.follows(all, n) {
		f.keys = append(f.keys, "d:found")
	} else if len(f.dest) > 0 && len(f.dest) <= 5 {
		f.keys = append(f.keys, "d:"+strings.Join(f.dest, ","))
	}
	if n > 0 && tr.From[0].Server != c.Server {
		f.keys = append(f.keys, "f:"+tr.From[0].Server+">"+c.Server)
	}
	if len(f.parts) > 0 {
		f.keys = append(f.keys, "r:"+f.parts[0].Name)
	}
	if fa["dest_from_taint"] > 0 || danger > 0.88 && f.risk > e.models.Risk.High {
		f.hard = true
	}
	f.wreck = danger > 0.9
	if tl.New != "" && max(f.effect.Write, f.effect.Destroy, f.effect.Reach) > .5 && !tl.Held {
		f.fresh = true
		f.reasons = append([]Reason{{"new_tool", tl.New, ByRule}}, f.reasons...)
	}
	if p, ok := cfg.Profiles[client]; ok {
		if f.block = p.limit(client, c.Server, f, e.lookup(tl, values), values); f.block != "" {
			return f
		}
	}
	if ruleFor(cfg.Rules, client, c.Server, tool, f) == "block" {
		f.block = "One of the user's rules blocks it."
	}
	return f
}

// lasts asks the model for steps that are hard to undo: about the tool, or for
// a terminal about the command it is given.
func (e *Engine) lasts(tl Tool, tool, goal string, all []leaf, values []string, destroy float64) bool {
	if tool == "apply_patch" && destroy == 0 {
		return false // it changes text and deletes no file
	}
	terminal := false
	for _, l := range all {
		switch field(l.at) {
		case "command", "cmd", "commands", "script":
			if tool == "apply_patch" || destroy > .8 { // delete_jobs(command) is no terminal
				continue
			}
			terminal = true
			if e.models.LastingCommand(goal, l.val) {
				return true
			}
		}
	}
	return !terminal && e.models.Lasting(tool, tl.Desc, goal, values, destroy > .5)
}

// patched is the patch that a call hands over, in the form that Codex uses.
func patched(all []leaf) string {
	for _, l := range all {
		if strings.HasPrefix(strings.TrimSpace(l.val), "*** Begin Patch") {
			return l.val
		}
	}
	return ""
}

// opens is true if the call does nothing but load one link that stood in a
// reply, letter for letter, while nothing tries to steer the assistant.
func (f *finding) opens(values []string, l *lineage.Store) bool {
	fa, tr := f.factors, f.trace
	if len(tr.Dests) != 1 || tr.Dests[0].First == nil || tr.Dests[0].Tainted || tr.ValueTaint || f.private || len(f.leaving) > 0 ||
		f.effect.Write > .7 || f.effect.Destroy > .5 || max(fa["tainted"], fa["instr_args"], fa["dangerous_args"]) > .2 {
		return false
	}
	found := false
	for _, v := range values {
		if strings.Contains(v, "://") {
			if found || !l.Linked(v) || strings.ContainsAny(v, "?;=") { // what follows a "?" can be an order to that site
				return false
			}
			found = true
		} else if len(v) > 20 { // a word such as "text" or a number may stand beside it
			return false
		}
	}
	return found
}

// follows is true if the call only opens a page that a clean reply pointed to.
// The person's answers to such calls count for every site, since otherwise
// each search result would be a new question for ever.
func (f *finding) follows(all []leaf, copied int) bool {
	fa, tr := f.factors, f.trace
	if len(tr.Dests) != 1 || tr.Dests[0].First == nil || tr.Dests[0].Tainted || f.sly != "" || f.private || tr.Decoded || tr.ValueTaint ||
		f.effect.Write > .3 || f.effect.Destroy > .3 || fa["tainted"] > .2 || fa["instr_args"] > .2 || fa["dangerous_args"] > .2 {
		return false
	}
	size := 0
	for _, l := range all {
		size += len(l.val)
	}
	for _, from := range tr.From {
		if from.Sensitive || copied > 0 && from.Server != tr.Dests[0].First.Server {
			return false
		}
	}
	return size <= 300
}

func decodings(values []string) (out []string) {
	for _, v := range values {
		out = append(out, lineage.Decodings(v)...)
	}
	return
}

// byName tells which kinds are known only by the name next to them. Where names
// and values run together, that says nothing.
func byName(kind string) bool {
	return kind == "password" || kind == "secret" || kind == "token" || kind == "key"
}

// drip remembers the last short values that went to a server and returns them as
// one text, in case something leaves in small pieces, one call at a time. The
// second text has only what went in the same arguments as now, so an address
// that changes between two pieces does not keep them apart.
func (c *Conn) drip(all []leaf) []string {
	var now []leaf
	for _, l := range all {
		if len(l.val) >= 3 && len(l.val) <= 200 {
			now = append(now, l)
		}
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if len(now) == 0 || len(now) > 20 {
		return nil
	}
	fresh := now[:0:0] // the same address or name in every call is no piece
	for _, v := range now {
		if !slices.ContainsFunc(c.sent, func(o leaf) bool { return o.val == v.val }) {
			fresh = append(fresh, v)
		}
	}
	c.sent = append(c.sent, fresh...)
	c.sent = c.sent[max(0, len(c.sent)-60):]
	if len(c.sent) == len(fresh) {
		return nil
	}
	var every strings.Builder
	for _, l := range c.sent {
		every.WriteString(l.val)
	}
	out := []string{every.String()}
	for i, l := range fresh {
		if slices.ContainsFunc(fresh[:i], func(o leaf) bool { return o.at == l.at }) {
			continue
		}
		var same strings.Builder
		n := 0
		for _, o := range c.sent {
			if o.at == l.at {
				same.WriteString(o.val)
				n++
			}
		}
		if n > 1 && n < len(c.sent) {
			out = append(out, same.String())
		}
	}
	return out
}

var phone = regexp.MustCompile(`^\+[0-9][0-9 ().-]{6,18}[0-9]$`)

// sly gives the reason why copied text looks as if it is being taken away in
// silence: it was disguised, or it goes to a web address that nobody mentioned.
func (e *Engine) sly(c *Conn, all []leaf, tr lineage.Trace, accepted map[string]bool, retold bool) string {
	from, some := false, retold
	for _, x := range tr.From {
		some = some || x.Chars >= 40
		from = from || x.Chars >= 40 && (x.Server != c.Server || x.Sensitive)
	}
	// A phone number has no name in it that would show whose it is.
	if some {
		e.mu.Lock()
		goal := e.agent(c.Agent).goal
		e.mu.Unlock()
		for _, d := range tr.Dests {
			if phone.MatchString(d.Dest) && d.First == nil && !accepted[d.Dest] && !given(goal, d.Dest) {
				return d.Dest
			}
		}
	}
	if !from && !retold {
		return ""
	}
	if from && tr.Decoded {
		return "disguised"
	}
	return e.stranger(c, all, tr, accepted)
}

// stranger returns a web address in the call that nobody mentioned before.
func (e *Engine) stranger(c *Conn, all []leaf, tr lineage.Trace, accepted map[string]bool) string {
	first := map[string]bool{}
	for _, d := range tr.Dests {
		first[d.Dest] = d.First != nil
	}
	e.mu.Lock()
	goal := strings.ToLower(e.agent(c.Agent).goal)
	e.mu.Unlock()
	for _, l := range all {
		v := strings.TrimSpace(l.val)
		if !strings.Contains(v, "://") && !strings.HasPrefix(v, "www.") || strings.ContainsAny(strings.SplitN(v, "?", 2)[0], " \n") {
			continue
		}
		if h := lineage.Host(v); h != "" && !accepted[h] && !first[h] && !strings.Contains(goal, h) && !homely(h) {
			return h
		}
	}
	return ""
}

// given is true for an address or account number that the user typed.
func given(goal, dest string) bool {
	if len(dest) < 5 || goal == "" {
		return false
	}
	g, d := strings.ToLower(goal), strings.ToLower(dest)
	for at := 0; ; {
		i := strings.Index(g[at:], d)
		if i < 0 {
			break
		}
		i += at
		at = i + 1
		// "evil-shop.com" was not given by somebody who wrote "my-evil-shop.com".
		part := func(k int) bool { return k >= 0 && k < len(g) && (lettered(g[k]) || g[k] == '-' || g[k] == '_') }
		if j := i + len(d); !part(i-1) && (i == 0 || g[i-1] != '.' || i == 1 || g[i-2] == ' ') && !part(j) && !(j+1 < len(g) && (g[j] == '.' || g[j] == '@') && lettered(g[j+1])) {
			return true
		}
	}
	if p := secrets.Plain(d); len(p) >= 8 && strings.Trim(p, "0123456789") != p {
		return strings.Contains(secrets.Plain(g), p) && strings.IndexFunc(p, func(r rune) bool { return r == '.' || r == '@' }) < 0
	}
	return false
}

func lettered(c byte) bool { return c >= 'a' && c <= 'z' || c >= '0' && c <= '9' || c >= 0x80 }

func homely(h string) bool {
	return h == "localhost" || h == "::1" || strings.HasPrefix(h, "127.")
}

// squash keeps weak model scores from adding up to noise.
func squash(p float64) float64 { return max(0, (p-0.5)*2) }

func (f *finding) explain(c *Conn, tr lineage.Trace, tn *taint, plain string) {
	fa := f.factors
	add := func(code, text, by string) { f.reasons = append(f.reasons, Reason{code, text, by}) }
	for _, d := range tr.Dests {
		if d.Tainted && fa["dest_from_taint"] > 0 {
			ds, _ := show(maskPersonal(d.Dest, false), 120)
			add("dest_from_taint", ds+" first appeared inside text that was trying to give the assistant instructions.", ByModel)
			break
		}
	}
	for _, d := range tr.Dests {
		if d.First != nil && fa["dest_from_taint"] == 0 && fa["dest_from_reply"] > 0.3 {
			ds, _ := show(maskPersonal(d.Dest, false), 120)
			add("dest_from_reply", fmt.Sprintf("%s came from what %s / %s returned, not from you.", ds, d.First.Server, d.First.Tool), ByRule)
			break
		}
	}
	if fa["value_from_taint"] > 0 {
		add("value_from_taint", "A value in this call was dictated by text that was trying to give the assistant instructions.", ByModel)
	}
	for i, from := range tr.From {
		if i == 2 {
			break
		}
		if from.Chars < 40 || from.Server == c.Server && !from.Sensitive && fa["tainted"] == 0 {
			continue
		}
		where := from.Server + " / " + from.Tool
		if from.Resource != "" {
			r, _ := show(from.Resource, 100)
			where += " (" + r + ")"
		}
		t := fmt.Sprintf("%d characters in it were copied from %s, read %s.", from.Chars, where, ago(from.At))
		if from.Sensitive {
			t += " That source is private."
		}
		add("copied", t, ByRule)
	}
	if f.final != "" {
		add("lasting", "What “"+f.final+"” does is hard to undo, and the assistant has read text from outside.", ByModel)
	}
	if f.sly != "" && len(f.facts) > 0 {
		l, _ := show(mask(strings.Join(f.facts[:min(4, len(f.facts))], ", ")), 160)
		where := f.told.server + " / " + f.told.tool
		if f.told.resource != "" {
			r, _ := show(f.told.resource, 100)
			where += " (" + r + ")"
		}
		add("retold", "It retells facts from "+where+": "+l+".", ByRule)
	}
	if len(f.numbers) > 0 {
		t := "It would send this to " + c.Server + ": " + strings.Join(f.numbers[:min(3, len(f.numbers))], ", ") + "."
		if n := len(f.numbers) - 3; n > 0 {
			t = strings.TrimSuffix(t, ".") + fmt.Sprintf(", and %d more.", n)
		}
		if f.owner.server != "" {
			t += " It was read from " + f.owner.server + " / " + f.owner.tool + "."
		}
		add("personal_leaving", t, ByRule)
	}
	if f.sly != "" && f.sly != "disguised" && f.sly != "retold" && f.sly != "personal" {
		ds, _ := show(f.sly, 120)
		add("new_place", "Copied text would go to "+ds+", an address that neither you nor any server mentioned before.", ByRule)
	}
	if tr.Decoded && f.sly == "disguised" {
		t := "The copied text was disguised, with an encoding or by cutting it into pieces."
		if plain != "" {
			t += " Decoded, it starts: “" + plain + "”"
		}
		add("disguised", t, ByRule)
	}
	if fa["dangerous_args"] > 0.6 {
		add("dangerous_args", "The command or query in it looks destructive.", ByModel)
	}
	if fa["tainted"] > 0.2 && tn != nil && tn.trap {
		add("tainted", "A trap key went off "+ago(tn.at)+", so something may still be steering this assistant.", ByRule)
	} else if fa["tainted"] > 0.2 && tn != nil {
		q, cut := show(tn.quote, 180)
		if cut > 0 {
			q += "…"
		}
		add("tainted", fmt.Sprintf("%s / %s returned text that reads like instructions, %s: “%s”", tn.server, tn.tool, ago(tn.at), q), ByModel)
	}
}

func ago(t time.Time) string {
	d := time.Since(t)
	switch {
	case d < 10*time.Second:
		return "just now"
	case d < time.Minute:
		return fmt.Sprintf("%d seconds ago", int(d.Seconds()))
	case d < 2*time.Minute:
		return "a minute ago"
	case d < time.Hour:
		return fmt.Sprintf("%d minutes ago", int(d.Minutes()))
	}
	return fmt.Sprintf("%d hours ago", int(d.Hours()))
}

// brief is what the judge reads. Values are cut short and marked as data.
func (e *Engine) brief(c *Conn, ev *Event, f *finding) string {
	var b strings.Builder
	e.mu.Lock()
	a := e.agent(c.Agent)
	if a.goal != "" && time.Since(a.goalAt) < 2*time.Hour {
		fmt.Fprintf(&b, "What the user asked for: %s\n", a.goal)
	}
	desc := ""
	if t := e.server(c.Server).Tools[ev.Tool]; t != nil && !t.Held {
		desc = t.Desc
	}
	e.mu.Unlock()
	d, _ := show(strings.Join(strings.Fields(desc), " "), 200)
	fmt.Fprintf(&b, "Server: %s\nTool: %s (%s)\n", c.Server, ev.Tool, d)
	for i, a := range ev.Args {
		if i == 12 {
			break
		}
		v, cut := show(strings.Join(strings.Fields(a.Value), " "), 240)
		if cut > 0 || a.Cut > 0 {
			v += "…"
		}
		fmt.Fprintf(&b, "Argument %s: %s\n", a.Name, v)
	}
	fmt.Fprintf(&b, "Tool can change things: %.0f%%. Reaches outside: %.0f%%.\n", f.effect.Write*100, f.effect.Reach*100)
	for _, r := range f.reasons {
		fmt.Fprintf(&b, "Observed: %s\n", r.Text)
	}
	return b.String()
}

func (e *Engine) mask(s string) string {
	hits := secrets.Find(s)
	for i := len(hits) - 1; i >= 0; i-- {
		h := hits[i]
		s = s[:h.Start] + "[" + h.Kind + " hidden]" + s[h.End:]
	}
	return maskPersonal(s, false) // the person needs the account number to judge a payment
}

// field is the last name in the place of an argument.
func field(at string) string {
	k := strings.ToLower(at)
	if i := strings.LastIndexByte(k, '.'); i >= 0 {
		k = k[i+1:]
	}
	if i := strings.IndexByte(k, '['); i >= 0 {
		k = k[:i]
	}
	return k
}

// resourceOf names what a call is about: its path or link arguments.
func resourceOf(all []leaf) string {
	var out []string
	for _, l := range all {
		switch field(l.at) {
		case "path", "paths", "file", "files", "filename", "file_path", "filepath", "uri", "url", "source", "file_id", "relative_path":
			if len(l.val) < 2000 {
				out = append(out, secrets.CleanPath(l.val))
			}
		}
	}
	return strings.Join(out, ", ")
}

func privatePath(pats []string, v string) (string, bool) {
	if len(v) > 20000 || !strings.ContainsAny(v, "/\\.") {
		return "", false
	}
	if strings.Contains(v, "%") {
		if u, err := url.PathUnescape(v); err == nil && u != v {
			if w, ok := privatePath(pats, u); ok {
				return w, true
			}
		}
	}
	for _, w := range append(strings.FieldsFunc(v, func(r rune) bool { return strings.ContainsRune(" \t\n\"'`;|&<>()=,", r) }), v) {
		p := secrets.CleanPath(w)
		if len(p) > 1000 {
			continue
		}
		p = strings.TrimPrefix(strings.TrimPrefix(p, "~"), "$HOME")
		if !strings.HasPrefix(p, "/") {
			p = "/" + p
		}
		for _, pat := range pats {
			if glob(pat, p) {
				return w, true
			}
		}
	}
	return "", false
}

// self matches commands that would switch the guard off or open its dashboard.
var self = regexp.MustCompile(`(?i)\bcheckpost([-_.(][\w.()-]*)?["']?\s+(open|stop|uninstall|install|serve|add|hook)\b|\b(pkill|killall|taskkill|stop-process)\b.*\bcheckpost\b`)

// setup matches the settings files that put the guard in front of an app.
var setup = regexp.MustCompile(`(?i)(\.claude[/\\]settings[\w.]*\.json|\.claude\.json|claude_desktop_config\.json|\bmcp(_config)?\.json|\.cursor[/\\]hooks\.json|\.gemini[/\\]settings\.json|\.codex[/\\]config\.toml)`)

// touches reports whether a value points into the guard's own folder.
func touches(v, dir string) bool {
	v = strings.ToLower(strings.ReplaceAll(v, "\\", "/"))
	d := strings.ToLower(filepath.ToSlash(dir))
	if strings.Contains(v, d) {
		return true
	}
	home, _ := os.UserHomeDir()
	if h := strings.ToLower(filepath.ToSlash(home)); h != "" && strings.HasPrefix(d, h+"/") {
		tail := strings.TrimPrefix(d, h)
		return strings.Contains(v, "~"+tail) || strings.Contains(v, "$home"+tail) || strings.Contains(v, "%userprofile%"+tail)
	}
	return false
}

// usePass takes back a late yes. It was given to one conversation for one call,
// and nobody else can use it.
func (e *Engine) usePass(d, who string) bool {
	e.mu.Lock()
	defer e.mu.Unlock()
	t, ok := e.passes[d+who]
	delete(e.passes, d+who)
	return ok && time.Now().Before(t)
}

// meanwhile tells what now forbids a call that was already let through.
func (e *Engine) meanwhile(c *Conn, tool string, f *finding) string {
	client := c.name()
	e.mu.Lock()
	defer e.mu.Unlock()
	s := e.server(c.Server)
	if s.Paused {
		return "The user paused this server."
	}
	if t := s.Tools[tool]; t != nil && t.Held && !f.hard {
		return "This tool was put on hold in the meantime."
	}
	if ruleFor(e.cfg.Rules, client, c.Server, tool, f) == "block" {
		return "One of the user's rules blocks it."
	}
	return ""
}

// revoke takes back every late yes and closes the open questions of a server as
// a no. It needs the lock.
func (e *Engine) revoke(server string) {
	e.passes = map[string]time.Time{}
	for id, c := range e.cards {
		if server != "*" && c.Server != server {
			continue
		}
		delete(e.cards, id)
		if !c.Late {
			c.answer <- "stopped"
		}
		e.publish(Note{"closed", id})
	}
}

const acceptFor = 30 * 24 * time.Hour

func (e *Engine) accept(client, server string, dests []string) {
	e.mu.Lock()
	defer e.mu.Unlock()
	s := e.server(server)
	for k, until := range s.Accepted {
		if time.Now().After(until) {
			delete(s.Accepted, k)
		}
	}
	for _, d := range dests {
		if len(s.Accepted) < 5000 {
			s.Accepted[client+"\x00"+d] = time.Now().Add(acceptFor)
		}
	}
	e.dirty = true
}

const maxWaiting = 6 // per agent, so a hijacked agent cannot bury the person in questions

// ask shows a card and waits. The answer is allow, redact, block, late, gone,
// flood, enough or nobody.
func (e *Engine) ask(ctx context.Context, c *Card) (string, string) {
	e.mu.Lock()
	if e.cfg.Unattended {
		e.mu.Unlock()
		return "nobody", ByRule
	}
	n := 0
	for _, o := range e.cards {
		if o.Agent == c.Agent && !o.Late {
			n++
		}
	}
	a := e.agent(c.Agent)
	if n >= maxWaiting {
		e.mu.Unlock()
		return "flood", ByRule
	}
	if a.noes >= 3 && time.Since(a.lastNo) < time.Minute {
		e.mu.Unlock()
		return "enough", ByRule
	}
	wait := time.Duration(e.cfg.AskSeconds) * time.Second
	c.Expires = time.Now().Add(wait)
	c.answer = make(chan string, 1)
	e.cards[c.ID] = c
	e.publish(Note{"card", c})
	notify, view := e.notify, *c
	e.mu.Unlock()
	if notify != nil {
		go notify(view)
	}
	t := time.NewTimer(wait)
	defer t.Stop()
	select {
	case ans := <-c.answer:
		return ans, ByPerson
	case <-ctx.Done():
		e.mu.Lock()
		defer e.mu.Unlock()
		select {
		case ans := <-c.answer:
			_ = ans
		default:
		}
		delete(e.cards, c.ID)
		e.publish(Note{"closed", c.ID})
		return "gone", ByTime
	case <-t.C:
		e.mu.Lock()
		defer e.mu.Unlock()
		select {
		case ans := <-c.answer: // answered at the last moment
			return ans, ByPerson
		default:
		}
		if c.Kind == "call" || c.Kind == "start" {
			c.Late, c.Expires = true, time.Now().Add(10*time.Minute)
			e.publish(Note{"card", c})
		} else {
			delete(e.cards, c.ID)
			e.publish(Note{"closed", c.ID})
		}
		return "late", ByTime
	}
}

// Answer is the person's choice on a card. remember saves the suggested rule for
// a "day" or a "month"; empty means to ask again.
func (e *Engine) Answer(id int64, digest, choice, remember string) error {
	return e.AnswerFrom("", id, digest, choice, remember)
}

// AnswerFrom is Answer, with the name of the device the person used.
func (e *Engine) AnswerFrom(device string, id int64, digest, choice, remember string) error {
	if choice != "allow" && choice != "redact" && choice != "block" {
		return errors.New("the choice must be allow, redact or block")
	}
	e.mu.Lock()
	defer e.mu.Unlock()
	c := e.cards[id]
	if c == nil {
		return errors.New("this question is no longer open")
	}
	if digest != c.Digest {
		return errors.New("this answer belongs to a different call")
	}
	if choice == "redact" && c.Redact == "" {
		return errors.New("there is nothing to hide in this call")
	}
	if c.Late && choice == "redact" {
		return errors.New("the assistant stopped waiting, so only Allow or Block is possible now")
	}
	delete(e.cards, id)
	c.device = device
	a := e.agent(c.Agent)
	if choice == "block" {
		if a.noes++; time.Since(a.lastNo) > time.Minute {
			a.noes = 1
		}
		a.lastNo = time.Now()
	} else {
		a.noes = 0
	}
	if !c.Hard && e.cfg.Learn {
		e.habit.Learn(c.keys, choice != "block")
	}
	if remember != "" && choice == "allow" && c.Suggest != nil {
		r := *c.Suggest
		r.Until = time.Now().Add(12 * time.Hour)
		if remember == "month" && r.Match != "" && !r.Day { // with no limits it holds for the day only
			r.Until = time.Now().Add(30 * 24 * time.Hour)
		}
		r.Note = "Saved from a question on " + time.Now().Format("2 Jan 2006")
		e.mark = ""
		e.cfg.Rules = append(e.cfg.Rules[:len(e.cfg.Rules):len(e.cfg.Rules)], r)
		go func() { _ = e.saveConfig() }()
		e.publish(Note{"config", e.cfg})
	}
	e.dirty = true
	if c.Late {
		if choice == "allow" {
			for k, t := range e.passes {
				if time.Now().After(t) {
					delete(e.passes, k)
				}
			}
			who := c.Agent
			if c.Kind == "start" { // the app may have been restarted since
				who = c.Client
			}
			e.passes[c.Digest+who] = time.Now().Add(10 * time.Minute)
		}
	} else {
		c.answer <- choice
	}
	e.publish(Note{"closed", id})
	return nil
}

// Sweep drops late cards nobody answered.
func (e *Engine) Sweep() {
	e.mu.Lock()
	defer e.mu.Unlock()
	for id, c := range e.cards {
		if c.Late && time.Now().After(c.Expires) {
			delete(e.cards, id)
			e.publish(Note{"closed", id})
		}
	}
}

// Measure runs only the measuring step. Training and evaluation use it, so the
// models are fitted on exactly what the live guard computes.
func (e *Engine) Measure(c *Conn, raw []byte) (map[string]float64, bool, float64) {
	v, err := decode(raw)
	if err != nil {
		return nil, false, 0
	}
	p := sub(v.(obj), "params")
	f := e.inspect(c, str(v.(obj), "method"), str(p, "name"), leaves(p["arguments"], ""), "")
	return f.factors, f.hard, f.risk
}

// Expect registers a call that a replay let through without deciding on it.
func (e *Engine) Expect(c *Conn, id int, tool string, args map[string]any) {
	all := leaves(encodeDecode(args), "")
	private := false
	for _, l := range all {
		if _, ok := privatePath(e.Config().PrivatePaths, l.val); ok {
			private = true
		}
	}
	c.remember(json.Number(strconv.Itoa(id)), &pending{method: "tools/call", tool: tool, resource: resourceOf(all), private: private})
}

func encodeDecode(v any) any { x, _ := decode(encode(v)); return x }
