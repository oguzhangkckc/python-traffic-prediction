"""Block until the configured Redis host resolves and accepts TCP connections."""

from __future__ import annotations

import os
import socket
import sys
import time


def main() -> int:
    host = os.getenv("REDIS_HOST", "redis")
    port = int(os.getenv("REDIS_PORT", "6379"))
    timeout_seconds = float(os.getenv("REDIS_WAIT_TIMEOUT_SECONDS", "120"))
    interval_seconds = float(os.getenv("REDIS_WAIT_INTERVAL_SECONDS", "2"))
    deadline = time.monotonic() + timeout_seconds
    attempt = 0

    while True:
        attempt += 1
        try:
            addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            last_error: OSError | None = None
            for family, socktype, proto, _, sockaddr in addresses:
                try:
                    with socket.socket(family, socktype, proto) as sock:
                        sock.settimeout(3)
                        sock.connect(sockaddr)
                    print(
                        f"Redis reachable at {host}:{port} on attempt {attempt}",
                        flush=True,
                    )
                    return 0
                except OSError as exc:
                    last_error = exc
            raise last_error or OSError("no addresses returned")
        except OSError as exc:
            remaining = deadline - time.monotonic()
            print(
                f"Waiting for Redis {host}:{port} (attempt {attempt}): {exc}",
                file=sys.stderr,
                flush=True,
            )
            if remaining <= 0:
                print(
                    f"Timed out after {timeout_seconds:.0f}s waiting for Redis {host}:{port}",
                    file=sys.stderr,
                    flush=True,
                )
                return 1
            time.sleep(min(interval_seconds, remaining))


if __name__ == "__main__":
    raise SystemExit(main())
