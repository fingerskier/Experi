"""Allow running Experi via `python3 -m experi`."""

import sys

from experi.cli import main

if __name__ == "__main__":
    sys.exit(main())
