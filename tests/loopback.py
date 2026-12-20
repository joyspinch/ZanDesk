"""Local endpoints for isolated ZanDesk server tests."""
import errno
import socket


def service_address():
    # HTTPS and the UDP directory use the same port. A free TCP port can
    # already be occupied by a UDP client (including the test itself).
    # Windows can hand out a consecutive range of ephemeral TCP ports that
    # UDP excludes, or vice versa. Alternate the allocator on each retry.
    for attempt in range(32):
        with socket.socket() as tcp, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            first, second = (tcp, udp) if attempt % 2 == 0 else (udp, tcp)
            first.bind(('127.0.0.1', 0))
            address = first.getsockname()
            try:
                second.bind(address)
            except OSError as error:
                if error.errno in (errno.EADDRINUSE, errno.EACCES, 10048, 10013):
                    continue
                raise
            return address
    raise RuntimeError('no common loopback TCP and UDP test port available')
