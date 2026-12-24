"""Regression tests for credential redaction in HTTP URL logs."""

import logging
import unittest

import lantern_kb as kb


class URLQueryLogRedactionTests(unittest.TestCase):
    def assert_redacted(self, output, endpoint_path):
        self.assertIn(endpoint_path, output)
        self.assertNotIn("super-secret-api-key", output)
        self.assertNotIn("access_token=private", output)
        self.assertNotIn("fragment-secret", output)

    def test_httpx_request_logs_redact_query_parameters(self):
        url = (
            "https://provider.test/v1/models?"
            "api_key=super-secret-api-key&access_token=private#fragment-secret"
        )
        with self.assertLogs(logging.getLogger("httpx"), level="INFO") as captured:
            logging.getLogger("httpx").info(
                'HTTP Request: GET %s "HTTP/1.1 200 OK"',
                url,
            )

        self.assert_redacted("\n".join(captured.output), "/v1/models")

    def test_lantern_application_logs_redact_upstream_url_queries(self):
        url = (
            "https://provider.test/v1/chat/completions?"
            "api_key=super-secret-api-key&access_token=private#fragment-secret"
        )
        with self.assertLogs(kb.log, level="WARNING") as captured:
            kb.log.warning("Upstream connection failed: %s", url)

        self.assert_redacted("\n".join(captured.output), "/v1/chat/completions")

    def test_url_without_query_is_preserved(self):
        url = "https://provider.test/v1/models"
        self.assertEqual(kb._redact_url_query_in_text(url), url)

    def test_multiple_urls_are_redacted_without_changing_hosts_or_paths(self):
        message = (
            "Primary https://one.test/v1/models?key=super-secret-api-key; "
            "fallback https://two.test/v1/chat?access_token=private."
        )
        redacted = kb._redact_url_query_in_text(message)

        self.assertIn("https://one.test/v1/models", redacted)
        self.assertIn("https://two.test/v1/chat", redacted)
        self.assertNotIn("super-secret-api-key", redacted)
        self.assertNotIn("access_token=private", redacted)


if __name__ == "__main__":
    unittest.main()
