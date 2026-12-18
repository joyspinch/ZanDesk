package main

import (
	"crypto/rand"
	"crypto/subtle"
	"net/netip"
	"time"
)

// ZD, v4, kind, invitation tag (16), per-endpoint return ticket (16).
// A ticket confirms a return route only. Endpoints still perform SRP and
// authenticate every data packet. No destination is read from a datagram.
const relayHeader = 36

type relayBudget struct {
	next           time.Time
	bytes, packets int
}

func (b *relayBudget) allow(now time.Time, n, byteLimit, packetLimit int) bool {
	if !now.Before(b.next) {
		*b = relayBudget{next: now.Add(time.Second)}
	}
	if b.bytes+n > byteLimit || b.packets >= packetLimit {
		return false
	}
	b.bytes += n
	b.packets++
	return true
}

type relayEnd struct {
	ticket       [16]byte
	issued, seen time.Time
}

type relayPair struct {
	ends   [2]relayEnd
	limit  time.Time
	budget relayBudget
}

func (r *room) route(packet []byte, src netip.AddrPort, now time.Time, global *relayBudget) netip.AddrPort {
	var drop netip.AddrPort
	idx := 0
	dst := r.guest
	if src == r.guest {
		idx = 1
		dst = r.host
	} else if src != r.host {
		return drop
	}
	request := packet[3] == 1 && len(packet) == relayHeader
	if request && r.relay == nil {
		r.relay = &relayPair{limit: now.Add(30 * time.Minute)}
	}
	pair := r.relay
	if pair == nil || !now.Before(pair.limit) {
		return drop
	}
	from, to := &pair.ends[idx], &pair.ends[1-idx]
	ticket := packet[20:relayHeader]
	if request {
		if !from.issued.IsZero() && now.Sub(from.issued) < 300*time.Millisecond {
			return drop
		}
		if !global.allow(now, len(packet), 16<<20, 24000) {
			return drop
		}
		if from.issued.IsZero() {
			rand.Read(from.ticket[:])
		}
		from.issued = now
		packet[3] = 2
		copy(ticket, from.ticket[:])
		return src
	}
	if packet[3] != 3 || len(packet) < relayHeader+45 || len(packet) > relayHeader+1145 || from.issued.IsZero() || subtle.ConstantTimeCompare(ticket, from.ticket[:]) != 1 {
		return drop
	}
	if !pair.budget.allow(now, len(packet), 2<<20, 2500) || !global.allow(now, len(packet), 16<<20, 24000) {
		return drop
	}
	from.seen = now
	if to.seen.IsZero() || now.Sub(to.seen) > 12*time.Second {
		return drop
	}
	// Only traffic from both original, confirmed endpoints can extend the lease.
	until := to.seen.Add(12 * time.Second)
	if until.After(pair.limit) {
		until = pair.limit
	}
	if until.After(r.expires) {
		r.expires = until
	}
	packet[3] = 4
	copy(ticket, to.ticket[:])
	return dst
}
