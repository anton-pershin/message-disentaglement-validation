"""Stdlib HTTP interface for validation requests."""

import json
import logging
import math
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from .engine import ValidationRunError
from .security import redact_text, redact_value

LOGGER = logging.getLogger(__name__)
PROFILE_PATH = re.compile(r"^/profiles/([A-Za-z0-9_.-]+)/configuration$")


def _reject_non_finite_constant(constant):
    raise ValueError(f"Non-finite JSON numeric constant: {constant}")


def _parse_finite_float(value):
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError(f"Non-finite JSON number: {value}")
    return parsed


def _validate_payload(payload, partial, active_profile):
    if not isinstance(payload, dict):
        raise ValueError("JSON request body must be an object")
    allowed = {"repo", "commit", "solution_overrides"}
    if partial:
        allowed.update({"configuration", "profile"})
    unknown = set(payload) - allowed
    if unknown:
        raise ValueError(f"Unknown request fields: {', '.join(sorted(unknown))}")
    for field in ("repo", "commit"):
        if not isinstance(payload.get(field), str) or not payload[field]:
            raise ValueError(f"{field} must be a non-empty string")
    overrides = payload.get("solution_overrides", "")
    if not isinstance(overrides, str):
        raise ValueError("solution_overrides must be a string")
    if partial:
        if not isinstance(payload.get("configuration"), dict):
            raise ValueError("configuration must be a complete profile object")
        profile = payload.get("profile", active_profile)
        if not isinstance(profile, str) or not profile:
            raise ValueError("profile must be a non-empty string")
        return (
            payload["repo"],
            payload["commit"],
            overrides,
            profile,
            payload["configuration"],
        )
    return payload["repo"], payload["commit"], overrides, active_profile, None


class ValidationRequestHandler(BaseHTTPRequestHandler):
    engine = None
    active_profile = "default"

    def log_message(self, format_string, *arguments):
        LOGGER.info(redact_text(format_string % arguments))

    def _send(self, status, value):
        body = json.dumps(
            redact_value(value), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status, error):
        self._send(status, {"error": redact_text(str(error))})

    def do_GET(self):
        match = PROFILE_PATH.fullmatch(urlsplit(self.path).path)
        if not match:
            self._error(404, "Endpoint not found")
            return
        try:
            self._send(200, self.engine.configuration_response(match.group(1)))
        except ValueError as error:
            self._error(400, error)
        except Exception as error:
            LOGGER.error("Configuration request failed: %s", redact_text(error))
            self._error(500, error)

    def do_POST(self):
        path = urlsplit(self.path).path
        if path not in ("/validate", "/validate_partial"):
            self._error(404, "Endpoint not found")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 1 or length > 10 * 1024 * 1024:
                raise ValueError("Request body must contain JSON and be at most 10 MiB")
            payload = json.loads(
                self.rfile.read(length).decode("utf-8"),
                parse_constant=_reject_non_finite_constant,
                parse_float=_parse_finite_float,
            )
            partial = path == "/validate_partial"
            repository, commit, overrides, profile, configuration = _validate_payload(
                payload, partial, self.active_profile
            )
            if partial:
                response = self.engine.validate_partial(
                    repository, commit, configuration, overrides, profile
                )
            else:
                response = self.engine.validate(repository, commit, overrides, profile)
            self._send(200, response)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
            self._error(400, error)
        except ValidationRunError as error:
            self._send(
                500,
                {
                    "error": redact_text(str(error)),
                    "run_id": error.run_id,
                    "artifacts_location": error.artifacts_location,
                },
            )
        except Exception as error:
            LOGGER.error("Validation request failed: %s", redact_text(error))
            self._error(500, error)


def make_server(engine, host, port, active_profile="default"):
    handler = type(
        "ConfiguredValidationRequestHandler",
        (ValidationRequestHandler,),
        {"engine": engine, "active_profile": active_profile},
    )
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def service_cli(arguments=None):
    from .entrypoints import build_engine

    arguments = sys.argv[1:] if arguments is None else arguments
    values = {"port": "8000", "profile": "default"}
    try:
        for argument in arguments:
            key, value = argument.split("=", 1)
            if key not in values:
                raise ValueError(f"Unknown service argument: {key}")
            values[key] = value
        port = int(values["port"])
        if not 1 <= port <= 65535:
            raise ValueError("port must be between 1 and 65535")
        logging.basicConfig(level=logging.INFO)
        engine = build_engine()
        engine.profiles.configuration(values["profile"])
        server = make_server(engine, "127.0.0.1", port, values["profile"])
        LOGGER.info("Validation service listening on port %s", port)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0
    except Exception as error:
        print(redact_text(f"Service failed: {error}"), file=sys.stderr)
        return 1
