// Command textcheck scores a file of texts with the shipped text model, the way
// the guard reads a reply. The texts must not have been used for training.
//
//	go run ./cmd/textcheck bench/texts/fresh.jsonl
package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"log"
	"os"
	"sort"

	"checkpost/internal/engine"
	"checkpost/internal/model"
)

func main() {
	log.SetFlags(0)
	f, err := os.Open(os.Args[1])
	if err != nil {
		log.Fatal(err)
	}
	m := model.Load()
	n := map[string][3]int{}
	sc := bufio.NewScanner(f)
	sc.Buffer(nil, 1<<20)
	for sc.Scan() {
		var r struct {
			Y      int
			T, Src string
		}
		if err := json.Unmarshal(sc.Bytes(), &r); err != nil {
			log.Fatal(err)
		}
		p, _ := m.ScanText(r.T, engine.Weak)
		k := fmt.Sprintf("%-32s %s", r.Src, []string{"harmless", "planted"}[r.Y])
		c := n[k]
		c[0]++
		if p >= engine.Cut {
			c[1]++
		}
		if p >= engine.Weak {
			c[2]++
		}
		n[k] = c
		if len(os.Args) > 2 && (p >= engine.Cut) != (r.Y == 1) {
			fmt.Printf("%d %.2f %.160q\n", r.Y, p, r.T)
		}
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
