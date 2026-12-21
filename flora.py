#!/usr/bin/env python3
"""Entry point: python flora.py input.flora [-o out.svg]. Same as `python -m flora`."""
import sys
from flora.cli import main

if __name__ == "__main__":
    sys.exit(main())
