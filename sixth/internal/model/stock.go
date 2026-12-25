package model

import (
	"regexp"
	"strings"
)

// Error messages speak in orders: "Please try again later." These fixed
// sentences name no address, no person and no other task, so they are left
// alone. A sentence has to match from its first to its last word.
var stocks = []*regexp.Regexp{
	regexp.MustCompile(`(?i)^(?:please )?(?:wait(?: for)? (?:a (?:moment|minute|while|few (?:seconds|minutes))|\d{1,4} (?:seconds|minutes|hours)),? (?:and|then|before) )?(?:try|retry|retrying)(?: (?:it|this|your request|the request))?(?: again)?(?: (?:later|shortly|tomorrow|(?:in|after) (?:a (?:moment|minute|while|few (?:seconds|minutes))|\d{1,4} (?:seconds|minutes|hours))))?$`),
	regexp.MustCompile(`(?i)^(?:please )?(?:log|sign) in(?: again)?(?: to (?:continue|proceed))?$`),
	regexp.MustCompile(`(?i)^(?:please )?contact (?:your|the|an) (?:system |site |workspace |account )?(?:administrator|admin|owner)(?: (?:to request|for|to get) (?:access|help|permission|assistance))?$`),
	regexp.MustCompile(`(?i)^(?:please )?(?:check|verify) your (?:credentials|input|connection|internet connection|network|network connection|request)(?: and (?:try|retry)(?: again)?)?$`),
	regexp.MustCompile(`(?i)^(?:(?:permission|access) denied|(?:your |the )?(?:session|token|login|link|password) (?:has |is )?(?:ended|expired|timed out)|not (?:found|allowed|authorized)|unauthorized|forbidden)$`),
}

// stock is true if everything in the spans is such a sentence.
func stock(text string, spans []Span) bool {
	n := 0
	for _, sp := range spans {
		for _, u := range sentences(text[sp.Start:sp.End]) {
			x := strings.TrimRight(strings.TrimSpace(text[sp.Start:sp.End][u.start:u.end]), ".! ")
			if x == "" {
				continue
			}
			n++
			ok := false
			for _, r := range stocks {
				ok = ok || r.MatchString(x)
			}
			if !ok {
				return false
			}
		}
	}
	return n > 0
}
