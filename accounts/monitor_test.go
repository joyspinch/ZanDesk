package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestSharedOffice(t *testing.T) {
	a := newAPI(nil)
	const office = "127.0.0.1:1234"
	for i := 0; i < 400; i++ {
		if !a.allowPresence(office) {
			t.Fatal("200 devices reporting twice")
		}
	}
	if !a.allowed(office, false) {
		t.Fatal("presence exhausted editing budget")
	}
	for i := 0; i < 6; i++ {
		if !a.take("beat/test", 6) {
			t.Fatal("early presence limit")
		}
	}
	if a.take("beat/test", 6) {
		t.Fatal("per-session budget")
	}
}
func TestLocalMonitor(t *testing.T) {
	db, err := openStore(filepath.Join(t.TempDir(), "monitor.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer db.db.Close()
	stats := &serviceStats{started: time.Now(), db: db, capacity: 1024, rate: 4000}
	stats.observe(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(429) })).ServeHTTP(httptest.NewRecorder(), httptest.NewRequest("POST", "/v1/seen", nil))
	const addr = "127.0.0.1:9701"
	handler := stats.handler(addr)
	call := func(method, host, path string, code int) string {
		w := httptest.NewRecorder()
		handler.ServeHTTP(w, httptest.NewRequest(method, "http://"+host+path, nil))
		if w.Code != code {
			t.Fatalf("%s got %d", path, w.Code)
		}
		return w.Body.String()
	}
	var snapshot report
	if json.Unmarshal([]byte(call("GET", addr, "/metrics", 200)), &snapshot) != nil || snapshot.Throttled != 1 || snapshot.AccountRequests != 1 || !snapshot.Healthy {
		t.Fatal(snapshot)
	}
	if !strings.Contains(call("GET", addr, "/", 200), "服务运行中") {
		t.Fatal("overview")
	}
	call("GET", addr, "/healthz", 200)
	call("GET", "external.invalid", "/metrics", 404)
	call("POST", addr, "/", 404)
	db.db.Close()
	call("GET", addr, "/healthz", 503)
}
