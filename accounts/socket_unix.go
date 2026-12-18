//go:build !windows

package main

import "net"

func exclusiveBind(lc *net.ListenConfig) {}
func oversizedPacket(err error) bool     { return false }
