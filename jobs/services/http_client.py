import logging
import random
import time

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

BASE_URL = "https://www.linkedin.com"

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/130.0.0.0 Safari/537.36"
)

BAN_STATUSES = {429, 999}
BAN_REDIRECT_MARKERS = ("/authwall", "/login", "/checkpoint", "/uas/login")


class LinkedInError(Exception):
    pass


class RateLimited(LinkedInError):
    """Blocked by LinkedIn and ban retries are exhausted. Caller should save progress and stop."""


class NotFound(LinkedInError):
    pass


class BadRequest(LinkedInError):
    """HTTP 400 - for search it means start offset is beyond the 1000 results cap."""


class FetchError(LinkedInError):
    """Network / 5xx / unexpected status after all retries."""


class LinkedInClient:
    def __init__(self, delay_min=None, delay_max=None, ban_base_pause=None, ban_max_retries=None, sleep=time.sleep):
        cfg = settings.PARSER
        self.delay_min = cfg["REQUEST_DELAY_MIN"] if delay_min is None else delay_min
        self.delay_max = cfg["REQUEST_DELAY_MAX"] if delay_max is None else delay_max
        self.timeout = cfg["TIMEOUT"]
        self.ban_base_pause = cfg["BAN_BASE_PAUSE"] if ban_base_pause is None else ban_base_pause
        self.ban_max_pause = cfg["BAN_PAUSE_SECONDS"]
        self.ban_max_retries = cfg["BAN_MAX_RETRIES"] if ban_max_retries is None else ban_max_retries
        self.net_retries = cfg["NETWORK_RETRIES"]
        self._sleep = sleep
        self._last_request_at = 0.0
        self.requests_count = 0
        self.bans_count = 0

        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        })
        if cfg["PROXY_URL"]:
            self.session.proxies.update({"http": cfg["PROXY_URL"], "https": cfg["PROXY_URL"]})

    def _throttle(self):
        wait = random.uniform(self.delay_min, self.delay_max) - (time.monotonic() - self._last_request_at)
        if wait > 0:
            self._sleep(wait)

    @staticmethod
    def _is_ban(resp):
        if resp.status_code in BAN_STATUSES:
            return True
        if resp.is_redirect and any(m in resp.headers.get("location", "") for m in BAN_REDIRECT_MARKERS):
            return True
        # Cloudflare challenge page
        return resp.status_code == 403 and "Just a moment" in resp.text[:2000]

    def get(self, path, params=None):
        url = path if path.startswith("http") else BASE_URL + path
        bans = net_errors = 0
        while True:
            self._throttle()
            self._last_request_at = time.monotonic()
            self.requests_count += 1
            try:
                resp = self.session.get(url, params=params, timeout=self.timeout, allow_redirects=False)
            except requests.RequestException as exc:
                net_errors += 1
                if net_errors > self.net_retries:
                    raise FetchError(f"{url}: {exc}") from exc
                self._sleep(2 ** net_errors)
                continue

            if self._is_ban(resp):
                bans += 1
                self.bans_count += 1
                if bans > self.ban_max_retries:
                    raise RateLimited(f"{url}: blocked ({resp.status_code}) {bans - 1} times in a row")
                pause = min(self.ban_base_pause * 2 ** (bans - 1), self.ban_max_pause)
                logger.warning("Blocked (%s) on %s, pause %ss (%s/%s)", resp.status_code, url, pause, bans,
                               self.ban_max_retries)
                # Rate limits are respected: just wait and retry, no identity changes
                self._sleep(pause)
                continue

            if resp.status_code == 200:
                return resp
            if resp.status_code in (404, 410):
                raise NotFound(url)
            if resp.status_code == 400:
                raise BadRequest(url)
            if resp.is_redirect:
                # Non-auth redirect, e.g. company slug renamed or regional subdomain
                url, params = resp.headers["location"], None
                if not url.startswith("http"):
                    url = BASE_URL + url
                net_errors += 1
                if net_errors > self.net_retries:
                    raise FetchError(f"too many redirects: {url}")
                continue

            net_errors += 1
            if net_errors > self.net_retries:
                raise FetchError(f"{url}: HTTP {resp.status_code}")
            self._sleep(2 ** net_errors)
