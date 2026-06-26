"""Block until a TCP service resolves and accepts connections."""

from __future__ import annotations

import os
import socket
import sys
import time


def main() -> int:
    if len(sys.argv) != 4:
        print(
            "Usage: python -m src.scripts.wait_for_service <name> <host> <port>",
            file=sys.stderr,
            flush=True,
        )
        return 2

    service_name, host, port_raw = sys.argv[1:4]
    port = int(port_raw)
    timeout_seconds = float(os.getenv("WAIT_TIMEOUT_SECONDS", "120"))
    interval_seconds = float(os.getenv("WAIT_INTERVAL_SECONDS", "2"))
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
                        f"{service_name} reachable at {host}:{port} on attempt {attempt}",
                        flush=True,
                    )
                    return 0
                except OSError as exc:
                    last_error = exc
            raise last_error or OSError("no addresses returned")
        except OSError as exc:
            remaining = deadline - time.monotonic()
            print(
                f"Waiting for {service_name} {host}:{port} (attempt {attempt}): {exc}",
                file=sys.stderr,
                flush=True,
            )
            if remaining <= 0:
                print(
                    f"Timed out after {timeout_seconds:.0f}s waiting for {service_name} {host}:{port}",
                    file=sys.stderr,
                    flush=True,
                )
                return 1
            time.sleep(min(interval_seconds, remaining))


if __name__ == "__main__":
    raise SystemExit(main())
