"""Names for destinations: what to call an address, and whether what the user typed can be a host at all (Qt-free)."""

from __future__ import annotations

import re
import socket
from typing import List, Optional

from core.rc.ipclass import parse_ip

KNOWN_ADDRESSES = {
    "1.1.1.1": "Cloudflare", "1.0.0.1": "Cloudflare", "8.8.8.8": "Google DNS", "8.8.4.4": "Google DNS",
    "9.9.9.9": "Quad9", "149.112.112.112": "Quad9", "208.67.222.222": "OpenDNS", "208.67.220.220": "OpenDNS",
}

_LABEL = re.compile(r"^(?!-)[A-Za-z0-9_-]{1,63}(?<!-)$")


def display_name(host: str) -> str:
    return KNOWN_ADDRESSES.get(host, host)


def program_title(image: str) -> str:
    """'EmberReach.exe' -> 'Ember Reach'."""
    base = re.sub(r"\.exe$", "", image.strip(), flags=re.I)
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", base) or image


def clean_host(text: str) -> Optional[str]:
    """A host name or address out of what was typed (a pasted URL works too), or None when it cannot be one."""
    t = text.strip()
    t = re.sub(r"^[A-Za-z][A-Za-z0-9+.-]*://", "", t)
    t = t.split("/")[0].split("?")[0].rsplit("@", 1)[-1]
    if t.startswith("["):
        t = t[1:].split("]")[0]
    if parse_ip(t):
        return str(parse_ip(t))
    if t.count(":") == 1:
        t = t.split(":")[0]
        if parse_ip(t):
            return str(parse_ip(t))
    t = t.rstrip(".").lower()
    if not t or len(t) > 253 or not all(_LABEL.match(p) for p in t.split(".")):
        return None
    if all(p.isdigit() for p in t.split(".")):       # 1.2.3 or 999.1.1.1: a mistyped address, not a name
        return None
    return t


def resolve(host: str) -> Optional[str]:
    """First IPv4 address of a name, else its first IPv6 address, else None."""
    if parse_ip(host):
        return host
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_DGRAM)
    except (OSError, UnicodeError):
        return None
    v4 = [i[4][0] for i in infos if i[0] == socket.AF_INET]
    v6 = [i[4][0].split("%")[0] for i in infos if i[0] == socket.AF_INET6]
    return (v4 or v6 or [None])[0]


def reverse_dns(ip: str) -> str:
    try:
        return socket.gethostbyaddr(ip)[0]
    except (OSError, UnicodeError):
        return ""


def system_dns_servers() -> List[str]:
    """The DNS servers this PC is set to use (read from the system settings, nothing is sent)."""
    try:
        import dns.resolver
        servers = [str(s) for s in dns.resolver.Resolver().nameservers]
    except Exception:
        return []
    out: List[str] = []
    for s in servers:
        ip = parse_ip(s.split("%")[0])
        # fec0:0:0:ffff::1..3 are placeholders Windows lists when no IPv6 DNS server is set
        if ip is None or ip.is_loopback or str(ip).startswith("fec0:") or str(ip) in out:
            continue
        out.append(str(ip))
    return out
