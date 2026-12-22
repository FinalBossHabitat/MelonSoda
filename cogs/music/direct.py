"""Feed public HTTPS audio into a pipe without giving FFmpeg a user URL."""
import http.client
import ipaddress
import socket
import ssl
from urllib.parse import urlsplit

from .providers import hostname


def open_audio(url):
    host = hostname(url)
    parts = urlsplit(url)
    if not host or parts.scheme != "https":
        raise ValueError("HTTPS 오디오 링크가 필요해요.")
    # Connect to the exact address checked here. Keep the original TLS name.
    context = ssl.create_default_context()
    for family, kind, proto, _, addr in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM):
        ip = ipaddress.ip_address(addr[0])
        if not ip.is_global or ip.is_multicast:
            continue
        with socket.socket(family, kind, proto) as sock:
            sock.settimeout(10)
            try:
                sock.connect(addr)
            except OSError:
                continue
            conn = http.client.HTTPSConnection(host, context=context, timeout=10)
            conn.sock = context.wrap_socket(sock, server_hostname=host)
            try:
                path = parts.path or "/"
                conn.request("GET", path + ("?" + parts.query if parts.query else ""),
                             headers={"Connection": "close"})
                response = conn.getresponse()
                if response.status == 200 and response.headers.get_content_type().startswith("audio/"):
                    return AudioReader(response, conn)
                response.close()
                raise ValueError("리디렉션 없는 오디오 링크가 필요해요.")
            except Exception:
                conn.close()
                raise
    raise ValueError("공개 오디오 서버에 연결할 수 없어요.")


class AudioReader:
    """discord.py's pipe writer reads on a dedicated thread."""
    def __init__(self, response, connection=None):
        self.response = response
        self.connection = connection

    def close(self):
        self.response.close()
        if self.connection:
            self.connection.close()

    def __del__(self):
        self.close()

    def read(self, size):
        try:
            data = self.response.read1(size)
        except (OSError, http.client.HTTPException, ValueError):
            data = b""
        if not data:
            self.close()
        return data
