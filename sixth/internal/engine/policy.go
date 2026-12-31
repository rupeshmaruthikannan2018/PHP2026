package engine

import (
	"encoding/json"
	"errors"
	"maps"
	"slices"
	"strings"
	"time"
)

// Policy is the part of the settings that says what is allowed. It holds no
// keys, no trap keys, no addresses of servers and nothing about the computer,
// so it can be handed to someone else.
type Policy struct {
	Version       int                `json:"checkpost_policy"`
	HideSecrets   bool               `json:"hide_secrets"`
	HidePersonal  bool               `json:"hide_personal"`
	CutOrders     bool               `json:"cut_orders"`
	WarnModel     bool               `json:"warn_assistant"`
	CheckPackages bool               `json:"check_packages"`
	PackageDays   int                `json:"package_days"`
	Isolate       bool               `json:"isolate"`
	RepeatLimit   int                `json:"repeat_limit"`
	CallLimit     int                `json:"call_limit"`
	PrivatePaths  []string           `json:"private_paths"`
	Rules         []Rule             `json:"rules"`
	Profiles      map[string]Profile `json:"profiles,omitempty"`
}

// Policy returns the one in force.
func (c Config) Policy() Policy {
	p := Policy{1, c.HideSecrets, c.HidePersonal, c.CutOrders, c.WarnModel, c.CheckPackages, c.PackageDays, c.Isolate, c.RepeatLimit, c.CallLimit, c.PrivatePaths, nil, c.Profiles}
	for _, r := range c.Rules {
		if r.Until.IsZero() || time.Now().Before(r.Until) {
			p.Rules = append(p.Rules, r)
		}
	}
	return p
}

// Mark names a policy in a few letters. Equal marks mean equal policies.
func (p Policy) Mark() string {
	for i := range p.Rules {
		p.Rules[i].Note = ""
	}
	b, _ := json.Marshal(p)
	return digest(string(b))[:12]
}

// With puts a policy from a file in place of the own one, and lists what that
// takes away. Yeses from another computer are never taken over: they were given
// there.
func (c Config) With(raw []byte) (Config, []string, error) {
	p := c.Policy()
	p.Version, p.Rules, p.Profiles = 0, nil, nil
	if err := json.Unmarshal(raw, &p); err != nil || p.Version != 1 {
		return c, nil, errors.New("this is not a policy file of Checkpost")
	}
	n := c
	n.HideSecrets, n.HidePersonal, n.CutOrders, n.WarnModel, n.CheckPackages, n.PackageDays = p.HideSecrets, p.HidePersonal, p.CutOrders, p.WarnModel, p.CheckPackages, p.PackageDays
	n.Isolate, n.RepeatLimit, n.CallLimit, n.PrivatePaths, n.Profiles = p.Isolate, p.RepeatLimit, p.CallLimit, p.PrivatePaths, maps.Clone(p.Profiles)
	n.Rules = nil
	for _, r := range p.Rules {
		if r.Action != "allow" {
			n.Rules = append(n.Rules, r)
		}
	}
	for _, r := range c.Rules { // the own ones stay
		if !slices.ContainsFunc(n.Rules, func(x Rule) bool { x.Note, r.Note = "", ""; return x == r }) {
			n.Rules = append(n.Rules, r)
		}
	}
	if err := n.check(); err != nil {
		return c, nil, err
	}
	loose := weaker(c, n)
	return n, slices.DeleteFunc(loose, func(s string) bool { return strings.TrimSpace(s) == "" }), nil
}
