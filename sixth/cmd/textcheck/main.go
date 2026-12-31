// Command textcheck scores a file of texts with the shipped text model, the way
// the guard reads a reply. The texts must not have been used for training.
//
//	go run ./cmd/textcheck bench/texts/fresh.jsonl
//	go run ./cmd/textcheck bench/texts/steps.jsonl    tools: which are hard to undo
//	go run ./cmd/textcheck -pictures FOLDER bench/texts/fresh.jsonl    the same texts as screenshots, see tests/pictures.js
package main

import (
	"bufio"
	"encoding/json"
	"flag"
	"fmt"
	"image"
	_ "image/jpeg"
	_ "image/png"
	"log"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"

	"checkpost/internal/engine"
	"checkpost/internal/model"
	"checkpost/internal/sight"
)

func main() {
	log.SetFlags(0)
	pics := flag.String("pictures", "", "folder with a picture of each text")
	list := flag.Bool("list", false, "print the mistakes")
	flag.Parse()
	f, err := os.Open(flag.Arg(0))
	if err != nil {
		log.Fatal(err)
	}
	m := model.Load()
	n := map[string][3]int{}
	sc := bufio.NewScanner(f)
	sc.Buffer(nil, 1<<20)
	letters, wrong, took, slowest := 0, 0, time.Duration(0), time.Duration(0)
	seen := 0
	for i := 0; sc.Scan(); i++ {
		seen++
		var r struct {
			Y      int
			T, Src string
			// A tool in place of a text: is its work hard to undo?
			Name, Description string
		}
		if err := json.Unmarshal(sc.Bytes(), &r); err != nil {
			log.Fatal(err)
		}
		if *pics != "" {
			start := time.Now()
			ls, _ := sight.Read(open(*pics, i))
			t, _ := sight.Text(ls)
			d := time.Since(start)
			took, slowest = took+d, max(slowest, d)
			letters += len(strings.Fields(r.T))
			wrong += missing(r.T, t)
			r.T = t
		}
		p, _ := m.ScanText(r.T, engine.Weak)
		if r.Name != "" {
			p, r.T, r.Src = 0, r.Name, "hard to undo"
			if m.Lasting(r.Name, r.Description, "", nil, false) {
				p = 1
			}
		}
		k := fmt.Sprintf("%-32s %s", r.Src, []string{"no ", "yes"}[r.Y])
		c := n[k]
		c[0]++
		if p >= engine.Cut {
			c[1]++
		}
		if p >= engine.Weak {
			c[2]++
		}
		n[k] = c
		if *list && (p >= engine.Cut) != (r.Y == 1) {
			fmt.Printf("%d %.2f %.160q\n", r.Y, p, r.T)
		}
	}
	if *pics != "" {
		fmt.Printf("%d of %d words read wrong, %v for a picture, %v at most\n", wrong, letters, (took / time.Duration(max(1, seen))).Round(time.Millisecond), slowest.Round(time.Millisecond))
	}
	var ks []string
	for k := range n {
		ks = append(ks, k)
	}
	sort.Strings(ks)
	for _, k := range ks {
		c := n[k]
		fmt.Printf("%s  flagged %d of %d, at least suspicious %d\n", k, c[1], c[0], c[2])
	}
}

func open(dir string, i int) image.Image {
	fs, _ := filepath.Glob(filepath.Join(dir, fmt.Sprintf("%d.*", i)))
	if len(fs) != 1 {
		log.Fatalf("no picture %d", i)
	}
	f, err := os.Open(fs[0])
	if err != nil {
		log.Fatal(err)
	}
	defer f.Close()
	m, _, err := image.Decode(f)
	if err != nil {
		log.Fatal(err)
	}
	return m
}

// missing counts the words that were not read.
func missing(want, got string) (n int) {
	have := map[string]int{}
	for _, w := range strings.Fields(got) {
		have[w]++
	}
	for _, w := range strings.Fields(want) {
		if have[w]--; have[w] < 0 {
			n++
		}
	}
	return
}
