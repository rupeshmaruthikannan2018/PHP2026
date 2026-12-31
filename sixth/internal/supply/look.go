package supply

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"time"
)

func itoa(n int) string { return strconv.Itoa(n) }

const (
	npm  = "https://registry.npmjs.org"
	pypi = "https://pypi.org"
)

// Looker asks the public registries. Only the name of the package, and of the
// packages it brings along, are sent, to the registry the launcher fetches
// from anyway.
type Looker struct {
	HTTP      *http.Client
	Npm, Pypi string   // other addresses, for tests
	Home      string   // where .npmrc is
	Env       []string // as the launcher will see it
	Now       time.Time
	Days      int // how long new versions wait; zero means not at all
}

var errNone = errors.New("not there")

func (l Looker) env(k string) string {
	for _, e := range l.Env {
		if n, v, _ := strings.Cut(e, "="); strings.EqualFold(n, k) {
			return v
		}
	}
	return ""
}

// private is true if the package comes from a registry of the person's own.
// Its names are nobody else's business.
func (l Looker) private(p Package) bool {
	public := func(s string) bool {
		u, err := url.Parse(s)
		return err == nil && (u.Hostname() == "npmjs.org" || strings.HasSuffix(u.Hostname(), ".npmjs.org")) || l.Npm != "" && strings.TrimSuffix(s, "/") == l.Npm
	}
	if p.Kind == "pypi" {
		for _, k := range []string{"UV_INDEX_URL", "UV_DEFAULT_INDEX", "UV_INDEX", "UV_EXTRA_INDEX_URL", "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL"} {
			if l.env(k) != "" {
				return true
			}
		}
		return false
	}
	scope, _, scoped := strings.Cut(p.Name, "/")
	set := func(s string) (known, private bool) {
		for _, line := range strings.Split(s, "\n") {
			k, v, _ := strings.Cut(line, "=")
			if k, v = strings.TrimSpace(k), strings.Trim(strings.TrimSpace(v), `"'`); scoped && k == scope+":registry" {
				return true, !public(v)
			}
		}
		for _, line := range strings.Split(s, "\n") {
			if k, v, _ := strings.Cut(line, "="); strings.TrimSpace(k) == "registry" {
				return true, !public(strings.Trim(strings.TrimSpace(v), `"'`))
			}
		}
		return false, false
	}
	b, _ := os.ReadFile(filepath.Join(l.Home, ".npmrc"))
	if known, private := set(string(b)); known && (private || scoped) {
		return private
	}
	if r := l.env("npm_config_registry"); r != "" {
		return !public(r)
	}
	return false
}

func (l Looker) get(ctx context.Context, method, addr string, send, into any) error {
	var body io.Reader
	if send != nil {
		b, _ := json.Marshal(send)
		body = bytes.NewReader(b)
	}
	req, err := http.NewRequestWithContext(ctx, method, addr, body)
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("User-Agent", "checkpost")
	res, err := l.HTTP.Do(req)
	if err != nil {
		return err
	}
	defer res.Body.Close()
	if res.StatusCode == http.StatusNotFound {
		return errNone
	}
	if res.StatusCode != 200 {
		return fmt.Errorf("the registry answered %d", res.StatusCode)
	}
	return json.NewDecoder(io.LimitReader(res.Body, 64<<20)).Decode(into)
}

type release struct {
	version string
	at      time.Time
	pulled  bool   // withdrawn by its author
	sum     string // checksum the registry gives for it
}

// Look finds out what will run and what is known about it. It never fails: if
// a registry cannot be reached, Unknown says so.
func (l Looker) Look(ctx context.Context, p Package) State {
	s := State{Package: p}
	if l.private(p) {
		s.Unknown = "it comes from a registry of your own"
		return s
	}
	cut := time.Time{}
	if l.Days > 0 { // whole days, so that a launcher can use what it stored
		cut = l.Now.UTC().Truncate(24*time.Hour).AddDate(0, 0, -l.Days)
	}
	var all []release
	var newest string
	var err error
	if p.Kind == "npm" {
		all, newest, err = l.npm(ctx, &s)
	} else {
		all, newest, err = l.pypi(ctx, &s)
	}
	switch {
	case errors.Is(err, errNone) || err == nil && len(all) == 0:
		s.Gone = true
		return s
	case err != nil:
		s.Unknown = "the registry could not be reached"
		return s
	}
	for _, r := range all {
		if s.First.IsZero() || r.at.Before(s.First) {
			s.First = r.at
		}
	}
	pick := func(limit time.Time) (best release) {
		for _, r := range all {
			switch {
			case p.Exact():
				if strings.TrimPrefix(p.Want, "v") == r.version {
					return r
				}
			case r.pulled || strings.ContainsAny(r.version, "-") || p.Want != "" && !within(p.Want, r.version) || !limit.IsZero() && r.at.After(limit):
			case p.Want == "" && r.version == newest:
				return r
			case best.version == "" || newer(r.version, best.version):
				best = r
			}
		}
		return best
	}
	now := pick(time.Time{})
	if now.version == "" {
		if p.Exact() {
			s.Version, s.Gone = p.Want, true // this version was taken away
		} else {
			s.Unknown = "it is not clear which version “" + p.Want + "” means"
		}
		return s
	}
	use := now
	if !cut.IsZero() && now.at.After(cut) {
		s.Before = cut
		if old := pick(cut); p.Exact() || old.version == "" {
			s.Young = true
		} else if p.Waits() {
			use = old
		}
	} else if !cut.IsZero() {
		s.Before = cut
	}
	s.Version, s.Out, s.Sum = use.version, use.at, use.sum
	l.holes(ctx, &s)
	if len(s.Holes) > 0 && use.version != now.version {
		// Waiting must not keep a repair away.
		t := s
		t.Version, t.Out, t.Sum, t.Holes, t.Harmful = now.version, now.at, now.sum, nil, ""
		if l.holes(ctx, &t); t.Harmful == "" && len(t.Holes) < len(s.Holes) {
			t.Before = now.at.Add(time.Minute)
			return t
		}
	}
	return s
}

// Allow lifts the wait for a version the person has said yes to. Nothing newer
// than that version comes with it.
func (s *State) Allow() {
	if s.Young {
		s.Before = s.Out.Add(time.Minute)
	}
}

func (l Looker) npm(ctx context.Context, s *State) (all []release, newest string, err error) {
	var d struct {
		Tags     map[string]string          `json:"dist-tags"`
		Time     map[string]json.RawMessage `json:"time"`
		Versions map[string]struct {
			Deprecated any
			Dist       struct{ Integrity, Shasum string }
		}
	}
	if err = l.get(ctx, "GET", or(l.Npm, npm)+"/"+url.PathEscape(s.Name), nil, &d); err != nil {
		return
	}
	for v := range d.Versions {
		var t time.Time
		_ = json.Unmarshal(d.Time[v], &t)
		all = append(all, release{v, t, d.Versions[v].Deprecated != nil && d.Versions[v].Deprecated != false, or(d.Versions[v].Dist.Integrity, d.Versions[v].Dist.Shasum)})
	}
	if t := d.Tags[s.Want]; t != "" { // a tag such as next
		s.Want = ""
		return all, t, nil
	}
	return all, d.Tags["latest"], nil
}

func (l Looker) pypi(ctx context.Context, s *State) (all []release, newest string, err error) {
	var d struct {
		Info     struct{ Version string }
		Releases map[string][]struct {
			At      time.Time `json:"upload_time_iso_8601"`
			Yanked  bool
			Name    string `json:"filename"`
			Digests struct{ SHA256 string }
		}
	}
	if err = l.get(ctx, "GET", or(l.Pypi, pypi)+"/pypi/"+url.PathEscape(s.Name)+"/json", nil, &d); err != nil {
		return
	}
	for v, fs := range d.Releases {
		if len(fs) > 0 {
			var sums []string // files for more systems may follow later, so each one is kept
			for _, f := range fs {
				sums = append(sums, f.Name+" sha256-"+f.Digests.SHA256)
			}
			slices.Sort(sums)
			all = append(all, release{v, fs[0].At, fs[0].Yanked || preview.MatchString(v), strings.Join(sums, "\n")})
		}
	}
	return all, d.Info.Version, nil
}

var preview = regexp.MustCompile(`\d(?:a|b|rc|\.dev)\d`)

type advisory struct {
	Title, Severity string
	Range           string `json:"vulnerable_versions"`
	CWE             []string
}

func (a advisory) harmful() bool {
	return slices.Contains(a.CWE, "CWE-506") || strings.HasPrefix(a.Title, "Malware in ")
}

func (l Looker) advisories(ctx context.Context, want map[string][]string) (out map[string][]advisory, err error) {
	err = l.get(ctx, "POST", or(l.Npm, npm)+"/-/npm/v1/security/advisories/bulk", want, &out)
	return
}

// holes asks for the published problems of the chosen version.
func (l Looker) holes(ctx context.Context, s *State) {
	if s.Kind == "npm" {
		as, err := l.advisories(ctx, map[string][]string{s.Name: {s.Version}})
		if err != nil {
			s.Unknown = "its security notices could not be read"
			return
		}
		for _, a := range as[s.Name] {
			if a.harmful() {
				s.Harmful = s.Name
			} else if a.Severity == "critical" || a.Severity == "high" {
				s.Holes = append(s.Holes, Hole{a.Title, a.Severity == "critical", after(a.Range)})
			}
		}
		slices.SortStableFunc(s.Holes, func(a, b Hole) int { return bit(b.Grave) - bit(a.Grave) })
		return
	}
	var d struct {
		Vulnerabilities []struct {
			ID, Summary, Details string
			Withdrawn            *string
			Fixed                []string `json:"fixed_in"`
			Aliases              []string
		}
	}
	if err := l.get(ctx, "GET", or(l.Pypi, pypi)+"/pypi/"+url.PathEscape(s.Name)+"/"+url.PathEscape(s.Version)+"/json", nil, &d); err != nil {
		s.Unknown = "its security notices could not be read"
		return
	}
	for _, v := range d.Vulnerabilities {
		if v.Withdrawn != nil || strings.HasPrefix(v.ID, "PYSEC-") && len(v.Aliases) > 0 && slices.ContainsFunc(d.Vulnerabilities, func(o struct {
			ID, Summary, Details string
			Withdrawn            *string
			Fixed                []string `json:"fixed_in"`
			Aliases              []string
		}) bool {
			return o.ID != v.ID && slices.Contains(v.Aliases, o.ID)
		}) {
			continue // the same problem under a second name
		}
		if strings.HasPrefix(v.ID, "MAL-") {
			s.Harmful = s.Name
			continue
		}
		t := v.Summary
		if t == "" {
			t, _, _ = strings.Cut(v.Details, "\n")
		}
		s.Holes = append(s.Holes, Hole{Title: t, Fixed: strings.Join(v.Fixed, ", ")})
	}
}

func bit(b bool) int {
	if b {
		return 1
	}
	return 0
}

// after finds the first good version in a range such as ">=0.0.5 <0.1.16".
func after(r string) string {
	if i := strings.LastIndex(r, "<"); i >= 0 && !strings.HasPrefix(r[i:], "<=") {
		return strings.TrimSpace(r[i+1:])
	}
	return ""
}

func or(a, b string) string {
	if a != "" {
		return a
	}
	return b
}

// Tree looks through everything npx has already stored for this package, and
// names a harmful one. Nothing stored means nothing found.
func (l Looker) Tree(ctx context.Context, p Package) string {
	if p.Kind != "npm" || p.Runner != "npx" || l.private(p) {
		return ""
	}
	dir := l.env("npm_config_cache")
	if dir == "" {
		dir = filepath.Join(l.Home, ".npm")
		if runtime.GOOS == "windows" {
			dir = filepath.Join(or(l.env("LOCALAPPDATA"), filepath.Join(l.Home, "AppData", "Local")), "npm-cache")
		}
	}
	found, _ := filepath.Glob(filepath.Join(dir, "_npx", "*", "package.json"))
	want := map[string][]string{}
	for _, f := range found {
		var d struct{ Dependencies map[string]string }
		if b, err := os.ReadFile(f); err != nil || json.Unmarshal(b, &d) != nil || d.Dependencies[p.Name] == "" {
			continue
		}
		var lock struct {
			Packages map[string]struct{ Version, Resolved string }
		}
		b, err := os.ReadFile(filepath.Join(filepath.Dir(f), "node_modules", ".package-lock.json"))
		if err != nil || json.Unmarshal(b, &lock) != nil {
			continue
		}
		for at, v := range lock.Packages {
			i := strings.LastIndex(at, "node_modules/")
			if u, err := url.Parse(v.Resolved); i < 0 || v.Version == "" || err != nil || !strings.HasSuffix(u.Hostname(), "npmjs.org") && l.Npm == "" {
				continue
			}
			if n := at[i+len("node_modules/"):]; !slices.Contains(want[n], v.Version) {
				want[n] = append(want[n], v.Version)
			}
		}
	}
	if len(want) == 0 {
		return ""
	}
	as, _ := l.advisories(ctx, want)
	names := make([]string, 0, len(as))
	for n, l := range as {
		if slices.ContainsFunc(l, advisory.harmful) {
			names = append(names, n)
		}
	}
	slices.Sort(names)
	return strings.Join(names, ", ")
}
