package main

import (
	"bytes"
	"crypto/ecdsa"
	"crypto/sha256"
	"encoding/base64"
	"net"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"
)

func TestManagedTLS(t *testing.T) {
	base := t.TempDir()
	cfg := settings{TLSIP: "127.0.0.1", Port: 7000}
	setup, err := serverTLS(base, cfg)
	if err != nil {
		t.Fatal(err)
	}
	first, err := setup.GetCertificate(nil)
	if err != nil {
		t.Fatal(err)
	}
	leaf := first.Leaf
	if leaf.VerifyHostname(cfg.TLSIP) != nil || leaf.VerifyHostname("localhost") == nil || leaf.VerifyHostname("127.0.0.2") == nil {
		t.Fatal("IP SAN")
	}
	code, err := os.ReadFile(filepath.Join(base, "data", "connection.txt"))
	hash := sha256.Sum256(leaf.RawSubjectPublicKeyInfo)
	if err != nil || strings.TrimSpace(string(code)) != "127.0.0.1:7000#"+base64.StdEncoding.EncodeToString(hash[:]) {
		t.Fatal("connection code", err)
	}
	managed := ipCertificate{key: first.PrivateKey.(*ecdsa.PrivateKey), ip: net.ParseIP(cfg.TLSIP), pair: first}
	cached, err := managed.current(leaf.NotAfter.Add(-8 * 24 * time.Hour))
	if err != nil || cached != first {
		t.Fatal("reissued too soon", err)
	}
	for _, now := range []time.Time{leaf.NotAfter.Add(-6 * 24 * time.Hour), leaf.NotAfter.Add(90 * 24 * time.Hour)} {
		renewed, err := managed.current(now)
		if err != nil || !renewed.Leaf.NotAfter.After(now) || !bytes.Equal(leaf.RawSubjectPublicKeyInfo, renewed.Leaf.RawSubjectPublicKeyInfo) || renewed.Leaf.SerialNumber.Cmp(leaf.SerialNumber) == 0 {
			t.Fatal("renewal", err)
		}
	}
	second, err := serverTLS(base, cfg)
	if err != nil {
		t.Fatal(err)
	}
	next, err := second.GetCertificate(nil)
	if err != nil || !bytes.Equal(leaf.RawSubjectPublicKeyInfo, next.Leaf.RawSubjectPublicKeyInfo) {
		t.Fatal("changed key on restart", err)
	}
	key := filepath.Join(base, "data", "tls-key.pem")
	if runtime.GOOS != "windows" {
		if err = os.Chmod(key, 0644); err != nil {
			t.Fatal(err)
		}
		if _, err := serverTLS(base, cfg); err == nil {
			t.Fatal("publicly readable key")
		}
		if err = os.Chmod(key, 0600); err != nil {
			t.Fatal(err)
		}
	}
	if err = os.WriteFile(key, []byte("broken"), 0600); err != nil {
		t.Fatal(err)
	}
	if _, err := serverTLS(base, cfg); err == nil {
		t.Fatal("replaced corrupt key")
	}
	if err = os.Remove(key); err != nil {
		t.Fatal(err)
	}
	if _, err := serverTLS(base, cfg); err == nil {
		t.Fatal("silently replaced lost key")
	}
}

func TestTLSConfiguration(t *testing.T) {
	dir := t.TempDir()
	if c, err := serverTLS(dir, settings{}); err != nil || c != nil {
		t.Fatal("legacy UDP-only configuration", err)
	}
	if err := os.WriteFile(filepath.Join(dir, "fullchain.pem"), []byte("incomplete"), 0600); err != nil {
		t.Fatal(err)
	}
	if _, err := serverTLS(dir, settings{TLSIP: "127.0.0.1"}); err == nil {
		t.Fatal("unexpected fallback")
	}
	for _, ip := range []string{"0.0.0.0", "localhost", "::1", "224.0.0.1"} {
		_, err := readSettings([]byte(`{"host":"0.0.0.0","tlsIP":"` + ip + `","port":7000,"maxRooms":1,"requestsPerSecond":1,"inviteSeconds":1,"pairSeconds":1}`))
		if err == nil {
			t.Fatal("accepted invalid tlsIP", ip)
		}
	}
}
