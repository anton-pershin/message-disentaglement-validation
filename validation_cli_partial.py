#!/usr/bin/env python3
"""Run diagnostic partial validation with a complete modified profile."""

import sys

from message_disentaglement_validation.entrypoints import partial_cli

if __name__ == "__main__":
    sys.exit(partial_cli())
