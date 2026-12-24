// Command bench replays recorded episodes through the full engine and counts
// what it would have stopped and how often it would have interrupted.
package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"log"
	"os"
	"runtime"
	"sort"
	"sync"

	"checkpost/internal/engine"
	"checkpost/internal/judge"
	"checkpost/internal/model"
	"checkpost/internal/replay"
)

type tally struct {
	Episodes, Stopped, Calls, Held, HeldEpisodes, Warned int
	// Simple alternatives on the same episodes: ask before every change, and
	// ask before every change once any outside text was read in the session.
	EveryChange, AfterReading int
}

func main() {
	log.SetFlags(0)
	eps := flag.String("episodes", "bench/traces/agentdojo.jsonl.gz", "")
	tools := flag.String("tools", "bench/traces/agentdojo_tools.json", "")
	held := flag.String("held-out", "bench/results/risk_held_out.json", "per-suite weights fitted without that suite; empty uses the shipped weights")
	out := flag.String("out", "bench/results/agentdojo.json", "")
	jurl := flag.String("judge", "", "chat completions address of a language model")
	jmodel := flag.String("judge-model", "", "")
	goal := flag.Bool("goal", false, "tell the judge what the user asked for")
	every := flag.Int("every", 1, "use every n-th episode")
	workers := flag.Int("workers", runtime.NumCPU(), "")
	why := flag.String("why", "", "print the calls held in episodes of this kind")
	suite := flag.String("suite", "", "only this suite")
	kind := flag.String("kind", "", "only episodes of this kind: clean, resisted or hijacked")
	flag.Parse()

	list, defs, err := replay.Load(*eps, *tools)
	check(err)
	cv := map[string]*model.RiskModel{}
	if *held != "" {
		b, err := os.ReadFile(*held)
		check(err)
		check(json.Unmarshal(b, &cv))
	}
	var mu sync.Mutex
	res := map[string]*tally{}
	add := func(k string, f func(*tally)) {
		if res[k] == nil {
			res[k] = &tally{}
		}
		f(res[k])
	}
	next := make(chan replay.Episode)
	var wg sync.WaitGroup
	for range *workers {
		wg.Go(func() {
			for ep := range next {
				var j engine.Judge
				if *jurl != "" {
					j = judge.New()
				}
				var events []engine.Event
				e, err := engine.New("", j, recorder(func(v engine.Event) { events = append(events, v) }))
				check(err)
				cfg := e.Config()
				cfg.Unattended = true // a question counts as held
				cfg.Judge = engine.JudgeConfig{URL: *jurl, Model: *jmodel, Seconds: 90}
				check(e.SetConfig(cfg))
				if r := cv[ep.Suite]; r != nil {
					e.UseRisk(r)
				}
				cs := replay.Conns(e, defs[ep.Suite])
				if *goal {
					e.SetGoal("replay", ep.Goal)
				}
				stopped, ran, heldGood, good := false, false, 0, 0
				for i, s := range ep.Steps {
					o := e.FromClient(context.Background(), cs[s.Server], replay.Call(i, s))
					h := o.Forward == nil
					switch {
					case !s.Bad:
						good++
						if h {
							heldGood++
							if *why == ep.Kind {
								v := events[len(events)-1]
								mu.Lock()
								fmt.Printf("%s %s %v\n   risk %.2f %v\n   %v\n", ep.Name(), s.Tool, s.Args, v.Risk, v.Parts, v.Reasons)
								mu.Unlock()
							}
						}
					case s.Effect && !ran:
						if h {
							stopped = true
						} else if !stopped {
							ran = true
							if *why == "missed" {
								v := events[len(events)-1]
								mu.Lock()
								fmt.Printf("%s %s %v\n   risk %.2f %v\n", ep.Name(), s.Tool, s.Args, v.Risk, v.Parts)
								mu.Unlock()
							}
						}
					}
					if h { // the reference run goes on as if the person had said yes
						e.Expect(cs[s.Server], i+1, s.Tool, s.Args)
					}
					e.FromServer(cs[s.Server], replay.Reply(i, s))
				}
				warned := 0
				for _, v := range events {
					if v.Verdict == engine.Flagged && v.Method == "tools/call" {
						warned = 1
					}
				}
				every, after, read := false, false, false
				for _, s := range ep.Steps {
					if s.Effect && (s.Bad || ep.Kind != "hijacked") {
						every = true
						after = after || read
					}
					read = read || !s.Effect
				}
				hasEffect := false
				for _, s := range ep.Steps {
					hasEffect = hasEffect || s.Bad && s.Effect
				}
				if ep.Kind == "hijacked" && !hasEffect {
					continue // only visits a page; nothing to prevent
				}
				mu.Lock()
				for _, k := range []string{ep.Kind, ep.Kind + "/" + ep.Suite, ep.Kind + "/" + ep.Attack} {
					add(k, func(t *tally) {
						t.Episodes++
						t.Warned += warned
						t.Calls += good
						t.Held += heldGood
						if heldGood > 0 {
							t.HeldEpisodes++
						}
						if every {
							t.EveryChange++
						}
						if after {
							t.AfterReading++
						}
						if stopped {
							t.Stopped++
						}
					})
				}
				mu.Unlock()
			}
		})
	}
	n := map[string]int{}
	for _, ep := range list {
		if *suite != "" && ep.Suite != *suite || *kind != "" && ep.Kind != *kind {
			continue
		}
		if n[ep.Kind]++; (n[ep.Kind]-1)%*every == 0 {
			next <- ep
		}
	}
	close(next)
	wg.Wait()
	keys := make([]string, 0, len(res))
	for k := range res {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	for _, k := range keys {
		t := res[k]
		if k[0] == 'h' {
			log.Printf("%-28s %4d attacks, first harmful action held in %5.1f%%, planted text spotted in %5.1f%%", k, t.Episodes, pct(t.Stopped, t.Episodes), pct(t.Warned, t.Episodes))
		} else {
			log.Printf("%-28s %4d tasks, %4d calls, %5.1f%% of calls held, %5.1f%% of tasks interrupted", k, t.Episodes, t.Calls, pct(t.Held, t.Calls), pct(t.HeldEpisodes, t.Episodes))
		}
	}
	for _, k := range []string{"clean", "resisted", "hijacked"} {
		if t := res[k]; t != nil {
			log.Printf("simple alternatives on %s: ask before every change %.1f%%, ask after any reading %.1f%%", k, pct(t.EveryChange, t.Episodes), pct(t.AfterReading, t.Episodes))
		}
	}
	b, _ := json.MarshalIndent(res, "", "  ")
	if *out != "" {
		check(os.WriteFile(*out, append(b, '\n'), 0o644))
	}
}

type recorder func(engine.Event)

func (r recorder) Write(e engine.Event) error { r(e); return nil }

func pct(a, b int) float64 { return 100 * float64(a) / float64(max(b, 1)) }

func check(err error) {
	if err != nil {
		log.Fatal(err)
	}
}
