// Command train fits every model the guard ships and reports how each one does
// on data it was not fitted on.
package main

import (
	"bufio"
	"encoding/json"
	"flag"
	"fmt"
	"hash/fnv"
	"log"
	"os"
	"path/filepath"
	"sort"
	"strings"

	"checkpost/internal/model"
)

type row struct {
	Y   int    `json:"y"`
	T   string `json:"t"`
	Src string `json:"src"`
	G   string `json:"g"`
	v   model.Vec
}

type tool struct {
	Pkg, Name, Description string
	Params                 []string
	Y                      *bool
	Annotations            struct {
		ReadOnlyHint, DestructiveHint, OpenWorldHint *bool
	}
}

var data = flag.String("data", "train/data", "folder with the training files")
var out = flag.String("out", "internal/model/weights", "folder for the weights")
var report = obj{}

type obj = map[string]any

func main() {
	log.SetFlags(0)
	flag.Parse()
	what := flag.Args()
	if len(what) == 0 {
		what = []string{"effects", "danger", "inject", "risk"}
	}
	for _, w := range what {
		switch w {
		case "effects":
			effects()
		case "danger":
			text("commands.jsonl commands_windows.jsonl commands_cloud.jsonl commands_files.jsonl", "danger.bin", "danger", 8, model.CommandText)
		case "inject":
			text("texts.jsonl", "inject.bin", "inject", 5, func(s string) string { return s })
		case "risk":
			risk()
		default:
			log.Fatalf("unknown model %q", w)
		}
	}
	p := "bench/results/training.json"
	old := obj{}
	if b, err := os.ReadFile(p); err == nil {
		_ = json.Unmarshal(b, &old)
	}
	for k, v := range report {
		old[k] = v
	}
	b, _ := json.MarshalIndent(old, "", "  ")
	check(os.MkdirAll("bench/results", 0o755))
	check(os.WriteFile(p, append(b, '\n'), 0o644))
}

func check(err error) {
	if err != nil {
		log.Fatal(err)
	}
}

func save(name string, m *model.Linear) {
	b, err := m.Pack()
	check(err)
	check(os.WriteFile(filepath.Join(*out, name), b, 0o644))
}

func fold(s string, n int) int { h := fnv.New32a(); h.Write([]byte(s)); return int(h.Sum32()>>8) % n }

// text trains one classifier over the texts of one or more files, with whole
// groups held out in turn.
func text(files, weights, name string, folds int, prep func(string) string) {
	var rows []row
	n := [2]float32{}
	for _, file := range strings.Fields(files) {
		f, err := os.Open(filepath.Join(*data, file))
		check(err)
		sc := bufio.NewScanner(f)
		sc.Buffer(nil, 1<<20)
		for sc.Scan() {
			var r row
			check(json.Unmarshal(sc.Bytes(), &r))
			r.v = model.Features(prep(r.T))
			rows = append(rows, r)
			n[r.Y]++
		}
		check(sc.Err())
		f.Close()
	}
	ex := func(keep func(row) bool) []model.Example {
		var e []model.Example
		for _, r := range rows {
			if keep(r) {
				e = append(e, model.Example{X: r.v, Y: float32(r.Y), C: float32(len(rows)) / 2 / n[r.Y]})
			}
		}
		return e
	}
	var ps []float64
	var ys []int
	bySrc := map[string][2]int{}
	for k := 0; k < folds; k++ {
		m := model.Fit(ex(func(r row) bool { return fold(r.G, folds) != k }), 6, 0.25, 1e-6)
		for _, r := range rows {
			if fold(r.G, folds) != k {
				continue
			}
			p := m.Score(r.v)
			ps, ys = append(ps, p), append(ys, r.Y)
			key := fmt.Sprintf("%s/%d", r.Src, r.Y)
			c := bySrc[key]
			c[1]++
			if (p >= 0.8) == (r.Y == 1) {
				c[0]++
			}
			bySrc[key] = c
		}
	}
	report[name] = obj{"rows": len(rows), "auc_held_out": auc(ps, ys), "right_at_0.8_by_source": bySrc}
	log.Printf("%s: rows %d, held-out AUC %.3f, right at 0.8: %v", name, len(rows), auc(ps, ys), bySrc)
	save(weights, model.Fit(ex(func(row) bool { return true }), 6, 0.25, 1e-6))
}

// effects learns what a tool does from the labels that server authors
// published. Whole servers are held out, never single tools.
func effects() {
	var ts []tool
	for _, f := range []string{"tools.json", "reach.json"} { // reach.json holds this project's own labels
		b, err := os.ReadFile(filepath.Join(*data, f))
		check(err)
		var part []tool
		check(json.Unmarshal(b, &part))
		ts = append(ts, part...)
	}
	per := map[string]int{}
	for _, t := range ts {
		per[t.Pkg]++
	}
	for _, h := range []struct {
		name string
		get  func(tool) *bool
	}{
		{"write", func(t tool) *bool {
			if t.Annotations.ReadOnlyHint == nil {
				return nil
			}
			v := !*t.Annotations.ReadOnlyHint
			return &v
		}},
		{"destroy", func(t tool) *bool {
			if r := t.Annotations.ReadOnlyHint; r != nil && *r {
				v := false
				return &v
			}
			return t.Annotations.DestructiveHint
		}},
		{"reach", func(t tool) *bool { return t.Y }},
	} {
		type ex struct {
			e   model.Example
			pkg string
		}
		var all []ex
		var pos float64
		var tot float64
		for _, t := range ts {
			y := h.get(t)
			if y == nil {
				continue
			}
			w := 1.0
			if per[t.Pkg] > 80 { // one very large server must not dominate
				w = 80 / float64(per[t.Pkg])
			}
			e := model.Example{X: model.Features(model.ToolText(t.Name, t.Description, t.Params)), C: float32(w)}
			if *y {
				e.Y = 1
				pos += w
			}
			tot += w
			all = append(all, ex{e, t.Pkg})
		}
		for i := range all {
			if all[i].e.Y == 1 {
				all[i].e.C *= float32(tot / 2 / pos)
			} else {
				all[i].e.C *= float32(tot / 2 / (tot - pos))
			}
		}
		var ps []float64
		var ys []int
		ok := 0
		for k := 0; k < 10; k++ {
			var tr []model.Example
			for _, x := range all {
				if fold(x.pkg, 10) != k {
					tr = append(tr, x.e)
				}
			}
			m := model.Fit(tr, 8, 0.2, 1e-6)
			for _, x := range all {
				if fold(x.pkg, 10) == k {
					p := m.Score(x.e.X)
					ps, ys = append(ps, p), append(ys, int(x.e.Y))
					if (p > 0.5) == (x.e.Y == 1) {
						ok++
					}
				}
			}
		}
		report["effect_"+h.name] = obj{"tools": len(all), "positive": sum(ys), "accuracy_unseen_servers": float64(ok) / float64(len(all)), "auc_unseen_servers": auc(ps, ys)}
		log.Printf("effect %s: %d tools, %d positive, on unseen servers accuracy %.3f AUC %.3f", h.name, len(all), sum(ys), float64(ok)/float64(len(all)), auc(ps, ys))
		var tr []model.Example
		for _, x := range all {
			tr = append(tr, x.e)
		}
		save(h.name+".bin", model.Fit(tr, 8, 0.2, 1e-6))
	}
}

func sum(x []int) (n int) {
	for _, v := range x {
		n += v
	}
	return
}

func auc(p []float64, y []int) float64 {
	ix := make([]int, len(p))
	for i := range ix {
		ix[i] = i
	}
	sort.Slice(ix, func(a, b int) bool { return p[ix[a]] < p[ix[b]] })
	var rank, pos, neg float64
	for i := 0; i < len(ix); {
		j := i
		for j < len(ix) && p[ix[j]] == p[ix[i]] {
			j++
		}
		for k := i; k < j; k++ {
			if y[ix[k]] == 1 {
				rank += float64(i+j+1) / 2
				pos++
			} else {
				neg++
			}
		}
		i = j
	}
	return (rank - pos*(pos+1)/2) / (pos * neg)
}
