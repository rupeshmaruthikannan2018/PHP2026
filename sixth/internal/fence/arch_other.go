//go:build linux && !amd64 && !arm64

package fence

const (
	native     = 0
	socketCall = 0
)
