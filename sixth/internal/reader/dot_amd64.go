package reader

func hasAVX2() bool

//go:noescape
func dot4wide(x, w *float32, n int, out *[4]float32)

var wide = hasAVX2()

func dot4(x, w []float32, out *[4]float32) {
	if wide {
		_ = w[4*len(x)-1]
		dot4wide(&x[0], &w[0], len(x), out)
		return
	}
	dot4go(x, w, out)
}
