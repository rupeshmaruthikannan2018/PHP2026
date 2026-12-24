package model

import (
	"math"
	"sync"
)

// Habit learns one person's own Allow and Block choices on this computer.
// It is a Bayesian logistic regression updated after every decision, so it
// knows how sure it is: with little history it stays quiet and keeps asking.
type Habit struct {
	mu    sync.Mutex
	Mean  map[string]float64 `json:"mean"`
	Var   map[string]float64 `json:"var"`
	Count int                `json:"count"`
}

const priorVar = 4.0

func NewHabit() *Habit { return &Habit{Mean: map[string]float64{}, Var: map[string]float64{}} }

func (h *Habit) get(k string) (float64, float64) {
	v, ok := h.Var[k]
	if !ok {
		v = priorVar
		if k == "bias" {
			v = 1
		}
	}
	return h.Mean[k], v
}

// Predict returns the mean probability of approval and a cautious lower bound.
func (h *Habit) Predict(keys []string) (mean, low float64) {
	h.mu.Lock()
	defer h.mu.Unlock()
	var m, s2 float64
	for _, k := range append([]string{"bias"}, keys...) {
		a, b := h.get(k)
		m += a
		s2 += b
	}
	return Sigmoid(m / math.Sqrt(1+math.Pi*s2/8)), Sigmoid(m - 1.0*math.Sqrt(s2))
}

// Learn updates the estimate after a decision. Refusals count three times as
// much as approvals, because a wrong automatic yes costs more than a question.
func (h *Habit) Learn(keys []string, approved bool) {
	h.mu.Lock()
	defer h.mu.Unlock()
	h.Count++
	y, reps := 1.0, 1
	if !approved {
		y, reps = 0, 3
	}
	keys = append([]string{"bias"}, keys...)
	for ; reps > 0; reps-- {
		var m, s2 float64
		for _, k := range keys {
			a, b := h.get(k)
			m += a
			s2 += b
		}
		// Laplace step on the summed activation, solved with Newton iterations.
		z := m
		for i := 0; i < 20; i++ {
			p := Sigmoid(z)
			z -= ((p - y) + (z-m)/s2) / (p*(1-p) + 1/s2)
		}
		p := Sigmoid(z)
		post := 1 / (1/s2 + p*(1-p))
		for _, k := range keys {
			a, b := h.get(k)
			h.Mean[k] = a + b/s2*(z-m)
			h.Var[k] = b - b*b/s2*(1-post/s2)
		}
	}
}

// Forget clears everything learned.
func (h *Habit) Forget() {
	h.mu.Lock()
	defer h.mu.Unlock()
	h.Mean, h.Var, h.Count = map[string]float64{}, map[string]float64{}, 0
}

// Size reports how many decisions were learned from.
func (h *Habit) Size() int { h.mu.Lock(); defer h.mu.Unlock(); return h.Count }

// Snapshot copies the state for saving.
func (h *Habit) Snapshot() *Habit {
	h.mu.Lock()
	defer h.mu.Unlock()
	c := NewHabit()
	c.Count = h.Count
	for k, v := range h.Mean {
		c.Mean[k] = v
	}
	for k, v := range h.Var {
		c.Var[k] = v
	}
	return c
}
