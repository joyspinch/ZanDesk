package main

import (
	"bytes"
	"net/netip"
	"testing"
	"time"
)

func TestRelayPair(t *testing.T) {
	now := time.Unix(1700000000, 0)
	host := netip.MustParseAddrPort("127.0.0.1:10001")
	guest := netip.MustParseAddrPort("127.0.0.1:10002")
	stranger := netip.MustParseAddrPort("127.0.0.1:10003")
	r := room{host: host, guest: guest, expires: now.Add(5 * time.Second)}
	var budget relayBudget
	request := func() []byte { b := make([]byte, relayHeader); copy(b, []byte{'Z', 'D', 4, 1}); return b }
	if r.route(request(), stranger, now, &budget).IsValid() || r.relay != nil {
		t.Fatal("unpaired ticket request")
	}
	issue := func(addr netip.AddrPort) []byte {
		b := request()
		if r.route(b, addr, now, &budget) != addr || b[3] != 2 || bytes.Equal(b[20:], make([]byte, 16)) {
			t.Fatal("ticket response")
		}
		if r.route(request(), addr, now, &budget).IsValid() {
			t.Fatal("ticket throttle")
		}
		b[3] = 3
		return append(b, bytes.Repeat([]byte{7}, 45)...)
	}
	a, b := issue(host), issue(guest)
	if bytes.Equal(a[20:36], b[20:36]) {
		t.Fatal("shared tickets")
	}
	if r.route(b, host, now, &budget).IsValid() || r.route(a, stranger, now, &budget).IsValid() || !r.relay.ends[0].seen.IsZero() {
		t.Fatal("wrong ticket or endpoint accepted")
	}
	if r.route(a[:len(a)-1], host, now, &budget).IsValid() || !r.relay.ends[0].seen.IsZero() {
		t.Fatal("short packet accepted")
	}
	if r.route(a, host, now, &budget).IsValid() {
		t.Fatal("forward before return path confirmed")
	}
	wire := bytes.Clone(b)
	if r.route(wire, guest, now, &budget) != host || wire[3] != 4 || !bytes.Equal(wire[20:36], a[20:36]) || !bytes.Equal(wire[36:], b[36:]) {
		t.Fatal("incorrect destination, ticket or payload")
	}
	if !r.expires.Equal(now.Add(12 * time.Second)) {
		t.Fatal("incorrect lease extension")
	}
	if r.route(bytes.Clone(a), host, now, &budget) != guest {
		t.Fatal("reverse path")
	}
	if r.route(a, host, now.Add(13*time.Second), &budget).IsValid() {
		t.Fatal("inactive destination")
	}
	if r.route(request(), host, now.Add(30*time.Minute), &budget).IsValid() {
		t.Fatal("expired room")
	}
}

func TestRelayBudget(t *testing.T) {
	var b relayBudget
	now := time.Unix(1700000000, 0)
	if !b.allow(now, 90, 100, 2) || b.allow(now, 11, 100, 2) || !b.allow(now, 9, 100, 2) || b.allow(now, 1, 100, 2) {
		t.Fatal("byte/packet cap")
	}
	if !b.allow(now.Add(time.Second), 100, 100, 2) {
		t.Fatal("budget did not reset")
	}
}
