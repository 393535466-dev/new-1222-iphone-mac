"""Discover the Mac LAN address to share with a phone on the same network."""
from dataclasses import dataclass
import ipaddress
import os
import re
import socket
import subprocess
import sys
from typing import FrozenSet, Optional


LOOPBACK = frozenset(("127.0.0.1", "::1"))
BONJOUR_HOSTNAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.local")
LOCAL_NETWORKS = tuple(map(ipaddress.ip_network, (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
    "169.254.0.0/16", "100.64.0.0/10", "::1/128", "fe80::/10", "fc00::/7",
)))


def is_local_address(ip):
    return any(ip.version == net.version and ip in net for net in LOCAL_NETWORKS)


def bonjour_hostname():
    if sys.platform != "darwin":
        return None
    try:
        name = subprocess.check_output(
            ["/usr/sbin/scutil", "--get", "LocalHostName"], text=True,
            stderr=subprocess.DEVNULL, timeout=2,
        ).strip().lower() + ".local"
    except (OSError, subprocess.SubprocessError):
        return None
    return name if BONJOUR_HOSTNAME.fullmatch(name) else None


@dataclass(frozen=True)
class NetworkAddresses:
    host: Optional[str]
    ips: FrozenSet[str]


def lan_addresses(interface_output, wifi_device=None):
    """Pick active Wi-Fi first, then Ethernet, using interface identity, not IP order."""
    candidates = []
    blocks = re.split(r"(?m)(?=^[^\s:]+: flags=)", interface_output)
    for block in blocks:
        match = re.match(r"(en[0-9]+): flags=[^<]*<([^>]*)>", block)
        if not match:
            continue
        device, raw_flags = match.groups()
        flags = raw_flags.split(",")
        if "UP" not in flags or "POINTOPOINT" in flags or re.search(r"(?m)^\s+status: inactive\s*$", block):
            continue
        for value in re.findall(r"(?m)^\s+inet ([0-9.]+)\s", block):
            try:
                ip = ipaddress.IPv4Address(value)
            except ValueError:
                continue
            if is_local_address(ip) and not ip.is_loopback and not ip.is_link_local:
                candidates.append((device != wifi_device, int(device[2:]), ip))
    host = str(min(candidates)[2]) if candidates else None
    return NetworkAddresses(host, LOOPBACK | frozenset(str(row[2]) for row in candidates))


def address_reader(advertise_host=None, bind="0.0.0.0"):
    if advertise_host is not None or bind not in ("0.0.0.0", "::"):
        host = advertise_host or ("127.0.0.1" if bind == "localhost" else bind)
        host = str(ipaddress.ip_address(host))
        return lambda: NetworkAddresses(host, LOOPBACK | {host})

    if sys.platform == "darwin":
        wifi_device = None
        try:
            ports = subprocess.check_output(
                ["/usr/sbin/networksetup", "-listallhardwareports"], text=True,
                stderr=subprocess.DEVNULL, timeout=2, env={**os.environ, "LC_ALL": "C"},
            )
            match = re.search(r"(?m)^Hardware Port: Wi-Fi\s*\nDevice: (en[0-9]+)\s*$", ports)
            if match:
                wifi_device = match[1]
        except (OSError, subprocess.SubprocessError):
            pass

        def read():
            output = subprocess.check_output(["/sbin/ifconfig"], text=True, timeout=2)
            return lan_addresses(output, wifi_device)

        return read

    def read_route():
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect(("192.0.2.1", 9))
                ip = ipaddress.IPv4Address(probe.getsockname()[0])
            if is_local_address(ip) and not ip.is_loopback and not ip.is_link_local:
                return NetworkAddresses(str(ip), LOOPBACK | {str(ip)})
        except OSError:
            pass
        return NetworkAddresses(None, LOOPBACK)

    return read_route
