#!/usr/bin/env python3
"""Run registered full validation."""

import sys

from message_disentaglement_validation.entrypoints import full_cli

if __name__ == "__main__":
    sys.exit(full_cli())
