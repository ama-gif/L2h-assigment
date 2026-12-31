import ipaddress
import socket
from urllib.parse import urlsplit


def validate_public_url(url: str) -> str:
    try:
        parsed = urlsplit(url.strip())
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            raise ValueError("Only absolute HTTP and HTTPS URLs are allowed")
        if parsed.username or parsed.password:
            raise ValueError("URLs containing credentials are not allowed")

        host = parsed.hostname.rstrip(".").lower()
        if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
            raise ValueError("Local network URLs are not allowed")

        try:
            addresses = [ipaddress.ip_address(host)]
        except ValueError:
            addresses = [
                ipaddress.ip_address(item[4][0])
                for item in socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
            ]
        if not addresses or any(not address.is_global for address in addresses):
            raise ValueError("Private and non-public network URLs are not allowed")
        return url.strip()
    except (OSError, UnicodeError) as exc:
        raise ValueError("URL host could not be safely resolved") from exc
