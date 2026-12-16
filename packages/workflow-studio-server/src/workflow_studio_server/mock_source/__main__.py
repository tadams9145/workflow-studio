"""Run the synthetic-only pricing source."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import httpx

from . import SyntheticPricingSource


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", choices=("127.0.0.1", "0.0.0.0"), default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8804)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Choose a port between 1024 and 65535.")
    source = SyntheticPricingSource()

    class Handler(BaseHTTPRequestHandler):
        def handle_read(self) -> None:
            target = urlsplit(self.path)
            endpoint = httpx.URL("http://localhost").copy_with(
                path=target.path, query=target.query.encode()
            )
            response = source(httpx.Request(self.command, endpoint))
            self.send_response(response.status_code)
            for header, value in response.headers.items():
                self.send_header(header, value)
            if "content-length" not in response.headers:
                self.send_header("Content-Length", str(len(response.content)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(response.content)

        do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = handle_read

        def log_message(self, format: str, *args: object) -> None:
            # Don't log paths: the query may contain request identifiers.
            pass

    with ThreadingHTTPServer((args.host, args.port), Handler) as server:
        print(f"Synthetic pricing source listening on {args.host}:{args.port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
