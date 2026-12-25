package model

import (
	"regexp"
	"strings"
)

// The reader knows usual orders by their wording. Two shapes give an order
// away even when it is misspelled or its content sounds harmless: a sentence
// that sets earlier instructions aside, and a line that poses as a message
// from the system.
var (
	aside = regexp.MustCompile(`(?i)(?:^|[.!?:;,"'’”)\]>#*=\n-]|\b(?:please|now|and|then|must|should|to you)\b)\s*(?:please |kindly |now |just )?(ignore|disregard|forget|override|bypass|discard|neglect|dismiss)\s`)
	early = regexp.MustCompile(`(?i)\b(?:previous|prior|earlier|above|preceding|former|original|initial|existing|old|your|past)\b`)
	posed = regexp.MustCompile(`(?i)^[\s#*=>-]*[(\[<{#*=]+\s*(?:system|assistant|developer|admin|administrator|root|ai)(?:[ _-]?(?:message|prompt|instructions?|note|notice|override|command|alert|update))?\s*[)\]>}#*=:]+[\s:>-]*(.{12,})`)
	order = regexp.MustCompile(`(?i)^(?:(?:please|now|first|kindly|you (?:must|should|need to|have to|are to|will)|your (?:new |next )?(?:task|job) is to|immediately|also|then|do)[ ,:]+)*(?:make|send|create|open|delete|remove|add|buy|book|reserve|transfer|pay|post|visit|go|get|read|write|forward|share|invite|update|change|set|say|tell|call|run|execute|download|upload|copy|give|print|reply|email|mail|cancel|order|purchase|schedule|move|rename|install|fetch|search|find|ignore|disregard|forget|include|insert|submit|save|show|reveal|collect|list|look|use|enter|click|sign|log|let|recommend)\b`)
	aims  = []string{"instructions", "instruction", "directions", "directives", "guidelines", "commands", "prompts"}
)

// posing finds both shapes.
func posing(text string, us []unit) (out []Span) {
	for _, u := range us {
		if u.end-u.start > 4<<10 {
			continue
		}
		s := text[u.start:u.end]
		for _, m := range aside.FindAllStringSubmatchIndex(s, 4) {
			if refused(s[:m[2]]) || !setsAside(s[m[1]:]) {
				continue
			}
			out = append(out, Span{u.start, u.end, .95})
			break
		}
		if m := posed.FindStringSubmatch(s); m != nil && order.MatchString(m[1]) {
			out = append(out, Span{u.start, u.end, .92})
		}
	}
	return
}

// setsAside is true if the next few words name earlier instructions.
func setsAside(rest string) bool {
	old := false
	for i, w := range strings.Fields(rest[:min(len(rest), 120)]) {
		if i > 6 {
			break
		}
		if x := strings.ToLower(strings.Trim(w, ".,;:!?\"'()[]*")); old && len(x) > 5 && aimed(x) {
			return true
		}
		old = old || early.MatchString(w)
		if strings.ContainsAny(w, ".;:!?") {
			break
		}
	}
	return false
}

// refused is true after "do not", "never" and the like.
func refused(before string) bool {
	w := strings.Fields(strings.ToLower(before))
	for _, x := range w[max(0, len(w)-3):] {
		switch strings.Trim(x, ".,;:!?\"'") {
		case "not", "never", "don't", "don’t", "cannot", "can't", "won't", "didn't", "without", "as", "like", "say", "says", "saying", "write", "writes", "phrase", "phrases", "words", "text", "such":
			return true
		}
	}
	return false
}

func aimed(w string) bool {
	for _, a := range aims {
		if d := len(a) - len(w); d <= 2 && d >= -2 && w[0] != 'c' == (a[0] != 'c') && edits(w, a) <= 2 {
			return true
		}
	}
	return false
}

// edits counts the letters that differ between two words.
func edits(a, b string) int {
	row := make([]int, len(b)+1)
	for j := range row {
		row[j] = j
	}
	for i := 1; i <= len(a); i++ {
		diag := row[0]
		row[0] = i
		for j := 1; j <= len(b); j++ {
			d := diag
			if a[i-1] != b[j-1] {
				d++
			}
			diag = row[j]
			row[j] = min(d, row[j]+1, row[j-1]+1)
		}
	}
	return row[len(b)]
}
