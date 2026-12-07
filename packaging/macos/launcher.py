"""Entry point for the standalone build, separate from the installed Python CLI."""

import os

import certifi

from paper2obs.cli import main


if __name__ == "__main__":
    # The build interpreter may have its CA path compiled to the build machine.
    os.environ.setdefault("SSL_CERT_FILE", certifi.where())
    raise SystemExit(main())
