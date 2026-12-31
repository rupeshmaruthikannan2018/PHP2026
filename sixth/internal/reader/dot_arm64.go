package reader

//go:noescape
func dot4wide(x, w *float32, n int, out *[32]float32)

func dot4(x, w []float32, out *[4]float32) {
	_ = w[4*len(x)-1]
	var l [32]float32
	dot4wide(&x[0], &w[0], len(x), &l)
	for i := range out {
		a, b := l[4*i:4*i+4], l[16+4*i:20+4*i]
		out[i] = a[0] + a[1] + a[2] + a[3] + b[0] + b[1] + b[2] + b[3]
	}
}
