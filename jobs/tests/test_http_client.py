from unittest import mock

import requests
from django.test import SimpleTestCase, override_settings

from jobs.services.http_client import BadRequest, FetchError, LinkedInClient, NotFound, RateLimited

PARSER = {
    "REQUEST_DELAY_MIN": 0, "REQUEST_DELAY_MAX": 0, "TIMEOUT": 5, "BAN_BASE_PAUSE": 60, "BAN_PAUSE_SECONDS": 900,
    "BAN_MAX_RETRIES": 3, "NETWORK_RETRIES": 2, "PROXY_URL": "",
}


def resp(status, text="", location=None):
    r = requests.Response()
    r.status_code = status
    r._content = text.encode()
    if location:
        r.headers["location"] = location
    return r


@override_settings(PARSER=PARSER)
class LinkedInClientTests(SimpleTestCase):
    def make(self, *responses):
        self.sleeps = []
        client = LinkedInClient(sleep=self.sleeps.append)
        client.session.get = mock.Mock(side_effect=list(responses))
        return client

    def test_ok(self):
        c = self.make(resp(200, "ok"))
        self.assertEqual(c.get("/x").text, "ok")

    def test_ban_then_ok_with_exponential_pause(self):
        c = self.make(resp(429), resp(999), resp(200, "ok"))
        self.assertEqual(c.get("/x").text, "ok")
        self.assertEqual([s for s in self.sleeps if s >= 60], [60, 120])
        self.assertEqual(c.bans_count, 2)

    def test_authwall_redirect_is_ban(self):
        c = self.make(resp(302, location="https://www.linkedin.com/authwall?x=1"), resp(200, "ok"))
        self.assertEqual(c.get("/x").text, "ok")
        self.assertEqual(c.bans_count, 1)

    def test_cloudflare_challenge_is_ban(self):
        c = self.make(resp(403, "<title>Just a moment...</title>"), resp(200, "ok"))
        self.assertEqual(c.get("/x").text, "ok")

    def test_ban_retries_exhausted(self):
        c = self.make(*[resp(999)] * 4)
        with self.assertRaises(RateLimited):
            c.get("/x")

    def test_not_found_and_bad_request(self):
        with self.assertRaises(NotFound):
            self.make(resp(404)).get("/x")
        with self.assertRaises(BadRequest):
            self.make(resp(400)).get("/x")

    def test_server_errors_retry_then_fail(self):
        c = self.make(resp(502), resp(200, "ok"))
        self.assertEqual(c.get("/x").text, "ok")
        with self.assertRaises(FetchError):
            self.make(resp(500), resp(500), resp(500)).get("/x")

    def test_network_error_retry(self):
        c = self.make(requests.ConnectionError("boom"), resp(200, "ok"))
        self.assertEqual(c.get("/x").text, "ok")

    def test_plain_redirect_followed(self):
        c = self.make(resp(301, location="/company/new-slug"), resp(200, "ok"))
        self.assertEqual(c.get("/company/old").text, "ok")
        self.assertEqual(c.session.get.call_args.args[0], "https://www.linkedin.com/company/new-slug")
