package main

import (
	"errors"
	"golang.org/x/sys/windows"
	"net"
	"syscall"
)

func exclusiveBind(lc *net.ListenConfig) {
	lc.Control = func(_, _ string, c syscall.RawConn) error {
		var optErr error
		err := c.Control(func(fd uintptr) {
			const exclusiveAddrUse = -5 // SO_EXCLUSIVEADDRUSE
			optErr = windows.SetsockoptInt(windows.Handle(fd), windows.SOL_SOCKET, exclusiveAddrUse, 1)
		})
		if err != nil {
			return err
		}
		return optErr
	}
}
func oversizedPacket(err error) bool { return errors.Is(err, windows.WSAEMSGSIZE) }
