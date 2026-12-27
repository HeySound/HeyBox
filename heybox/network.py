"""Select the source IPv4 address for outbound HTTPS without changing OS routes."""
import fcntl
import ipaddress
import re
import socket
import struct
import sys


# Linux UAPI: linux/sockios.h and linux/if.h (IFNAMSIZ includes the NUL).
_SIOCGIFFLAGS = 0x8913
_SIOCGIFADDR = 0x8915
_IFF_UP = 0x1
_IFF_LOOPBACK = 0x8
_IFF_RUNNING = 0x40
_NAME = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,14}")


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
