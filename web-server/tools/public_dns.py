"""Look names up at a public DNS server instead of this machine's own.

10.13.2.3 is the domain controller of baysarb.com and answers for that name itself, so the
game's public names do not exist for it. The online checks ask Cloudflare's public resolver
(DNS over HTTPS) and connect to what it answers, as a phone outside would. Only this
process is affected.
"""

import socket
import sys

import httpx

RESOLVER = "https://1.1.1.1/dns-query"


def lookup(name):
    """The IPv4 addresses of `name` as the rest of the world sees them."""
    r = httpx.get(RESOLVER, params={"name": name, "type": "A"},
                  headers={"accept": "application/dns-json"}, timeout=10)
    r.raise_for_status()
    return [a["data"] for a in r.json().get("Answer", []) if a["type"] == 1]


def use_public_dns(*names):
    """From now on this process connects to the public addresses of `names`."""
    table = {}
    for name in names:
        addresses = lookup(name)
        if not addresses:
            sys.exit(f"{name} has no public address yet (DNS record missing?)")
        table[name] = addresses[0]
    real = socket.getaddrinfo

    def getaddrinfo(host, *args, **kwargs):
        name = host.decode() if isinstance(host, bytes) else host
        return real(table.get(name, host), *args, **kwargs)

    socket.getaddrinfo = getaddrinfo
    return table
