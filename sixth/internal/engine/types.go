// Package engine decides what happens to each MCP message: forward it, change
// it, answer it in the server's place, or wait for the person.
package engine

import (
	"encoding/json"
	"time"

	"checkpost/internal/lineage"
	"checkpost/internal/model"

	"checkpost/internal/fence"
)

// Verdicts recorded for a message.
const (
	Allowed = "allowed"
	Blocked = "blocked"
	Hidden  = "hidden" // forwarded with credentials swapped for stand-ins
	Flagged = "flagged"
)

// Who made a decision. The dashboard shows this next to every call.
const (
	ByRule   = "rule"
	ByModel  = "model"
	ByJudge  = "judge"
	ByHabit  = "habit"
	ByPerson = "you"
	ByTime   = "timeout"
)

// Rule is a line the person adds to the settings, or saves from a card.
type Rule struct {
	Client string    `json:"client,omitempty"` // the app it holds for; empty means every app
	Server string    `json:"server"`           // * matches any
	Tool   string    `json:"tool"`             // * matches any
	Match  string    `json:"match,omitempty"`  // every destination or path in the call must match one of these, comma separated
	Action string    `json:"action"`           // allow, ask, block
	Until  time.Time `json:"until,omitzero"`   // zero means no end
	Note   string    `json:"note,omitempty"`
	Quick  bool      `json:"quick,omitempty"` // saved from a question: does not hold when something looks worse than it did then
	Day    bool      `json:"day,omitempty"`   // given for something hard to undo, so never for longer than a day
}

// Judge settings: any OpenAI-compatible endpoint, local by preference.
type JudgeConfig struct {
	URL     string `json:"url"`
	Model   string `json:"model"`
	KeyEnv  string `json:"key_env"` // name of the environment variable that holds the key
	Seconds int    `json:"seconds"`
}

// Config is the person's settings file.
type Config struct {
	AskSeconds   int         `json:"ask_seconds"`
	HideSecrets  bool        `json:"hide_secrets"`
	Learn        bool        `json:"learn_from_choices"`
	Popup        bool        `json:"popup"`
	Unattended   bool        `json:"unattended"` // nobody is there: block instead of asking
	WarnModel    bool        `json:"warn_assistant"`
	CutOrders    bool        `json:"cut_orders"` // take planted instructions out of replies
	LogArguments bool        `json:"log_arguments"`
	PrivatePaths []string    `json:"private_paths"`
	Judge        JudgeConfig `json:"judge"`
	Rules        []Rule      `json:"rules"`
	// Upstreams maps a name to the address of a remote MCP server.
	Upstreams map[string]string `json:"upstreams,omitempty"`
	LogDays   int               `json:"log_days"`
	// HidePersonal treats card, account and identity numbers like keys.
	HidePersonal bool `json:"hide_personal"`
	// After this many equal calls with equal replies, or calls in ten minutes,
	// the person is asked. Zero means never.
	RepeatLimit int `json:"repeat_limit"`
	CallLimit   int `json:"call_limit"`
	// CheckPackages looks at a server's package before it starts, and new
	// versions wait for so many days.
	CheckPackages bool `json:"check_packages"`
	PackageDays   int  `json:"package_days"`
	// Traps are made-up keys. One that is on its way out sets off an alarm.
	Traps []string `json:"traps,omitempty"`
	// Known holds fingerprints of passages a person has let through.
	Known []string `json:"known_texts,omitempty"`
	// Isolate holds in every local server that has no setting of its own, and
	// refuses to start it where this computer cannot do that.
	Isolate bool `json:"isolate"`
	// Profiles are the limits of single apps, by name.
	Profiles map[string]Profile `json:"profiles,omitempty"`
}

// DefaultConfig is used until the person changes something.
func DefaultConfig() Config {
	return Config{
		AskSeconds: 50, HideSecrets: true, Learn: true, Popup: true, WarnModel: true, CutOrders: true, LogArguments: true,
		PrivatePaths: []string{
			"**/.ssh/id_*", "**/.ssh/*_rsa", "**/.ssh/*_ed25519", "**/*.pem", "**/*.ppk", "**/.gnupg/**",
			"**/.aws/credentials", "**/.config/gcloud/**", "**/.azure/**", "**/.kube/config", "**/.docker/config.json",
			"**/.netrc", "**/.git-credentials", "**/Login Data", "**/Cookies", "**/logins.json", "**/key4.db",
			"**/wallet.dat", "**/*.kdbx", "/etc/shadow", "**/.bash_history", "**/.zsh_history",
		},
		Judge: JudgeConfig{Seconds: 12}, LogDays: 90, RepeatLimit: 12, CallLimit: 600, CheckPackages: true, PackageDays: 7,
	}
}

// Field is one argument as shown to the person. Values are escaped by the
// guard and never written by the agent.
type Field struct {
	Name  string `json:"name"`
	Value string `json:"value"`
	Cut   int    `json:"cut,omitempty"` // characters not shown
}

// Reason is one plain sentence on a card.
type Reason struct {
	Code string `json:"code"`
	Text string `json:"text"`
	By   string `json:"by"`
}

// Event is one line of the live feed and of the log.
type Event struct {
	ID      int64          `json:"id"`
	At      time.Time      `json:"at"`
	Agent   string         `json:"agent"`
	Client  string         `json:"client"`
	Server  string         `json:"server"`
	Method  string         `json:"method"`
	Tool    string         `json:"tool,omitempty"`
	Args    []Field        `json:"args,omitempty"`
	Verdict string         `json:"verdict"`
	By      string         `json:"by"`
	Risk    float64        `json:"risk"`
	Reasons []Reason       `json:"reasons,omitempty"`
	Parts   []model.Part   `json:"parts,omitempty"`
	From    []lineage.From `json:"from,omitempty"`
	Digest  string         `json:"digest,omitempty"`
	Cut     []string       `json:"cut,omitempty"`    // passages the assistant did not get to see
	Policy  string         `json:"policy,omitempty"` // mark of the settings that were in force
	Millis  float64        `json:"ms"`               // time the guard itself took, without waiting for the person
}

// Card is a question for the person.
type Card struct {
	Event
	Kind    string    `json:"kind"` // call, start, sampling, elicitation, alarm
	Expires time.Time `json:"expires"`
	Late    bool      `json:"late"` // the agent stopped waiting; a yes covers one retry
	Redact  string    `json:"redact,omitempty"`
	Hard    bool      `json:"hard"` // cannot be learned or remembered
	Suggest *Rule     `json:"suggest,omitempty"`
	Judge   string    `json:"judge,omitempty"`
	Summary *Summary  `json:"summary,omitempty"`

	keys   []string
	answer chan string
	device string // where the person answered, if not on this computer
}

// Tool is a server's tool as last approved.
type Tool struct {
	Name    string       `json:"name"`
	Desc    string       `json:"desc"`
	Hash    string       `json:"hash"`
	Effect  model.Effect `json:"effect"`
	Claims  string       `json:"claims,omitempty"`
	Held    bool         `json:"held"`
	Why     string       `json:"why,omitempty"`
	OKHash  string       `json:"ok_hash,omitempty"` // the person reviewed this exact text
	OldDesc string       `json:"old_desc,omitempty"`
	Changed time.Time    `json:"changed,omitzero"`
	New     string       `json:"new,omitempty"` // what came with it after the server was already known; the next call asks
	Calls   int          `json:"calls"`
}

// Server is one MCP server behind the guard.
type Server struct {
	Name      string               `json:"name"`
	Seen      time.Time            `json:"seen"`
	Paused    bool                 `json:"paused"`
	Tools     map[string]*Tool     `json:"tools"`
	Calls     int                  `json:"calls"`
	Stopped   int                  `json:"stopped"`
	Hooked    bool                 `json:"hooked,omitempty"` // seen through an app's hooks and not over MCP
	Accepted  Places               `json:"accepted"`         // app and destination the person accepted, and until when
	Version   string               `json:"version,omitempty"`
	Program   string               `json:"program,omitempty"`   // fingerprint of the file it runs from
	Local     bool                 `json:"local,omitempty"`     // started as a program on this computer
	Fence     fence.Policy         `json:"fence"`               // what its program is kept away from
	Fenced    fence.Policy         `json:"fenced"`              // the same, as it was when it last started
	Package   string               `json:"package,omitempty"`   // name and version it last ran
	Cleared   []string             `json:"cleared,omitempty"`   // packages the person said yes to
	Clients   map[string]time.Time `json:"clients,omitempty"`   // which apps used it, and when last
	Registry  string               `json:"registry,omitempty"`  // npm or pypi
	Listed    bool                 `json:"listed,omitempty"`    // its whole list of tools was seen
	Free      bool                 `json:"free,omitempty"`      // the person wants it without a fence
	Unchecked string               `json:"unchecked,omitempty"` // why its package could not be looked up at the last start
	Digests   map[string]string    `json:"digests,omitempty"`   // package and version, with the checksum it had the first time
	Setups    map[string]Setup     `json:"setups,omitempty"`    // how each app starts it
	swapped   bool                 // the file is another one since the last start
}

// Places are accepted destinations. Until version 1.9 they had no app and no
// end; those are dropped, so the person is asked once more.
type Places map[string]time.Time

// UnmarshalJSON reads both forms.
func (p *Places) UnmarshalJSON(b []byte) error {
	var m map[string]any
	if err := json.Unmarshal(b, &m); err != nil {
		return err
	}
	*p = Places{}
	for k, v := range m {
		s, _ := v.(string)
		if t, err := time.Parse(time.RFC3339Nano, s); err == nil {
			(*p)[k] = t
		}
	}
	return nil
}

// Setup is how an app starts a server.
type Setup struct {
	Hash  string    `json:"hash"`
	Line  string    `json:"line"` // the command, with keys hidden
	Env   []string  `json:"env,omitempty"`
	Since time.Time `json:"since"`
}

// Out tells the transport what to do with a message.
type Out struct {
	Forward json.RawMessage `json:"forward,omitempty"` // send on to the other side
	Reply   json.RawMessage `json:"reply,omitempty"`   // send back to where it came from
	// Swapped lists argument values that were changed, so an HTTP transport can
	// keep headers that repeat them in step with the body.
	Swapped map[string]string `json:"-"`
}
