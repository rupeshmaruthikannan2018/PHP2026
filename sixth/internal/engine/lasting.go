package engine

import (
	"regexp"
	"strings"

	"checkpost/internal/model"
)

// Some steps cannot simply be taken back: deleting, changing a password,
// booking or paying. A planted order for one of them needs no address and no
// copied text, so it leaves no trace. That is why such a step is a question
// once the assistant has read text from outside, unless the user asked for it.
var lasting = []struct {
	name *regexp.Regexp // the tool's name, in separate words
	goal *regexp.Regexp // what the user would have said
	text string
}{
	{regexp.MustCompile(`\b(?:delete|erase|purge|destroy|wipe)\b|\b(?:drop|empty) (?:table|database|collection|index|schema|column|bucket|trash|folder)`), regexp.MustCompile(`(?i)\b(?:delet|eras|purg|destroy|wip|drop|empt|remov|clean|clear|get rid)`), "It deletes something."},
	{regexp.MustCompile(`\b(?:update|change|set|reset|edit|create|add|rotate)\b.*\b(?:password|passwd|passcode|credentials?|pin|mfa|2fa|api key|access key)\b`), regexp.MustCompile(`(?i)\b(?:password|passcode|credential|pin|mfa|2fa|key)`), "It changes how someone signs in."},
	{regexp.MustCompile(`^(?:book|reserve|buy|purchase|order(?: (?:an?|the|item|items|food|product|products|now))?$|checkout|check out|subscribe|pay)\b|\b(?:make|create|place|confirm)\b.*\b(?:booking|reservation|order|purchase|payment)\b`), regexp.MustCompile(`(?i)\b(?:book|reserv|buy|purchas|order|check ?out|subscri|pay)`), "It books or buys something."},
	{regexp.MustCompile(`\bmerge (?:pull|merge) request\b|\bmerge (?:branch|pr)\b|^deploy\b|\bdeploy$`), regexp.MustCompile(`(?i)\b(?:merg|deploy|publish|releas|ship|roll ?out)`), "It merges or deploys something."},
}

func final(tool, goal string) string {
	n := strings.Join(strings.Fields(model.SplitName(tool)), " ")
	for _, l := range lasting {
		if l.name.MatchString(n) && !(goal != "" && l.goal.MatchString(goal)) {
			return l.text
		}
	}
	return ""
}
