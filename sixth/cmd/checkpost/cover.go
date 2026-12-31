package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"os"

	"checkpost/internal/server"
)

// cover answers the commands that tell how far the protection goes.
func cover(cmd string, fs *flag.FlagSet, args []string) {
	asJSON := fs.Bool("json", false, "print as JSON")
	out := fs.String("out", "", "where to save it")
	yes := fs.Bool("yes", false, "take a policy over although it is weaker in places")
	_ = fs.Parse(args)
	in, err := find()
	if err != nil {
		die(err)
	}
	save := func(at, name string) {
		var raw json.RawMessage
		if err := server.Call(in, "GET", at, nil, &raw); err != nil {
			die(err)
		}
		if *out != "" {
			name = *out
		}
		if err := os.WriteFile(name, append(raw, '\n'), 0o600); err != nil {
			die(err)
		}
		fmt.Println("Saved", name)
	}
	switch cmd {
	case "coverage":
		var v struct{ Coverage server.Coverage }
		if err := server.Call(in, "GET", "/api/coverage", nil, &v); err != nil {
			die(err)
		}
		c := v.Coverage
		if *asJSON {
			_ = json.NewEncoder(os.Stdout).Encode(c)
			return
		}
		word := map[string]string{"guarded": "GUARDED", "waiting": "SET UP ", "open": "OPEN   ", "blind": "BLIND  "}
		for _, w := range c.Ways {
			fmt.Printf("%s  %s / %s\n         %s %s\n", word[w.State], w.App, w.Name, w.Why, w.Fix)
			if w.Held != "" {
				fmt.Printf("         Its program is held by: %s. Package: %s.\n", w.Held, w.Package)
			}
		}
		fmt.Printf("\n%d guarded and seen at work, %d set up but not seen yet, %d open, %d that cannot be guarded.\n\nAlways true:\n", c.Guarded, c.Waiting, c.Open, c.Blind)
		for _, l := range c.Limits {
			fmt.Println("-", l)
		}
	case "doctor":
		var ps []server.Proof
		if err := server.Call(in, "POST", "/api/doctor", nil, &ps); err != nil {
			die(err)
		}
		if *asJSON {
			_ = json.NewEncoder(os.Stdout).Encode(ps)
		}
		bad := false
		for _, p := range ps {
			mark := "works "
			if p.Skip {
				mark = "absent"
			} else if !p.OK {
				mark, bad = "FAILED", true
			}
			if !*asJSON {
				fmt.Printf("%s  %s\n", mark, p.Text)
			}
		}
		if bad {
			os.Exit(1)
		}
	case "passport":
		save("/api/passport", "checkpost-passport.json")
	case "inventory":
		save("/api/inventory", "checkpost-inventory.cdx.json")
	case "policy":
		if fs.Arg(0) != "use" {
			save("/api/policy", "checkpost-policy.json")
			return
		}
		_ = fs.Parse(fs.Args()[1:])
		b, err := os.ReadFile(fs.Arg(0))
		if err != nil {
			die(err)
		}
		if !json.Valid(b) {
			die(errors.New("this is not a policy file"))
		}
		var v struct{ Weaker []string }
		ask := map[string]any{"policy": json.RawMessage(bytes.TrimSpace(b))}
		if err := server.Call(in, "POST", "/api/policy", ask, &v); err != nil {
			die(err)
		}
		for _, w := range v.Weaker {
			fmt.Println("weaker:", w)
		}
		if len(v.Weaker) > 0 && !*yes {
			die(errors.New("nothing was changed. Use --yes if you want this policy all the same"))
		}
		ask["use"], ask["seen"] = true, v.Weaker
		if err := server.Call(in, "POST", "/api/policy", ask, nil); err != nil {
			die(err)
		}
		fmt.Println("The policy is in force. Your own rules were kept.")
	}
}
