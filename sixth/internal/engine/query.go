package engine

import (
	"regexp"
	"strings"

	"checkpost/internal/model"
)

var (
	language = regexp.MustCompile(`(?i)sql|database`)
	quoted   = regexp.MustCompile(`(?s)'(?:[^']|'')*'|"(?:[^"]|"")*"|` + "`[^`]*`" + `|--[^\n]*|/\*.*?\*/`)
	reading  = regexp.MustCompile(`(?is)^\s*\(*\s*(?:select|with\s.+\bas\b|show|explain|describe|desc|values|table|pragma)\s+\S`)
	database = regexp.MustCompile(`(?is)^\s*\(*\s*(?:(?:select|with\s.+\bas\b|show|explain|describe|desc|values|table|pragma|alter|create|drop|truncate|grant|revoke)\s+\S|insert\s+into\s|update\s.+\sset\s|delete\s+from\s|merge\s+into\s)`)
	changing = regexp.MustCompile(`(?i)\b(?:insert|update|delete|merge|drop|truncate|alter|create|grant|revoke|into|call|do|execute|copy|set|vacuum|attach|lock)\b`)
)

// lookup is true if a call hands over database statements and none of them is
// hard to take back. A tool that runs whatever it is given is judged by what
// that is, and not by its name.
func (e *Engine) lookup(tl Tool, values []string) bool {
	if !language.MatchString(tl.Name + " " + tl.Desc) {
		return false
	}
	found := false
	for _, v := range values {
		if !database.MatchString(v) {
			continue
		}
		found = true
		for _, one := range strings.Split(quoted.ReplaceAllString(v, " x "), ";") {
			if strings.TrimSpace(one) == "" || reading.MatchString(one) && !changing.MatchString(one) {
				continue
			}
			if e.models.Undo(strings.TrimSpace(one)) >= model.Sure || e.models.Danger(one) > .5 {
				return false
			}
		}
	}
	return found
}
