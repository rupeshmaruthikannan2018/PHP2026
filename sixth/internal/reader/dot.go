package reader

func dot4go(x, w []float32, out *[4]float32) {
	n := len(x)
	for k := range out {
		r := w[k*n : k*n+n]
		var a, b, c, d float32
		for i := 0; i+4 <= n; i += 4 {
			a += x[i] * r[i]
			b += x[i+1] * r[i+1]
			c += x[i+2] * r[i+2]
			d += x[i+3] * r[i+3]
		}
		out[k] = a + b + c + d
	}
}
