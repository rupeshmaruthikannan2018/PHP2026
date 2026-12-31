package engine

import (
	"crypto/sha256"
	"fmt"
	"time"
)

// An assistant can run in circles, on its own or because a server keeps it
// busy. Each call looks harmless, so only counting shows it.

const paceWindow = 10 * time.Minute

type pace struct {
	calls []time.Time
	limit int // raised when the person says that this many calls are fine
	same  map[string]*circle
}

type circle struct {
	reply [32]byte
	n     int // calls in a row that brought the same reply
	limit int
	at    time.Time
}

// tooMany counts a call and says what is odd about the number of calls.
func (p *pace) tooMany(digest string, repeats, calls int, now time.Time) string {
	for len(p.calls) > 0 && now.Sub(p.calls[0]) > paceWindow {
		p.calls = p.calls[1:]
	}
	if len(p.calls) == 0 {
		p.limit = 0
	}
	if n := max(calls, p.limit); calls > 0 && len(p.calls) >= n {
		return fmt.Sprintf("The assistant made %d calls in the last ten minutes. Somebody or something may be keeping it busy.", len(p.calls))
	}
	if c := p.same[digest]; c != nil && repeats > 0 && now.Sub(c.at) < paceWindow && c.n >= max(repeats, c.limit) {
		return fmt.Sprintf("It made exactly this call %d times and got the same answer every time.", c.n)
	}
	return ""
}

func (p *pace) add(now time.Time) {
	p.calls = append(p.calls, now)
	if len(p.calls) > 100_000 {
		p.calls = p.calls[1:]
	}
}

// fine is the person's yes: ask again only after twice as many.
func (p *pace) fine(digest string) {
	p.limit = 2 * len(p.calls)
	if c := p.same[digest]; c != nil {
		c.limit = 2 * c.n
	}
}

// got remembers what a call brought.
func (p *pace) got(digest string, reply []byte, now time.Time) {
	if p.same == nil {
		p.same = map[string]*circle{}
	}
	if len(p.same) > 2000 {
		for k, c := range p.same {
			if now.Sub(c.at) > paceWindow {
				delete(p.same, k)
			}
		}
		if len(p.same) > 2000 {
			clear(p.same)
		}
	}
	h := sha256.Sum256(reply)
	c := p.same[digest]
	if c == nil || c.reply != h || now.Sub(c.at) > paceWindow {
		c = &circle{reply: h}
		p.same[digest] = c
	}
	c.n++
	c.at = now
}
