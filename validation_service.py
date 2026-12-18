#!/usr/bin/env python3
"""Serve validation over HTTP."""

import sys

from message_disentaglement_validation.http_service import service_cli

if __name__ == "__main__":
    sys.exit(service_cli())
