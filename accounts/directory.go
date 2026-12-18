package main

import (
	"context"
	"encoding/binary"
	"fmt"
	"net"
	"net/netip"
	"time"
)

type room struct {
	host, guest netip.AddrPort
	expires     time.Time
	relay       *relayPair
}

// Keep the v1 wire format compatible with the original Zan clients. One loop
// owns the bounded, transient invitation table. Relay envelopes use a separate version and budget.
func serveDirectory(c net.PacketConn, cfg settings, stats *serviceStats) error {
	rooms := make(map[[16]byte]room)
	var packet [1201]byte
	var budget relayBudget
	var next time.Time
	count := 0
	for {
		n, addr, err := c.ReadFrom(packet[:])
		if err != nil {
			if oversizedPacket(err) {
				continue
			}
			return err
		}
		if n != 20 && (cfg.DisableRelay || n < relayHeader || n > 1200 || packet[0] != 'Z' || packet[1] != 'D' || packet[2] != 4) {
			continue
		}
		now := time.Now()
		if !now.Before(next) {
			next = now.Add(time.Second)
			count = 0
			for key, r := range rooms {
				if !now.Before(r.expires) {
					delete(rooms, key)
					stats.rooms.Store(uint64(len(rooms)))
				}
			}
		}
		if n != 20 {
			tag := [16]byte(packet[4:20])
			r, ok := rooms[tag]
			if ok && r.guest.IsValid() && now.Before(r.expires) {
				dst := r.route(packet[:n], addr.(*net.UDPAddr).AddrPort(), now, &budget)
				rooms[tag] = r
				if dst.IsValid() {
					if sent, err := c.WriteTo(packet[:n], net.UDPAddrFromAddrPort(dst)); err == nil && packet[3] == 4 {
						stats.relayBytes.Add(uint64(sent))
						stats.relayPackets.Add(1)
					}
				}
			}
			continue
		}
		stats.registrations.Add(1)
		if count >= cfg.RequestsPerSecond {
			stats.rateDrops.Add(1)
			continue
		}
		count++
		role := packet[3]
		if packet[0] != 'Z' || packet[1] != 'D' || packet[2] != 1 || (role != 1 && role != 2 && role != 6) {
			continue
		}
		peer := addr.(*net.UDPAddr).AddrPort()
		if peer.Port() == 0 {
			continue
		}
		key := [16]byte(packet[4:20])
		r, ok := rooms[key]
		if ok && !now.Before(r.expires) {
			delete(rooms, key)
			stats.rooms.Store(uint64(len(rooms)))
			ok = false
		}
		if !ok {
			if role == 6 {
				continue
			}
			if role == 2 {
				packet[3] = 5
				c.WriteTo(packet[:20], addr)
				continue
			}
			if len(rooms) >= cfg.MaxRooms {
				stats.fullDrops.Add(1)
				continue
			}
			r.host = peer
		}
		owner := peer == r.host
		if role == 6 {
			if owner {
				delete(rooms, key)
				stats.rooms.Store(uint64(len(rooms)))
			}
			continue
		}
		if (role == 1) != owner {
			if role == 1 && !r.guest.IsValid() {
				packet[3] = 7
				c.WriteTo(packet[:20], addr)
			}
			continue
		}
		if role == 2 {
			if !r.guest.IsValid() {
				stats.pairs.Add(1)
				r.guest = peer
				r.expires = now.Add(time.Duration(cfg.PairSeconds) * time.Second)
				rooms[key] = r
			} else if peer != r.guest {
				continue
			}
		}
		if !r.guest.IsValid() {
			r.expires = now.Add(time.Duration(cfg.InviteSeconds) * time.Second)
			rooms[key] = r
			stats.rooms.Store(uint64(len(rooms)))
			packet[3] = 3
			c.WriteTo(packet[:20], addr)
			continue
		}
		other := r.host
		if owner {
			other = r.guest
		}
		packet[3] = 4
		ip := other.Addr().As4()
		copy(packet[20:24], ip[:])
		binary.BigEndian.PutUint16(packet[24:], other.Port())
		c.WriteTo(packet[:26], addr)
	}
}

func listenDirectory(address string) (net.PacketConn, error) {
	var lc net.ListenConfig
	exclusiveBind(&lc)
	conn, err := lc.ListenPacket(context.Background(), "udp4", address)
	if err != nil {
		return nil, fmt.Errorf("Cannot bind UDP %s (socket error: %w)", address, err)
	}
	return conn, nil
}
