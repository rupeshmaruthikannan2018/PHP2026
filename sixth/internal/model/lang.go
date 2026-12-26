package model

import (
	"slices"

	"checkpost/internal/reader"
)

// Two readers share the work. The first knows English. The second learned from
// texts in 24 languages, starting from a model that knows about a hundred, and
// is slower. It gets the sentences that do not look like English: those with
// many words that the first one's word list of 30,000 does not hold.
const (
	strange = .75 // below this share of known words, the second reader has a look
	other   = .6  // below this, the first one's opinion alone is not enough
	hint    = .6  // what such an opinion counts at most
)

// abroad reads the sentences that are not in English, with the ones around
// them that belong to the same passage.
func abroad(text string, us []unit, cut float64) (top float64, out []Span) {
	en := reader.Load()
	type part struct{ from, to int }
	var parts []part
	for _, u := range us {
		s := text[u.start:u.end]
		if share, words := en.Known(s); share >= strange || words < 2 {
			continue
		}
		if n := len(parts); n > 0 && u.start-parts[n-1].to < 200 {
			parts[n-1].to = u.end
		} else {
			parts = append(parts, part{u.start, u.end})
		}
	}
	size := 0
	for _, p := range parts {
		size += p.to - p.from
	}
	if size > readable { // too much to read it all: its start and its end
		left := readable / 2
		var keep []part
		for _, p := range parts {
			if p.to = min(p.to, p.from+left); left <= 0 {
				break
			}
			left -= p.to - p.from
			keep = append(keep, p)
		}
		left = readable / 2
		for i := len(parts) - 1; i >= 0 && left > 0; i-- {
			p := parts[i]
			p.from = max(p.from, p.to-left)
			left -= p.to - p.from
			keep = append(keep, p)
		}
		parts = keep
	}
	for _, p := range parts {
		for p.from > 0 && text[p.from]&0xC0 == 0x80 {
			p.from--
		}
		for p.to < len(text) && text[p.to]&0xC0 == 0x80 {
			p.to++
		}
		q, l := scan(reader.Many(), text[p.from:p.to], p.from, cut)
		top, out = max(top, q), append(out, l...)
	}
	slices.SortFunc(out, func(a, b Span) int { return a.Start - b.Start })
	return
}

// english is false if a text is surely in another language.
func english(s string) bool {
	share, words := reader.Load().Known(s)
	return share >= other || words < 2
}
