# Load libraries
import logging
import re
import time
from datetime import datetime, timezone

import ao3
import ao3.tag
import ao3.work
import httpx2
from curl_cffi.requests import Session as CurlSession
from curl_cffi.requests.errors import RequestsError

from Adapters.base import SiteAdapter, WorkResult

logger = logging.getLogger("archive_scanner.ao3")

AO3_BASE = "https://archiveofourown.org"
MAX_RETRY_AFTER = 300


class AO3Adapter(SiteAdapter):
    def __init__(self):
        self._client: ao3.AO3Client | None = None
        self._authenticated: bool = False
        self._rate_limited: bool = False
        self._waiting_room: bool = False

    @property
    def is_rate_limited(self) -> bool:
        return self._rate_limited

    @property
    def is_waiting_room(self) -> bool:
        return self._waiting_room

    # Authenticates with AO3
    def authenticate(self, config: dict) -> bool:
        if self._flaresolverr is not None:
            return self._auth_via_flaresolverr(config)

        return self._auth_direct(config)

    # Searches AO3 for works matching a tag
    def search(self, tag: str, max_pages: int, delay: int, cutoff: datetime | None = None, language: str = "") -> list[WorkResult] | None:
        if self._rate_limited or self.site_unavailable:
            return None

        date_from = cutoff.strftime("%Y-%m-%d") if cutoff else None
        results: list[WorkResult] = []

        for page_num in range(1, max_pages + 1):
            if page_num > 1:
                time.sleep(delay)

            page_data = self._fetch_page(tag, page_num, date_from, language)

            if page_data is None:
                if not results:
                    return None

                break

            logger.debug(
                "Page %d/%d: %d works",
                page_data.page, page_data.page_count, len(page_data.works),
            )

            page_has_new = False

            for work_data in page_data.works:
                converted = self._convert_work_data(work_data)

                if converted is not None:
                    results.append(converted)

                    if cutoff and converted.date_published >= cutoff:
                        page_has_new = True
                        
            if cutoff and not page_has_new and page_data.works:
                logger.debug("No works after cutoff on page %d, stopping early", page_num)
                break

            if page_num >= page_data.page_count:
                break

        if not self._authenticated:
            restricted_count = sum(1 for r in results if r.is_restricted)

            if restricted_count:
                results = [r for r in results if not r.is_restricted]
                logger.warning(
                    "%d restricted work(s) not accessible — AO3 credentials are not configured",
                    restricted_count,
                )

        logger.debug("Search complete: %d results", len(results))
        return results

    # Checks whether a tag is valid on AO3
    def validate_tag(self, tag: str) -> bool:
        page_data = self._fetch_page(tag, 1)

        if page_data is None:
            return False

        return page_data.total is None or page_data.total > 0

    # Gets the expected tag format for AO3
    def get_tag_format_help(self) -> str:
        return (
            "AO3 relationship tags use the format 'Character A/Character B' "
            "(romantic) or 'Character A & Character B' (platonic). "
            "Use the exact tag as shown on AO3."
        )

    # Closes the AO3 client connection
    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    # --- Authentication ---

    # Authenticates via FlareSolverr (Cloudflare bypass)
    def _auth_via_flaresolverr(self, config: dict) -> bool:
        has_creds = bool(config.get("username")) and bool(config.get("password"))

        if has_creds:
            logger.info("Authenticating with AO3 via FlareSolverr")

        else:
            logger.info("Running AO3 in unauthenticated mode via FlareSolverr — restricted works will not be accessible")

        try:
            self._flaresolverr.create_session()

        except Exception as e:
            logger.error("FlareSolverr session creation failed: %s", e)
            return False

        if not has_creds:
            return True

        result = self._flaresolverr.fetch(f"{AO3_BASE}/users/login")

        if result is None:
            self._mark_unavailable("FlareSolverr could not reach AO3")
            return False

        token = self._extract_csrf_token(result.html)
        logger.debug("FlareSolverr login page status: %d, cookies: %s", result.status, list(result.cookies.keys()))
        logger.debug("CSRF token found: %s", token is not None)

        if token is None:
            logger.error("Could not find CSRF token in AO3 login page")
            logger.debug("Login page HTML (first 500 chars): %s", result.html[:500])
            return False

        cookie_header = "; ".join(f"{k}={v}" for k, v in result.cookies.items())
        logger.debug("User-Agent from FlareSolverr: %s", result.user_agent[:80])

        time.sleep(self._request_delay)

        auth_cookies = self._post_login(config, token, cookie_header, result.user_agent)

        if auth_cookies is None:
            return False

        has_user_creds = any(c["name"] == "user_credentials" for c in auth_cookies)

        if not has_user_creds:
            logger.error("AO3 login failed - no user_credentials cookie received")
            return False

        self._flaresolverr.fetch(f"{AO3_BASE}/", cookies=auth_cookies)

        self._authenticated = True
        logger.info("AO3 authentication via FlareSolverr successful")
        return True

    # Authenticates directly via ao3-py
    def _auth_direct(self, config: dict) -> bool:
        self._client = ao3.AO3Client()

        if not config.get("username") or not config.get("password"):
            logger.info("Running AO3 in unauthenticated mode — restricted works will not be accessible")
            return True

        for attempt in range(2):
            try:
                self._client.login(config["username"], config["password"])
                self._authenticated = True
                return True

            except ao3.AO3AuthenticationError as e:
                logger.error("AO3 authentication failed: %s", e)
                self._client = None
                return False

            except httpx2.HTTPStatusError as e:
                if self._is_site_down(e.response):
                    self._client = None
                    return False

                if e.response.status_code == 429 and attempt == 0:
                    if self._is_cloudflare_waiting_room(e.response):
                        self._client = None
                        return False

                    action = self._handle_rate_limit(e)

                    if action == "retry":
                        continue

                logger.error("HTTP error during AO3 login: %s", e)
                self._client = None
                return False

            except httpx2.HTTPError as e:
                self._mark_unavailable("AO3 is unreachable - %s", e)
                self._client = None
                return False

        self._client = None
        return False

    # Posts the login form using curl_cffi (Chrome TLS fingerprint) with exponential backoff
    def _post_login(
        self, config: dict, token: str, cookie_header: str, user_agent: str,
    ) -> list[dict] | None:
        backoff = 6
        max_backoff = 300
        max_total_wait = 600
        max_consecutive_timeouts = 3

        total_waited = 0
        consecutive_timeouts = 0

        with CurlSession(impersonate="chrome") as http:
            for pair in cookie_header.split("; "):
                if "=" in pair:
                    name, value = pair.split("=", 1)
                    http.cookies.set(name, value, domain=".archiveofourown.org")

            while total_waited < max_total_wait:
                try:
                    login_resp = http.post(
                        f"{AO3_BASE}/users/login",
                        data={
                            "authenticity_token": token,
                            "user[login]": config["username"],
                            "user[password]": config["password"],
                            "user[remember_me]": "1",
                            "commit": "Log In",
                        },
                        headers={
                            "User-Agent": user_agent,
                            "Referer": f"{AO3_BASE}/users/login",
                            "Origin": AO3_BASE,
                        },
                        allow_redirects=True,
                        timeout=30,
                    )

                except RequestsError as e:
                    if e.code == 28:
                        consecutive_timeouts += 1

                        if consecutive_timeouts >= max_consecutive_timeouts:
                            self._mark_unavailable(
                                "AO3 login timed out %d times consecutively - %s",
                                consecutive_timeouts, e,
                            )
                            return None

                        logger.warning(
                            "AO3 login request timed out (%d/%d). Retrying in %ds",
                            consecutive_timeouts, max_consecutive_timeouts, backoff,
                        )
                        time.sleep(backoff)
                        total_waited += backoff
                        backoff = min(backoff * 2, max_backoff)
                        continue

                    self._mark_unavailable("AO3 login request failed - %s", e)
                    return None

                consecutive_timeouts = 0

                if login_resp.status_code == 403:
                    logger.error("AO3 login blocked (403 Forbidden)")
                    return None

                if login_resp.status_code != 429:
                    logger.debug("Login response status: %d, URL: %s", login_resp.status_code, login_resp.url)

                    auth_cookies = []

                    for cookie in http.cookies.jar:
                        auth_cookies.append({
                            "name": cookie.name,
                            "value": cookie.value,
                            "domain": cookie.domain or ".archiveofourown.org",
                            "path": cookie.path or "/",
                        })

                    logger.debug("Auth cookies collected: %s", [c["name"] for c in auth_cookies])
                    return auth_cookies

                logger.warning(
                    "AO3 login rate limited (429). Retrying in %ds", backoff
                )
                time.sleep(backoff)
                total_waited += backoff
                backoff = min(backoff * 2, max_backoff)

            logger.error(
                "AO3 login still failing after %ds of backoff", total_waited
            )
            return None

    # Extracts the CSRF token from an AO3 HTML page
    @staticmethod
    def _extract_csrf_token(html: str) -> str | None:
        match = re.search(r'name="csrf-token"\s+content="([^"]+)"', html)

        if not match:
            match = re.search(r'name="authenticity_token"[^>]*value="([^"]+)"', html)

        return match.group(1) if match else None

    # --- Page fetching ---

    # Fetches a page of tag results using the appropriate method
    def _fetch_page(self, tag: str, page_num: int, date_from: str | None = None, language: str | None = None) -> ao3.work.Work.Page.Data | None:
        if self._flaresolverr is not None:
            return self._fetch_page_via_flaresolverr(tag, page_num, date_from, language)

        return self._fetch_page_direct(tag, page_num, date_from, language)

    # Fetches a page of tag results through FlareSolverr
    def _fetch_page_via_flaresolverr(self, tag: str, page_num: int, date_from: str | None = None, language: str | None = None) -> ao3.work.Work.Page.Data | None:
        tag_path = ao3.tag.Tag.path(tag)
        url = f"{AO3_BASE}{tag_path}?page={page_num}&view_adult=true"

        if date_from:
            url += f"&work_search%5Bdate_from%5D={date_from}"

        if language:
            url += f"&work_search%5Blanguage_id%5D={language}"

        result = self._flaresolverr.fetch(url)

        if result is None:
            self._mark_unavailable("FlareSolverr could not fetch AO3 tag page")
            return None

        if result.status == 429:
            self._mark_unavailable(
                "AO3 rate limit hit via FlareSolverr"
            )
            return None

        try:
            return ao3.work.Work.parse_index(result.html, page_num)

        except ao3.AO3ParseError as e:
            logger.error("Failed to parse AO3 tag page: %s", e)
            return None

    # Fetches a page of tag results directly via ao3-py
    def _fetch_page_direct(self, tag: str, page_num: int, date_from: str | None = None, language: str | None = None) -> ao3.work.Work.Page.Data | None:
        if self._client is None:
            logger.error("Cannot search - AO3 client not authenticated")
            return None

        tag_obj = self._client.tag(tag, page=page_num)
        retried = False

        while True:
            try:
                params: dict[str, str | int] = {"page": page_num}

                if tag_obj.view_adult:
                    params["view_adult"] = "true"

                if date_from:
                    params["work_search[date_from]"] = date_from

                if language:
                    params["work_search[language_id]"] = language

                response = self._client.get(tag_obj.link, params=params)
                page_data = ao3.work.Work.parse_index(response.content, page_num)

                return ao3.work.Work.Page.Data(
                    page_data.page,
                    page_data.page_count,
                    page_data.total,
                    page_data.works,
                )

            except httpx2.HTTPStatusError as e:
                if self._is_site_down(e.response):
                    return None

                if e.response.status_code == 429:
                    if self._is_cloudflare_waiting_room(e.response):
                        return None

                    action = self._handle_rate_limit(e)

                    if action == "retry" and not retried:
                        retried = True
                        continue

                    return None

                logger.error(
                    "HTTP %d during search for '%s': %s",
                    e.response.status_code, tag, e,
                )
                return None

            except ao3.AO3Error as e:
                logger.error("AO3 error during search for '%s': %s", tag, e)
                return None

            except httpx2.HTTPError as e:
                self._mark_unavailable(
                    "AO3 is unreachable during search for '%s' - %s", tag, e
                )
                return None

    # --- Error handling ---

    # Checks whether the site is down for maintenance (5xx responses)
    def _is_site_down(self, response: httpx2.Response) -> bool:
        if response.status_code in (502, 503, 504):
            self._mark_unavailable(
                "AO3 returned HTTP %d - site appears to be down for maintenance",
                response.status_code,
            )
            return True

        return False

    # Marks the site as unavailable and logs a warning
    def _mark_unavailable(self, message: str, *args) -> None:
        self.site_unavailable = True
        logger.warning(message + ". Will retry on next scheduled run", *args)

    # Checks whether a 429 response is from Cloudflare's waiting room
    def _is_cloudflare_waiting_room(self, response: httpx2.Response) -> bool:
        for cookie_header in response.headers.get_list("set-cookie"):
            if cookie_header.startswith("__cfwaitingroom="):
                self._waiting_room = True
                self._mark_unavailable(
                    "AO3 Cloudflare waiting room is active - "
                    "this is a temporary queue that requires a browser to pass through"
                )
                return True

        return False

    # Handles rate limit backoff using the Retry-After header
    def _handle_rate_limit(self, error: httpx2.HTTPStatusError) -> str:
        retry_after_raw = error.response.headers.get("Retry-After")

        if retry_after_raw is not None:
            try:
                retry_after = int(retry_after_raw)

            except ValueError:
                retry_after = None

        else:
            retry_after = None

        if retry_after is not None and retry_after <= MAX_RETRY_AFTER:
            logger.warning(
                "AO3 rate limit hit. Backing off for %ds as requested", retry_after
            )
            time.sleep(retry_after)
            return "retry"

        self._rate_limited = True

        if retry_after is not None:
            logger.warning(
                "AO3 rate limit hit (Retry-After: %ds exceeds %ds limit). "
                "Skipping remaining AO3 searches this run",
                retry_after, MAX_RETRY_AFTER,
            )

        else:
            logger.warning(
                "AO3 rate limit hit (no Retry-After header). "
                "Skipping remaining AO3 searches this run"
            )

        return "skip"

    # --- Data conversion ---

    # Converts a parsed Work.Data to a WorkResult
    @staticmethod
    def _convert_work_data(data: ao3.work.Work.Data) -> WorkResult | None:
        date_published = (
            datetime.combine(data.updated, datetime.min.time(), tzinfo=timezone.utc)
            if data.updated is not None

            else datetime.min.replace(tzinfo=timezone.utc)
        )

        expected = data.expected_number_of_chapters
        chapters = f"{data.number_of_posted_chapters}/{expected or '?'}"

        rating = (
            data.ratings[0].name
            if data.ratings

            else "Not Rated"
        )

        return WorkResult(
            work_id=data.id,
            title=data.title,
            authors=[p.name for p in data.pseuds],
            summary=data.summary or "",
            url=f"{AO3_BASE}{data.path}",
            relationships=[r.name for r in data.relationships],
            date_published=date_published,
            word_count=data.words,
            chapters=chapters,
            is_complete=data.complete,
            rating=rating,
            is_restricted=data.restricted,
        )
