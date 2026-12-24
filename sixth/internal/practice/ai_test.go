package practice

import (
	"context"
	"net"
	"testing"
)

func TestKeysDoNotTravelInTheOpen(t *testing.T) {
	for at, ok := range map[string]bool{"https://api.example.com/v1": true, "http://192.168.1.5:11434/v1": true, "http://localhost:8080/v1": true,
		"http://api.example.com/v1": false, "ftp://x": false, "api.example.com": false, "http://localhost.example.com": false, "https://a:b@example.com": false} {
		if (safe(at) == nil) != ok {
			t.Errorf("%s: %v", at, safe(at))
		}
	}
}

// Android gives the name servers to the app and keeps no file of them.
func TestNameServersFromTheApp(t *testing.T) {
	pc, err := net.ListenPacket("udp", "127.0.0.9:53")
	if err != nil {
		t.Skip("needs the right to listen on port 53:", err)
	}
	defer pc.Close()
	asked := make(chan bool, 9)
	go func() {
		b := make([]byte, 512)
		for {
			n, from, err := pc.ReadFrom(b)
			if err != nil {
				return
			}
			asked <- true
			r := append([]byte(nil), b[:n]...)
			r[2], r[3] = 0x81, 0x83 // no such name
			_, _ = pc.WriteTo(r, from)
		}
	}()
	Names.Store(&[]string{"127.0.0.9"})
	defer Names.Store(nil)
	res := net.Resolver{PreferGo: true, Dial: lookup}
	_, _ = res.LookupHost(context.Background(), "ai.example.")
	select {
	case <-asked:
	default:
		t.Error("the phone's name server was not used")
	}
}
