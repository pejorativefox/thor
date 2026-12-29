#!/usr/bin/env python3
"""Self-check from a checkout; same as ``thor --doctor``."""

import sys

from thor.doctor import main

if __name__ == "__main__":
    sys.exit(main())
