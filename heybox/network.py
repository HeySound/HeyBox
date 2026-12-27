"""Validate service URLs and select an outbound address without changing OS routes."""
import fcntl
import ipaddress
import re
import socket
import struct
import sys
from typing import NamedTuple
from urllib.parse import SplitResult, urlsplit


# Linux UAPI: linux/sockios.h and linux/if.h (IFNAMSIZ includes the NUL).
_SIOCGIFFLAGS = 0x8913
_SIOCGIFADDR = 0x8915
_IFF_UP = 0x1
_IFF_LOOPBACK = 0x8
_IFF_RUNNING = 0x40
_NAME = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,14}")


# Explicit ranges: is_private also includes e.g. link-local metadata addresses.
_LAN = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


class TargetError(Exception):
    """Safe diagnostics, without DNS answers, URL or credentials."""


def _lan_name(host: str) -> bool:
    name = host.removesuffix(".")
    if len(name) > 253 or not all(_LABEL.fullmatch(part) for part in name.split(".")):
        return False
    # Reject legacy numeric shortcuts such as 2130706433 and 0x7f000001.
    if "." not in name:
        return not re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]+)", name)
    return name.endswith((".local", ".lan", ".home.arpa"))


def _local_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    address = ipaddress.ip_address(host)
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    if address.is_loopback or any(address in block for block in _LAN):
        return address
    raise ValueError


def service_url(value: str) -> SplitResult:
    """Validate offline, including when a configured service is asleep."""
    if (not isinstance(value, str) or not value.isascii()
            or any(ord(c) <= 32 or ord(c) == 127 or c in "?#\\" for c in value)):
        raise ValueError
    url = urlsplit(value)
    host = url.hostname
    if (url.scheme not in ("http", "https") or not host or url.username is not None
            or "%" in host or url.port == 0 or url.netloc.endswith(":")):
        raise ValueError
    if "[" in url.netloc or "]" in url.netloc:
        if not re.fullmatch(r"\[[0-9a-fA-F:.]+\](?::[0-9]+)?", url.netloc):
            raise ValueError
        ipaddress.IPv6Address(host)
    if url.scheme == "http" and not _lan_name(host):
        _local_ip(host)
    return url


def _http_host(host: str, port: int) -> str:
    if host in ("localhost", "localhost."):
        return "127.0.0.1"
    if not _lan_name(host):
        return str(_local_ip(host))
    # Resolve on every request, validate all answers, and dial a numeric address
    # so http.client cannot resolve the original name a second time.
    try:
        results = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addresses = [_local_ip(addr[0]) for *_, addr in results]
        if not addresses or any(ip.is_loopback for ip in addresses):
            raise ValueError
    except (ValueError, OSError):
        raise TargetError("局域网主机名必须解析到私网地址，请检查名称或直接填写私网 IP") from None
    return str(min(addresses, key=lambda ip: ip.version))


class Target(NamedTuple):
    host: str
    port: int
    source: tuple[str, int] | None
    headers: dict[str, str]


def target(url: SplitResult, name: str) -> Target:
    host = url.hostname
    # Without an explicit port, http.client can mistake the last IPv6 group for it.
    port = url.port or (443 if url.scheme == "https" else 80)
    headers = {}
    if url.scheme == "http":
        host = _http_host(host, port)
        # Keep the configured virtual host when connecting to a pinned IP.
        headers["Host"] = url.netloc
    try:
        address = source(name, host)
    except OSError:
        raise TargetError("所选网卡暂无可用的 IPv4 地址") from None
    if address and ":" in host:
        raise TargetError("连接 IPv6 服务时，请将网络接口设为自动")
    return Target(host, port, address, headers)


def validate(name: str) -> str:
    # A saved name stays valid while an adapter is unplugged or has no lease.
    if not isinstance(name, str) or (name and not _NAME.fullmatch(name)):
        raise ValueError("网卡名称格式不正确")
    return name


def interfaces() -> dict[str, str]:
    if sys.platform != "linux":
        return {}
    result = {}
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            fd = sock.fileno()
            for _, name in socket.if_nameindex():
                if not _NAME.fullmatch(name):
                    continue
                # struct ifreq: 16-byte name, then flags or a sockaddr_in.
                request = struct.pack("16s24x", name.encode("ascii"))
                try:
                    data = fcntl.ioctl(fd, _SIOCGIFFLAGS, request)
                    flags = struct.unpack_from("H", data, 16)[0]
                    if flags & _IFF_LOOPBACK or not flags & _IFF_UP or not flags & _IFF_RUNNING:
                        continue
                    data = fcntl.ioctl(fd, _SIOCGIFADDR, request)
                except OSError:
                    continue  # Removed device or no IPv4 address.
                address = ipaddress.IPv4Address(data[20:24])
                if not (address.is_loopback or address.is_unspecified or address.is_multicast):
                    result[name] = str(address)
    except OSError:
        return {}
    return result


def source(name: str, host: str) -> tuple[str, int] | None:
    if not validate(name) or host.lower() in ("localhost", "localhost."):
        return None
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        pass  # A DNS name. Leave resolution and TLS hostname checks to the client.
    else:
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        if address.is_loopback:
            return None
    # Resolve again for each request so a DHCP change never uses a stale address.
    selected = interfaces().get(name)
    if not selected:
        raise OSError("所选网卡暂无可用的 IPv4 地址")
    return selected, 0
