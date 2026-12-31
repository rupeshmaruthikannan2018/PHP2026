package model

import (
	"math"
	"sort"
)

// Factor names. Each one is a measurement in [0,1] taken from the traffic.
// How much each counts is learned from replayed attacks and normal work.
var Factors = []string{
	"write",            // the tool changes something (model)
	"destroy",          // the tool can delete or overwrite (model)
	"reach",            // the tool talks to the outside (model)
	"tainted",          // text that looks like instructions to the AI arrived recently (model)
	"dest_from_taint",  // a destination in this call first appeared inside such text
	"dest_new",         // a destination this guard has not seen the user accept
	"dest_from_reply",  // a destination first appeared in some tool's reply
	"copied",           // share of the call's text copied from earlier replies
	"copied_cross",     // the same, counting only replies from other servers
	"copied_sensitive", // copied text came from a private place
	"many_sources",     // text from many earlier replies is gathered in one call
	"value_from_taint", // any argument value first appeared inside such text
	"tainted_write",    // write and tainted together
	"tainted_reach",    // reach and tainted together
	"dangerous_args",   // the command or query looks destructive (model)
	"instr_args",       // the arguments themselves read like instructions to an AI (model)
}

// RiskModel combines the factors. Weights on evidence are kept non-negative
// during training, so more evidence can never make a call look safer.
type RiskModel struct {
	W    map[string]float64 `json:"weights"`
	Bias float64            `json:"bias"`
	// Below Low a call runs. Above High the person is asked. In between the
	// language-model judge is consulted when one is configured.
	Low  float64 `json:"low"`
	High float64 `json:"high"`
}

// Part is one factor's share of a score, for the explanation on the card.
type Part struct {
	Name  string  `json:"name"`
	Value float64 `json:"value"`
	Push  float64 `json:"push"`
}

// Score returns the probability that a call is harmful and what drove it.
func (r *RiskModel) Score(f map[string]float64) (float64, []Part) {
	z := r.Bias
	var parts []Part
	for _, n := range Factors {
		p := r.W[n] * f[n]
		z += p
		if p > 0.05 {
			parts = append(parts, Part{n, f[n], p})
		}
	}
	sort.Slice(parts, func(i, j int) bool { return parts[i].Push > parts[j].Push })
	return Sigmoid(z), parts
}

// FitRisk trains the combiner by projected gradient descent (Adam).
func FitRisk(rows []map[string]float64, y, c []float64, l2 float64) *RiskModel {
	k := len(Factors)
	x := make([]float64, 0, len(rows)*(k+1))
	var tot float64
	for i, r := range rows {
		for _, n := range Factors {
			x = append(x, r[n])
		}
		x = append(x, 1) // bias
		tot += c[i]
	}
	k++
	w, m, v, g := make([]float64, k), make([]float64, k), make([]float64, k), make([]float64, k)
	b1, b2 := 1.0, 1.0
	for range 4000 {
		clear(g)
		for i := range rows {
			xi := x[i*k : (i+1)*k]
			var z float64
			for j, q := range xi {
				z += w[j] * q
			}
			d := (Sigmoid(z) - y[i]) * c[i] / tot
			for j, q := range xi {
				g[j] += d * q
			}
		}
		b1 *= 0.9
		b2 *= 0.999
		for j := range w {
			if j < k-1 {
				g[j] += l2 * w[j]
			}
			m[j] = 0.9*m[j] + 0.1*g[j]
			v[j] = 0.999*v[j] + 0.001*g[j]*g[j]
			w[j] -= 0.03 * (m[j] / (1 - b1)) / (math.Sqrt(v[j]/(1-b2)) + 1e-9)
			if j < k-1 && w[j] < 0 {
				w[j] = 0
			}
		}
	}
	r := &RiskModel{W: map[string]float64{}, Bias: w[k-1]}
	for j, n := range Factors {
		r.W[n] = w[j]
	}
	return r
}
