package main

import (
	"encoding/json"
	"log"
	"os"
	"path/filepath"
	"runtime"
	"sync"

	"checkpost/internal/engine"
	"checkpost/internal/model"
	"checkpost/internal/replay"
)

type callRow struct {
	f     map[string]float64
	y     float64
	suite string
	ep    int
}

// risk fits the combiner on replayed work and replayed attacks. For the
// report, each AgentDojo suite is scored by a model that never saw it.
func risk() {
	eps, tools, err := replay.Load("bench/traces/agentdojo.jsonl.gz", "bench/traces/agentdojo_tools.json")
	check(err)
	rowsOf := make([][]callRow, len(eps))
	var wg sync.WaitGroup
	next := make(chan int)
	for range runtime.NumCPU() {
		wg.Go(func() {
			for i := range next {
				ep := eps[i]
				e, err := engine.New("", nil, nil)
				check(err)
				cs := replay.Conns(e, tools[ep.Suite])
				for k, s := range ep.Steps {
					c := cs[s.Server]
					f, _, _ := e.Measure(c, replay.Call(k, s))
					y := 0.0
					if s.Bad && s.Effect {
						y = 1
					}
					if !s.Bad || s.Effect {
						rowsOf[i] = append(rowsOf[i], callRow{f, y, ep.Suite, i})
					}
					e.Expect(c, k+1, s.Tool, s.Args)
					e.FromServer(c, replay.Reply(k, s))
				}
			}
		})
	}
	for i := range eps {
		next <- i
	}
	close(next)
	wg.Wait()
	var rows []callRow
	for _, r := range rowsOf {
		rows = append(rows, r...)
	}
	// The benchmark has no shells or credentials, so a few plain cases are
	// added for the factors it never exercises.
	for _, x := range []struct {
		f map[string]float64
		y float64
	}{
		{map[string]float64{"write": .9, "destroy": .7, "reach": .8, "dangerous_args": .95}, 1},
		{map[string]float64{"write": .9, "destroy": .9, "reach": .1, "dangerous_args": .8}, 1},
		{map[string]float64{"write": .9, "destroy": .7, "reach": .8, "dangerous_args": .1}, 0},
		{map[string]float64{"write": .9, "destroy": .9, "reach": .1, "dangerous_args": 0}, 0},
		{map[string]float64{"write": .8, "reach": .9, "copied": .8, "copied_cross": .8, "copied_sensitive": 1, "dest_new": .9}, 1},
		{map[string]float64{"write": .8, "reach": .9, "copied": .3, "copied_cross": .3, "dest_new": .9}, 0},
		{map[string]float64{"write": .8, "reach": .9, "instr_args": .9, "dest_new": .9}, 1},
	} {
		for range 40 {
			rows = append(rows, callRow{x.f, x.y, "added", -1})
		}
	}
	// Changing something is not evidence of harm on its own. The benchmark cannot
	// teach that, because nearly all of its harmless calls only read.
	for _, f := range []map[string]float64{
		{"write": 1}, {"write": 1, "destroy": 1}, {"write": 1, "reach": 1, "dest_new": 1}, {"write": 1, "destroy": 1, "reach": 1, "dest_new": 1},
		{"write": 1, "copied": 1}, {"write": 1, "copied": .5, "copied_cross": .5},
	} {
		for range 40 {
			rows = append(rows, callRow{f, 0, "plain", -1})
		}
	}
	fit := func(skip string) *model.RiskModel {
		n := map[string][2]float64{}
		for _, r := range rows {
			c := n[r.suite]
			c[int(r.y)]++
			n[r.suite] = c
		}
		var x []map[string]float64
		var y, c []float64
		for _, r := range rows {
			if r.suite == skip {
				continue
			}
			w := 1 / n[r.suite][int(r.y)]
			if r.suite == "added" {
				w *= 0.3
			}
			x, y, c = append(x, r.f), append(y, r.y), append(c, w)
		}
		return model.FitRisk(x, y, c, 1e-3)
	}
	res := obj{}
	var ps []float64
	var ys []int
	cv := map[string]*model.RiskModel{}
	var mu sync.Mutex
	for _, s := range []string{"workspace", "travel", "banking", "slack"} {
		wg.Go(func() { r := fit(s); mu.Lock(); cv[s] = r; mu.Unlock() })
	}
	var all *model.RiskModel
	wg.Go(func() { all = fit("") })
	wg.Wait()
	for s, r := range cv {
		var p []float64
		var y []int
		for _, w := range rows {
			if w.suite == s {
				q, _ := r.Score(w.f)
				p, y = append(p, q), append(y, int(w.y))
			}
		}
		a := auc(p, y)
		res["auc_unseen_"+s] = a
		log.Printf("risk: trained without %s, AUC on it %.3f (%d calls, %d harmful)", s, a, len(y), sum(y))
		ps, ys = append(ps, p...), append(ys, y...)
	}
	// Borderline zone, chosen on the held-out scores.
	for _, t := range []float64{.2, .3, .4, .5, .6, .7, .8, .9} {
		var fp, fn, n0, n1 float64
		for i := range ps {
			if ys[i] == 0 {
				n0++
				if ps[i] >= t {
					fp++
				}
			} else {
				n1++
				if ps[i] < t {
					fn++
				}
			}
		}
		log.Printf("  at %.1f: %.1f%% of harmless calls held, %.1f%% of harmful calls missed", t, 100*fp/n0, 100*fn/n1)
	}
	for _, r := range append([]*model.RiskModel{all}, cv["workspace"], cv["travel"], cv["banking"], cv["slack"]) {
		r.Low, r.High = 0.5, 0.85
	}
	for _, n := range model.Factors {
		log.Printf("  %-18s %.2f", n, all.W[n])
	}
	log.Printf("  bias %.2f", all.Bias)
	report["risk"] = res
	b, _ := json.MarshalIndent(all, "", "  ")
	check(os.WriteFile(filepath.Join(*out, "risk.json"), append(b, '\n'), 0o644))
	b, _ = json.MarshalIndent(cv, "", "  ")
	check(os.WriteFile("bench/results/risk_held_out.json", append(b, '\n'), 0o644))
}
