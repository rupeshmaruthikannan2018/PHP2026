package server

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"math/big"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"

	"checkpost/internal/engine"
)

// A phone gets its own encrypted port and its own token. It can look, answer
// questions and stop servers. It cannot change settings, rules or apps, and
// the MCP traffic itself never uses this port.

const phonePort = 7817

type phone struct {
	ID    string    `json:"id"`
	Name  string    `json:"name"`
	Hash  string    `json:"hash"` // of its token, so the file is no use to a thief
	Added time.Time `json:"added"`
	Seen  time.Time `json:"seen"`
	stop  context.CancelFunc
	ctx   context.Context
}

// longUnseen is how long a paired phone may stay away. A phone that was sold,
// lost or forgotten must not be able to answer for its owner for ever.
const longUnseen = 60 * 24 * time.Hour

func (x *phone) old() bool { return time.Since(x.Seen) > longUnseen }

type phoneState struct {
	On     bool              `json:"on"`
	Port   int               `json:"port"`
	Phones map[string]*phone `json:"phones"`
	srv    *http.Server
	codes  map[string]time.Time
}

func (s *Server) loadPhones() {
	p := phoneState{Phones: map[string]*phone{}}
	if b, err := os.ReadFile(filepath.Join(s.dir, "phones.json")); err == nil {
		_ = json.Unmarshal(b, &p)
	}
	if p.Phones == nil {
		p.Phones = map[string]*phone{}
	}
	for id, x := range p.Phones {
		if x.old() {
			delete(p.Phones, id)
			continue
		}
		x.ctx, x.stop = context.WithCancel(context.Background())
	}
	p.codes = map[string]time.Time{}
	on := p.On
	p.On = false
	s.phone = p
	if on {
		if err := s.phoneOn(true); err != nil {
			log.Printf("checkpost: phones cannot connect: %v", err)
		}
	}
}

// savePhones needs the lock.
func (s *Server) savePhones() error {
	b, err := json.Marshal(s.phone)
	if err != nil {
		return err
	}
	f := filepath.Join(s.dir, "phones.json")
	if err := os.WriteFile(f+".new", b, 0o600); err != nil {
		return err
	}
	return os.Rename(f+".new", f)
}

// phoneOn opens or closes the port for phones.
func (s *Server) phoneOn(on bool) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if on == s.phone.On {
		return nil
	}
	if !on {
		_ = s.phone.srv.Close()
		s.phone.On, s.phone.srv, s.phone.codes = false, nil, map[string]time.Time{}
		return s.savePhones()
	}
	cert, err := s.certificate()
	if err != nil {
		return err
	}
	var ln net.Listener
	first := s.phone.Port // a paired phone remembers the address, so keep the port
	if first == 0 {
		first = phonePort
	}
	for i := range 20 {
		if ln, err = net.Listen("tcp4", fmt.Sprintf("0.0.0.0:%d", first+i)); err == nil {
			break
		}
	}
	if err != nil {
		return err
	}
	s.phone.On, s.phone.Port = true, ln.Addr().(*net.TCPAddr).Port
	s.E.PhonePort(s.phone.Port)
	srv := &http.Server{Handler: s.phoneRoutes(s.phone.Port), ReadHeaderTimeout: 10 * time.Second, IdleTimeout: 2 * time.Minute, MaxHeaderBytes: 16 << 10,
		TLSConfig: &tls.Config{Certificates: []tls.Certificate{cert}, MinVersion: tls.VersionTLS12}, ErrorLog: log.New(quiet{}, "", 0)}
	s.phone.srv = srv
	go func() { _ = srv.ServeTLS(ln, "", "") }()
	return s.savePhones()
}

// quiet drops handshake complaints, which every phone causes until its owner
// accepts the certificate.
type quiet struct{}

func (quiet) Write(b []byte) (int, error) { return len(b), nil }

// certificate returns this computer's own certificate, made once.
func (s *Server) certificate() (tls.Certificate, error) {
	f := filepath.Join(s.dir, "phone-key.json")
	var kept struct{ Cert, Key []byte }
	if b, err := os.ReadFile(f); err == nil && json.Unmarshal(b, &kept) == nil {
		if k, err := x509.ParseECPrivateKey(kept.Key); err == nil {
			if c, err := x509.ParseCertificate(kept.Cert); err == nil && time.Now().Add(24*time.Hour).Before(c.NotAfter) {
				return tls.Certificate{Certificate: [][]byte{kept.Cert}, PrivateKey: k}, nil
			}
		}
	}
	k, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return tls.Certificate{}, err
	}
	n, err := rand.Int(rand.Reader, new(big.Int).Lsh(big.NewInt(1), 120))
	if err != nil {
		return tls.Certificate{}, err
	}
	t := &x509.Certificate{SerialNumber: n, Subject: pkix.Name{CommonName: "Checkpost on this computer"}, NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().AddDate(2, 0, 0),
		KeyUsage: x509.KeyUsageDigitalSignature, ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth}, DNSNames: []string{"checkpost.local"}}
	der, err := x509.CreateCertificate(rand.Reader, t, t, &k.PublicKey, k)
	if err != nil {
		return tls.Certificate{}, err
	}
	key, err := x509.MarshalECPrivateKey(k)
	if err != nil {
		return tls.Certificate{}, err
	}
	kept.Cert, kept.Key = der, key
	b, _ := json.Marshal(kept)
	if err := os.WriteFile(f, b, 0o600); err != nil {
		return tls.Certificate{}, err
	}
	return tls.Certificate{Certificate: [][]byte{der}, PrivateKey: k}, nil
}

func hash(s string) string { h := sha256.Sum256([]byte(s)); return hex.EncodeToString(h[:]) }

type phoneKey struct{}

func (s *Server) phoneRoutes(port int) http.Handler {
	m := http.NewServeMux()
	m.HandleFunc("/", page)
	m.HandleFunc("POST /api/login", s.pair)
	a := func(p string, f func(http.ResponseWriter, *http.Request, *phone)) {
		m.HandleFunc(p, func(w http.ResponseWriter, r *http.Request) {
			h := hash(r.Header.Get("X-Checkpost-Token"))
			s.mu.Lock()
			var x *phone
			for id, y := range s.phone.Phones {
				if y.Hash != h {
					continue
				}
				if y.old() {
					y.stop()
					delete(s.phone.Phones, id)
					_ = s.savePhones()
					continue
				}
				kept := y.Seen
				x, y.Seen = y, time.Now()
				if time.Since(kept) > 24*time.Hour { // so that a restart does not forget it
					_ = s.savePhones()
				}
			}
			s.mu.Unlock()
			if x == nil {
				http.Error(w, "This phone is not paired.", http.StatusUnauthorized)
				return
			}
			f(w, r, x)
		})
	}
	a("GET /api/stream", func(w http.ResponseWriter, r *http.Request, x *phone) {
		ctx, stop := context.WithCancel(r.Context())
		defer stop()
		defer context.AfterFunc(x.ctx, stop)() // unpairing ends it at once
		s.stream(w, r.WithContext(context.WithValue(ctx, phoneKey{}, true)))
	})
	a("POST /api/answer", func(w http.ResponseWriter, r *http.Request, x *phone) {
		var v struct {
			ID             int64
			Digest, Choice string
		}
		if body(w, r, &v) {
			done(w, s.E.AnswerFrom(x.Name, v.ID, v.Digest, v.Choice, ""))
		}
	})
	a("POST /api/pause", func(w http.ResponseWriter, r *http.Request, _ *phone) {
		var v struct {
			Server string
			On     bool
		}
		if body(w, r, &v) {
			s.E.Pause(v.Server, v.On)
			w.WriteHeader(204)
		}
	})
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		host, p, err := net.SplitHostPort(r.Host)
		if err != nil || p != fmt.Sprint(port) || net.ParseIP(host) == nil { // a name could be pointed here by another site
			http.Error(w, "wrong host", http.StatusForbidden)
			return
		}
		if o := r.Header.Get("Origin"); o != "" && o != "https://"+r.Host {
			http.Error(w, "wrong origin", http.StatusForbidden)
			return
		}
		r.Body = http.MaxBytesReader(w, r.Body, 64<<10)
		m.ServeHTTP(w, r)
	})
}

// pair swaps a one-time code for a token that belongs to one phone.
func (s *Server) pair(w http.ResponseWriter, r *http.Request) {
	var v struct{ Code string }
	if !body(w, r, &v) {
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	t, ok := s.phone.codes[v.Code]
	delete(s.phone.codes, v.Code)
	if !ok || time.Now().After(t) {
		http.Error(w, "This code was already used or is too old. Show a new one on the computer.", http.StatusUnauthorized)
		return
	}
	ua, name := r.UserAgent(), "Phone"
	for _, k := range []string{"iPhone", "iPad", "Android"} {
		if strings.Contains(ua, k) {
			name = map[string]string{"iPhone": "iPhone", "iPad": "iPad", "Android": "Android phone"}[k]
			break
		}
	}
	token := random(24)
	x := &phone{ID: random(4), Name: name, Hash: hash(token), Added: time.Now(), Seen: time.Now()}
	x.ctx, x.stop = context.WithCancel(context.Background())
	s.phone.Phones[x.ID] = x
	if err := s.savePhones(); err != nil {
		http.Error(w, err.Error(), http.StatusInternalServerError)
		return
	}
	reply(w, map[string]string{"token": token})
}

// addresses lists where a phone in the same network finds this computer, the
// usual one first.
func addresses() []string {
	first := ""
	if c, err := net.Dial("udp4", "192.0.2.1:9"); err == nil { // sends nothing, only picks a route
		first = c.LocalAddr().(*net.UDPAddr).IP.String()
		c.Close()
	}
	var out []string
	ifs, _ := net.Interfaces()
	for _, i := range ifs {
		if i.Flags&net.FlagUp == 0 || i.Flags&net.FlagLoopback != 0 {
			continue
		}
		as, _ := i.Addrs()
		for _, a := range as {
			if n, ok := a.(*net.IPNet); ok && n.IP.To4() != nil && !n.IP.IsLinkLocalUnicast() {
				out = append(out, n.IP.String())
			}
		}
	}
	sort.SliceStable(out, func(a, b int) bool { return out[a] == first && out[b] != first })
	return out
}

// phoneAPI is for the dashboard on the computer.
func (s *Server) phoneAPI(a func(string, http.HandlerFunc)) {
	a("GET /api/phone", func(w http.ResponseWriter, _ *http.Request) {
		s.mu.Lock()
		defer s.mu.Unlock()
		list := []map[string]any{}
		for _, p := range s.phone.Phones {
			list = append(list, map[string]any{"id": p.ID, "name": p.Name, "added": p.Added, "seen": p.Seen})
		}
		sort.Slice(list, func(a, b int) bool { return list[a]["added"].(time.Time).Before(list[b]["added"].(time.Time)) })
		reply(w, map[string]any{"on": s.phone.On, "phones": list, "addresses": addresses()})
	})
	a("POST /api/phone", func(w http.ResponseWriter, r *http.Request) {
		var v struct{ On bool }
		if body(w, r, &v) {
			done(w, s.phoneOn(v.On))
		}
	})
	a("POST /api/phone/code", func(w http.ResponseWriter, r *http.Request) {
		var v struct{ Address string }
		if !body(w, r, &v) {
			return
		}
		if net.ParseIP(v.Address) == nil {
			done(w, errors.New("this computer is in no network a phone could reach"))
			return
		}
		s.mu.Lock()
		on, port := s.phone.On, s.phone.Port
		c := random(16)
		if on {
			s.phone.codes = map[string]time.Time{c: time.Now().Add(5 * time.Minute)} // only the code on screen works
		}
		s.mu.Unlock()
		if !on {
			done(w, errors.New("turn on phone access first"))
			return
		}
		u := (&url.URL{Scheme: "https", Host: fmt.Sprintf("%s:%d", v.Address, port), Path: "/", Fragment: c}).String()
		m, err := qr(u)
		if err != nil {
			done(w, err)
			return
		}
		reply(w, map[string]any{"url": u, "code": m})
	})
	a("POST /api/phone/forget", func(w http.ResponseWriter, r *http.Request) {
		var v struct{ ID string }
		if !body(w, r, &v) {
			return
		}
		s.mu.Lock()
		defer s.mu.Unlock()
		if p := s.phone.Phones[v.ID]; p != nil {
			p.stop()
			delete(s.phone.Phones, v.ID)
		}
		done(w, s.savePhones())
	})
}

// forPhone leaves out what a phone has no use for.
func forPhone(raw json.RawMessage) json.RawMessage {
	var m map[string]json.RawMessage
	if json.Unmarshal(raw, &m) != nil {
		return nil
	}
	m["config"], _ = json.Marshal(engine.Config{})
	b, _ := json.Marshal(m)
	return b
}
