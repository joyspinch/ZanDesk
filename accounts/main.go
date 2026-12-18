// Account API for ZanDeskServer. Remote control credentials stay on the clients.
package main

import (
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"golang.org/x/crypto/argon2"
	"io"
	"net"
	"net/http"
	"regexp"
	"strings"
	"sync"
	"time"
	"unicode"
	"unicode/utf8"
)

type request struct {
	Name          string   `json:"name,omitempty"`
	Password      string   `json:"password,omitempty"`
	ID            string   `json:"id,omitempty"`
	Note          string   `json:"note,omitempty"`
	Devices       []device `json:"devices,omitempty"`
	Proof         string   `json:"proof,omitempty"`
	sessionDigest []byte
}
type response struct {
	Token   string     `json:"token,omitempty"`
	Devices []snapshot `json:"devices"`
}

var validName = regexp.MustCompile(`^[A-Za-z0-9_]{3,32}$`)
var validProof = regexp.MustCompile(`^[0-9]{64}$`)
var validID = regexp.MustCompile(`^[0-9]{16}$`)

func validDevice(d device) bool {
	return validID.MatchString(d.ID) && len(d.Note) <= 120 && strings.IndexFunc(d.Note, unicode.IsControl) < 0
}

type api struct {
	db      *store
	workers chan struct{}
	mu      sync.Mutex
	minute  int64
	counts  map[string]int
}

func newAPI(db *store) *api { return &api{db: db, workers: make(chan struct{}, 2)} }
func (a *api) allowed(addr string, auth bool) bool {
	ip, _, _ := net.SplitHostPort(addr)
	if auth {
		return a.take("auth/"+ip, 12)
	}
	return a.take("sync/"+ip, 120)
}

// Presence bursts from many managed devices must not starve interactive edits.
// Limit aggregate work before lookup, then independently budget each valid session.
func (a *api) allowPresence(addr string) bool {
	ip, _, _ := net.SplitHostPort(addr)
	return a.take("presence/"+ip, 1200)
}
func (a *api) take(ip string, limit int) bool {
	a.mu.Lock()
	defer a.mu.Unlock()
	minute := time.Now().Unix() / 60
	if a.minute != minute {
		a.minute = minute
		a.counts = make(map[string]int)
	}
	if len(a.counts) >= 20000 || a.counts[ip] >= limit {
		return false
	}
	a.counts[ip]++
	return true
}
func fingerprint(token string) []byte { d := sha256.Sum256([]byte(token)); return d[:] }
func (a *api) authenticate(create bool, in request) (int64, string, int) {
	if !validName.MatchString(in.Name) || len(in.Password) > 256 || utf8.RuneCountInString(in.Password) < 10 || strings.TrimSpace(in.Password) == "" {
		return 0, "", 400
	}
	name := strings.ToLower(in.Name)
	select {
	case a.workers <- struct{}{}:
		defer func() { <-a.workers }()
	default:
		return 0, "", 429
	}
	var owner int64
	var expected []byte
	salt := make([]byte, 16)
	rand.Read(salt)
	if !create {
		id, stored, hash, err := a.db.credentials(name)
		if err != nil && err != sql.ErrNoRows {
			return 0, "", 500
		}
		if err == nil {
			owner, salt, expected = id, stored, hash
		}
	}
	// argon2id_v1: 64 MiB, 3 passes, 2 lanes, independent 128-bit salts.
	derived := argon2.IDKey([]byte(in.Password), salt, 3, 64*1024, 2, 32)
	if !create && subtle.ConstantTimeCompare(expected, derived) != 1 {
		return 0, "", 401
	}
	secret := make([]byte, 32)
	rand.Read(secret)
	token := hex.EncodeToString(secret)
	id, err := a.db.issue(name, owner, salt, derived, fingerprint(token))
	if err == duplicate {
		return 0, "", 409
	}
	if err != nil {
		return 0, "", 500
	}
	return id, token, 200
}
func (a *api) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("Content-Type", "application/json")
	if r.TLS == nil || r.URL.RawQuery != "" || r.Method != "POST" || !strings.HasPrefix(r.URL.Path, "/v1/") {
		w.WriteHeader(404)
		return
	}
	op := strings.TrimPrefix(r.URL.Path, "/v1/")
	auth := op == "register" || op == "login"
	if (op == "heartbeat" && !a.allowPresence(r.RemoteAddr)) || (op != "heartbeat" && !a.allowed(r.RemoteAddr, auth)) {
		w.Header().Set("Retry-After", "60")
		w.WriteHeader(429)
		return
	}
	var in request
	dec := json.NewDecoder(http.MaxBytesReader(w, r.Body, 96<<10))
	dec.DisallowUnknownFields()
	// Decode only the fields for this operation. Account credentials have no
	// place in history, presence or binding requests.
	var input any
	switch op {
	case "login", "register":
		input = &struct{ Name, Password *string }{&in.Name, &in.Password}
	case "seen", "edit", "delete", "unbind":
		input = &struct{ ID, Note *string }{&in.ID, &in.Note}
	case "import":
		input = &struct{ Devices *[]device }{&in.Devices}
	case "bind", "heartbeat":
		input = &struct{ ID, Proof *string }{&in.ID, &in.Proof}
	default:
		input = &struct{}{}
	}
	if dec.Decode(input) != nil || dec.Decode(new(any)) != io.EOF {
		w.WriteHeader(400)
		return
	}
	var owner int64
	var out response
	var err error
	if auth {
		var status int
		owner, out.Token, status = a.authenticate(op == "register", in)
		if status != 200 {
			w.WriteHeader(status)
			return
		}
	} else {
		token, ok := strings.CutPrefix(r.Header.Get("Authorization"), "Bearer ")
		if !ok || len(token) != 64 {
			w.WriteHeader(401)
			return
		}
		in.sessionDigest = fingerprint(token)
		owner, err = a.db.session(in.sessionDigest, op == "logout")
		if err == sql.ErrNoRows {
			w.WriteHeader(401)
			return
		}
		if err != nil {
			w.WriteHeader(500)
			return
		}
		if op == "heartbeat" && !a.take("beat/"+string(in.sessionDigest), 6) {
			w.Header().Set("Retry-After", "60")
			w.WriteHeader(http.StatusTooManyRequests)
			return
		}
		switch op {
		case "logout":
			w.WriteHeader(204)
			return
		case "list":
		case "bind", "heartbeat":
			if !validID.MatchString(in.ID) || !validProof.MatchString(in.Proof) {
				w.WriteHeader(400)
				return
			}
		case "seen", "edit", "delete", "unbind":
			if !validDevice(device{in.ID, in.Note}) {
				w.WriteHeader(400)
				return
			}
		case "import":
			if len(in.Devices) > historyLimit {
				w.WriteHeader(400)
				return
			}
			for _, d := range in.Devices {
				if !validDevice(d) {
					w.WriteHeader(400)
					return
				}
			}
		default:
			w.WriteHeader(404)
			return
		}
	}
	out.Devices, err = a.db.devices(owner, op, in)
	if err == bindingConflict {
		w.WriteHeader(409)
		return
	}
	if err == sql.ErrNoRows {
		w.WriteHeader(404)
		return
	}
	if err != nil {
		w.WriteHeader(500)
		return
	}
	json.NewEncoder(w).Encode(out)
}
