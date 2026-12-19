import json
import unittest

from message_disentaglement_validation.security import redact_text, redact_value


class RedactionTests(unittest.TestCase):
    def test_redacts_assignment_colon_bearer_and_url_credential_forms(self):
        credentials = [
            "client_secret=client-value",
            "client_secret : colon-client-value",
            "token = token-value",
            "password: password-value",
            "Authorization: Basic authorization-value",
            "Bearer bearer-value",
            '{"token": "json-token"}',
            "https://url-user:url-password@example.invalid/path",
        ]
        text = "\n".join(credentials)

        redacted = redact_text(text)

        for secret in (
            "client-value",
            "colon-client-value",
            "token-value",
            "password-value",
            "authorization-value",
            "bearer-value",
            "json-token",
            "url-user",
            "url-password",
        ):
            self.assertNotIn(secret, redacted)
        self.assertIn("https://<redacted>@example.invalid/path", redacted)

    def test_redacts_sensitive_key_variants_in_json_and_assignment_text(self):
        credentials = [
            '"credential"   :   "json-credential-value"',
            '"credentials"\t:\t"json-credentials-value"',
            '"refresh_token" : "json-refresh-value"',
            '"passwd" = "json-passwd-value"',
            '"client_secret"   :   "json-client-value"',
            "db_password = assigned-password-value",
            "password_confirmation: confirmation-value",
            "X-Api-Key = assigned-api-key-value",
            "token_value: token-suffix-value",
            "myCredentials=camel-credential-value",
            "safe = ordinary-value",
        ]

        redacted = redact_text("\n".join(credentials))

        for secret in (
            "json-credential-value",
            "json-credentials-value",
            "json-refresh-value",
            "json-passwd-value",
            "json-client-value",
            "assigned-password-value",
            "confirmation-value",
            "assigned-api-key-value",
            "token-suffix-value",
            "camel-credential-value",
        ):
            self.assertNotIn(secret, redacted)
        self.assertIn("safe = ordinary-value", redacted)

    def test_redacts_complete_escaped_values_in_json_and_quoted_assignments(self):
        text = "\n".join(
            [
                "error " + json.dumps({"password": 'json-prefix"suffix-secret'}),
                r'diff + client_secret = "double-prefix\"suffix-secret"',
                r"log api_key = 'single-prefix\'suffix-secret'",
                r'trace refresh_token = "backslash-prefix\\suffix-secret"',
                json.dumps({"safe": 'public-prefix"public-suffix'}),
                "safe = ordinary-value",
            ]
        )

        redacted = redact_text(text)

        for fragment in (
            "json-prefix",
            "double-prefix",
            "single-prefix",
            "backslash-prefix",
            "suffix-secret",
        ):
            self.assertNotIn(fragment, redacted)
        self.assertIn(json.dumps({"safe": 'public-prefix"public-suffix'}), redacted)
        self.assertIn("safe = ordinary-value", redacted)

    def test_recursive_redaction_covers_nested_logs_and_sensitive_keys(self):
        evidence = {
            "nested": [
                {"message": "token: nested-token"},
                {
                    "CLIENT_SECRET": "mapping-secret",
                    "safe": "password = nested-password",
                },
            ]
        }

        redacted = redact_value(evidence)

        self.assertEqual(redacted["nested"][1]["CLIENT_SECRET"], "<redacted>")
        serialized = str(redacted)
        for secret in ("nested-token", "mapping-secret", "nested-password"):
            self.assertNotIn(secret, serialized)

    def test_redacts_credentials_in_multiply_nested_json_strings(self):
        canary = "nested-escaped-credential-canary"
        evidence = {
            "stdout": json.dumps(
                {"payload": json.dumps({"api_key": canary, "safe": "ordinary"})}
            )
        }

        redacted = redact_value(evidence)

        self.assertNotIn(canary, json.dumps(redacted))
        self.assertIn("ordinary", json.dumps(redacted))

    def test_redacts_nested_json_embedded_in_logs_with_escaped_quotes(self):
        canary = 'nested-"secret-quote"-credential-canary'
        nested = {"api_key": canary, "safe": 'public "quoted" value'}
        for _ in range(3):
            nested = json.dumps({"payload": nested, "safe": "ordinary-content"})
        evidence = {
            "stdout": f"error prefix {nested} suffix",
            "safe": 'public "quoted" value',
        }

        redacted = redact_value(evidence)

        serialized = json.dumps(redacted)
        for fragment in ("nested-", "secret-quote", "credential-canary"):
            self.assertNotIn(fragment, serialized)
        self.assertIn("ordinary-content", serialized)
        self.assertIn("error prefix ", redacted["stdout"])
        self.assertIn(" suffix", redacted["stdout"])
        self.assertEqual(redacted["safe"], evidence["safe"])

    def test_redact_text_covers_nested_json_in_error_logs(self):
        nested = json.dumps({"payload": json.dumps({"api_key": "log-nested-canary"})})

        redacted = redact_text(f"error {nested}")

        self.assertNotIn("log-nested-canary", redacted)
        self.assertTrue(redacted.startswith("error "))


if __name__ == "__main__":
    unittest.main()
