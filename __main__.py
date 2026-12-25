"""Start the console on its own: python -m noc_console"""

import argparse
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env")

import uvicorn  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.responses import RedirectResponse  # noqa: E402

from .agent import build_agent  # noqa: E402
from .config import switch_client_from_env  # noqa: E402
from .web import create_noc_router  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m noc_console")
    parser.add_argument("--host", default="127.0.0.1", help="0.0.0.0 = reachable from the network")
    parser.add_argument("--port", type=int, default=int(os.getenv("NOC_PORT") or 8810))
    parser.add_argument("--certfile", help="TLS certificate, to serve HTTPS")
    parser.add_argument("--keyfile", help="TLS private key")
    args = parser.parse_args()

    if len(os.getenv("NOC_PASSWORD") or "") < 12:
        sys.exit("Set NOC_PASSWORD (at least 12 characters) in .env. See noc_console/README.md")
    for name in ("OPENROUTER_API_KEY", "OPENROUTER_MODEL"):
        if not os.getenv(name):
            sys.exit(f"Set {name} in .env. See noc_console/README.md")
    if args.host not in ("127.0.0.1", "localhost", "::1") and not args.certfile:
        print("WARNING: without HTTPS, the password and all answers cross the network unencrypted.")

    try:
        client = switch_client_from_env()
    except ValueError as error:
        sys.exit(f"{error}. See noc_console/README.md")
    app = FastAPI(title="NOC console", docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(create_noc_router(client, build_agent(client), os.environ["OPENROUTER_MODEL"]))

    @app.get("/")
    async def home():
        return RedirectResponse("/noc/")

    print(f"NOC console: http{'s' if args.certfile else ''}://{args.host}:{args.port}/noc/  (Ctrl+C to stop)")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning",
                ssl_certfile=args.certfile, ssl_keyfile=args.keyfile)


if __name__ == "__main__":
    main()
