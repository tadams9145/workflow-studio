"""A loopback hosted Studio with entra-token sign-in, for the version 2 token journey (lane 9B).

Started by ``scripts/pricing_v2_token_journey.py``; nothing else should start it. The Studio is
``hosted.create_hosted_app`` exactly as configured for token sign-in, with no fixture identity:

- tokens are checked against a synthetic key set served in-process (the test suite's
  ``entra_fixtures``); no tenant or key service is reached;
- version 2 runs on a configured synthetic broker: lane 9A's mock source behind its adapter
  and lane 9I's attachment broker with the scripted model;
- the shipped parts wait for a release owner, and scope comes only from a release owner's grant.

The browser reaches it through Playwright, which answers for the Studio's https public origin
and forwards each request here. This bridge stands in only for TLS termination: it listens on
127.0.0.1, and hands each request to the app under the public host name. It prints one line,
``ready``, once it is listening, and stops on SIGINT.
"""

import argparse
import signal
import sys
import tempfile
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "packages/workflow-studio-sdk/src"), str(ROOT)]

from fastapi.testclient import TestClient  # noqa: E402
from workflow_studio_server import hosted  # noqa: E402
from workflow_studio_server.entra_token import parse_key_set  # noqa: E402
from workflow_studio_server.pricing_v2 import real  # noqa: E402
from workflow_studio_server.runtime import Studio  # noqa: E402

from studio_tests import entra_fixtures as fx  # noqa: E402

PUBLIC = "https://studio.example.test"
SETTINGS = {
    "STUDIO_SIGN_IN_MODE": "entra-token",
    "STUDIO_LISTEN_HOST": "127.0.0.1",
    "STUDIO_PORT": "8000",
    "STUDIO_PUBLIC_BASE_URL": PUBLIC,
    "STUDIO_ENTRA_TENANT_ID": fx.TENANT,
    "STUDIO_ENTRA_API_AUDIENCE": fx.API,
    "STUDIO_ENTRA_API_SCOPE": fx.SCOPE,
    "STUDIO_ENTRA_SPA_CLIENT_ID": fx.API,
}
_HOP = {"host", "content-length", "transfer-encoding", "connection"}


def _interrupt(_signum: int, _frame: object) -> None:
    raise KeyboardInterrupt


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port", type=int)
    parser.add_argument("ui", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=ROOT / ".demo-tmp", prefix="token-studio-") as work:
        service = Studio(Path(work) / "token.sqlite", fixtures=False)
        try:
            app = hosted.create_hosted_app(
                hosted.load_config(SETTINGS),
                service,
                ui_directory=args.ui,
                worker=True,
                signing_keys=lambda: parse_key_set(fx.key_set(fx.key_pair())),
                attachment_broker=real.attachment_broker(real.mock_source()),
            )
            # One client, so one event loop, for the server's life, as an ASGI server has:
            # the token check's per-person locks belong to that loop. Token sign-in sets no
            # cookie, so nothing is shared between callers through it.
            client = TestClient(app, base_url=PUBLIC)
            client.__enter__()

            class Bridge(BaseHTTPRequestHandler):
                def log_message(self, _format: str, *_args: object) -> None:
                    pass

                def forward(self) -> None:
                    if self.headers.get("Host") != f"127.0.0.1:{args.port}":
                        self.send_error(403)
                        return
                    length = int(self.headers.get("Content-Length") or 0)
                    body = self.rfile.read(length) if length else b""
                    headers = {k: v for k, v in self.headers.items() if k.lower() not in _HOP}
                    try:
                        answer = client.request(
                            self.command,
                            self.path,
                            content=body,
                            headers=headers,
                            follow_redirects=False,
                        )
                    except Exception:
                        # The fault's place, never a request's content or token.
                        traceback.print_exc(limit=-3, file=sys.stdout)
                        self.send_error(500)
                        return
                    self.send_response(answer.status_code)
                    for key, value in answer.headers.multi_items():
                        if key.lower() not in _HOP:
                            self.send_header(key, value)
                    self.send_header("Content-Length", str(len(answer.content)))
                    self.end_headers()
                    self.wfile.write(answer.content)

                do_GET = do_POST = do_PUT = do_DELETE = forward

            server = ThreadingHTTPServer(("127.0.0.1", args.port), Bridge)
            server.request_queue_size = 128
            signal.signal(signal.SIGTERM, _interrupt)
            print("ready", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                server.server_close()
                client.__exit__(None, None, None)
        finally:
            service.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
