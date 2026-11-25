"""Look names up at a public DNS server instead of this machine's own.

10.13.2.3 is the domain controller of baysarb.com and answers for that name itself, so the
game's public names may not exist for it. The online checks ask Cloudflare's public resolver
and connect to what it answers, as a phone outside would. Only this process is affected.
Plain DNS on port 53, because this network drops DNS over HTTPS (seen on 25 Nov). A forged
answer could not fool a check: TLS proves that the name's real owner answers.
"""

import random
import socket
import struct
import sys

RESOLVER = ("1.1.1.1", 53)
A, IN, NXDOMAIN = 1, 1, 3


def question(name, number):
    """A DNS question for the IPv4 addresses of `name`."""
    labels = b"".join(bytes([len(part)]) + part for part in name.encode("ascii").split(b"."))
    return struct.pack("!6H", number, 0x0100, 1, 0, 0, 0) + labels + b"\0" + struct.pack("!2H", A, IN)


def skip_name(message, at):
    """The position after the name at `at`: labels, ended by a zero byte or a pointer."""
    while message[at]:
        if message[at] >= 0xC0:
            return at + 2
        at += 1 + message[at]
    return at + 1


def addresses(message):
    """The IPv4 addresses in a DNS answer; [] if the name does not exist."""
    _, flags, questions, answers, _, _ = struct.unpack("!6H", message[:12])
    if flags & 0x000F not in (0, NXDOMAIN):
        raise OSError(f"the DNS server answered with error {flags & 0x000F}")
    at = 12
    for _ in range(questions):
        at = skip_name(message, at) + 4
    found = []
    for _ in range(answers):
        at = skip_name(message, at)
        kind, _, _, length = struct.unpack("!2HIH", message[at:at + 10])
        at += 10
        if kind == A:
            found.append(socket.inet_ntoa(message[at:at + length]))
        at += length
    return found


def lookup(name, tries=3):
    """The IPv4 addresses of `name` as the rest of the world sees them."""
    number = random.randrange(0x10000)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(3)
        s.connect(RESOLVER)                     # only its answers are taken
        for _ in range(tries):
            s.send(question(name, number))
            try:
                message = s.recv(4096)
            except TimeoutError:
                continue
            if message[:2] == struct.pack("!H", number):
                return addresses(message)
    raise OSError(f"no answer from {RESOLVER[0]} about {name}")


def use_public_dns(*names):
    """From now on this process connects to the public addresses of `names`."""
    table = {}
    for name in names:
        found = lookup(name)
        if not found:
            sys.exit(f"{name} has no public address yet (DNS record missing?)")
        table[name] = found[0]
    real = socket.getaddrinfo

    def getaddrinfo(host, *args, **kwargs):
        name = host.decode() if isinstance(host, bytes) else host
        return real(table.get(name, host), *args, **kwargs)

    socket.getaddrinfo = getaddrinfo
    return table
