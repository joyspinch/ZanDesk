package main

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"testing"
)

func TestAccounts(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "data.db")
	db, err := openStore(path)
	if err != nil {
		t.Fatal(err)
	}
	srv := httptest.NewTLSServer(newAPI(db))
	defer func() { srv.Close(); db.db.Close() }()
	call := func(op, token string, in request, code int) response {
		t.Helper()
		buf, _ := json.Marshal(in)
		r, _ := http.NewRequest("POST", srv.URL+"/v1/"+op, bytes.NewReader(buf))
		if token != "" {
			r.Header.Set("Authorization", "Bearer "+token)
		}
		res, err := srv.Client().Do(r)
		if err != nil {
			t.Fatal(err)
		}
		defer res.Body.Close()
		if res.Header.Get("Cache-Control") != "no-store" {
			t.Fatal("sensitive response must not be cached")
		}
		if res.StatusCode != code {
			t.Fatalf("%s: got %d want %d", op, res.StatusCode, code)
		}
		var out response
		if code == 200 {
			if err = json.NewDecoder(res.Body).Decode(&out); err != nil {
				t.Fatal(err)
			}
		}
		return out
	}
	user := request{Name: "Helper_01", Password: "a-synthetic-password"}
	call("register", "", request{Name: "bad", Password: "short"}, 400)
	call("register", "", request{Name: "bad", Password: "           "}, 400)
	call("register", "", request{Name: "Key", Password: user.Password}, 400)
	a := call("register", "", user, 200).Token
	call("register", "", user, 409)
	call("login", "", request{Name: user.Name, Password: "wrong-password"}, 401)
	b := call("login", "", user, 200).Token
	third := call("register", "", request{Name: "other", Password: user.Password}, 200).Token
	if a == b || len(a) != 64 {
		t.Fatal("independent logins")
	}
	_, s1, h1, _ := db.credentials("helper_01")
	_, s2, h2, _ := db.credentials("other")
	if len(s1) != 16 || len(h1) != 32 || bytes.Equal(s1, s2) || bytes.Equal(h1, h2) || bytes.Equal(h1, []byte(user.Password)) {
		t.Fatal("password storage")
	}
	d := request{ID: "0000000123456789", Note: "客厅电脑 🖥"}
	call("seen", "", d, 401)
	call("seen", a, request{ID: "12345678"}, 400)
	call("seen", a, d, 200)
	call("edit", a, d, 200)
	call("seen", b, d, 200)
	call("import", a, request{Devices: []device{{d.ID, "old"}, {"1122334455667788", "laptop"}}}, 200)
	call("edit", third, d, 404)
	call("delete", third, d, 200)
	if len(call("list", third, request{}, 200).Devices) != 0 {
		t.Fatal("cross-account read")
	}
	srv.Close()
	db.db.Close()
	db, err = openStore(path)
	if err != nil {
		t.Fatal(err)
	}
	srv = httptest.NewTLSServer(newAPI(db))
	items := call("list", b, request{}, 200).Devices
	if len(items) != 2 || items[0].Note != d.Note || items[0].ID != d.ID {
		t.Fatal("sync after restart", items)
	}
	binding := request{ID: d.ID, Proof: "0123456789012345678901234567890123456789012345678901234567890123"}
	other := request{ID: d.ID, Proof: "1123456789012345678901234567890123456789012345678901234567890123"}
	call("seen", b, request{ID: d.ID, Password: "unused"}, 400)
	call("list", b, request{Password: "unused"}, 400)
	call("bind", a, request{ID: d.ID}, 400)
	call("heartbeat", b, binding, 409)
	call("bind", a, binding, 200)
	call("bind", b, other, 409)
	call("heartbeat", b, other, 409)
	call("heartbeat", third, binding, 409)
	if call("seen", third, d, 200).Devices[0].Presence != "" {
		t.Fatal("cross-account presence")
	}
	call("unbind", third, d, 200)
	if call("list", b, request{}, 200).Devices[0].Presence != "online" {
		t.Fatal("presence missing")
	}
	if _, err = db.db.Exec(`UPDATE bindings SET updated=updated-91`); err != nil {
		t.Fatal(err)
	}
	if call("list", b, request{}, 200).Devices[0].Presence != "offline" {
		t.Fatal("stale presence")
	}
	call("heartbeat", a, binding, 200)
	call("logout", a, request{}, 204)
	if call("list", b, request{}, 200).Devices[0].Presence != "offline" {
		t.Fatal("presence after logout")
	}
	a = call("login", "", user, 200).Token
	call("heartbeat", a, binding, 200)
	if call("unbind", b, d, 200).Devices[0].Presence != "" {
		t.Fatal("unbind")
	}
	call("heartbeat", a, binding, 409)
	call("bind", a, binding, 200)
	call("delete", b, d, 200)
	call("heartbeat", a, binding, 409)
	call("edit", a, d, 404)
	call("logout", a, request{}, 204)
	call("list", a, request{}, 401)
	if len(call("list", b, request{}, 200).Devices) != 1 {
		t.Fatal("logout affected another login")
	}
	if _, err = db.db.Exec(`UPDATE sessions SET expires=0`); err != nil {
		t.Fatal(err)
	}
	call("list", b, request{}, 401)
}

func TestTransportAndLimits(t *testing.T) {
	a := newAPI(nil)
	for _, url := range []string{"http://localhost/v1/login", "https://localhost/v1/list?query=test"} {
		reply := httptest.NewRecorder()
		a.ServeHTTP(reply, httptest.NewRequest("POST", url, nil))
		if reply.Code != 404 {
			t.Fatalf("accepted unsafe transport or query: %d", reply.Code)
		}
	}
	for i := 0; i < 12; i++ {
		if !a.allowed("127.0.0.1:1234", true) {
			t.Fatal("early rate limit")
		}
	}
	if a.allowed("127.0.0.1:4321", true) || !a.allowed("127.0.0.1:1234", false) || !a.allowed("127.0.0.2:1234", true) {
		t.Fatal("authentication rate limit")
	}
}
