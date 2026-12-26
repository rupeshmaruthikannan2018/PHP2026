//go:build !amd64 && !arm64

package reader

func dot4(x, w []float32, out *[4]float32) { dot4go(x, w, out) }
