# Load libraries
import logging
import time
from datetime import datetime, timezone
from html import unescape

import httpx2

from Adapters.base import SiteAdapter, WorkResult

logger = logging.getLogger("archive_scanner.fimfiction")

API_BASE = "https://www.fimfiction.net/api/v2"
SITE_BASE = "https://www.fimfiction.net"
TOKEN_URL = "https://www.fimfiction.net/api/v2/token"
PAGE_SIZE = 20
MAX_RETRY_AFTER = 300

CONTENT_RATING_MAP = {
    0: "Everyone",
    1: "Teen",
    2: "Mature",
    3: "Everyone",
}

COMPLETION_STATUS_MAP = {
    "incomplete": False,
    "complete": True,
    "hiatus": False,
    "cancelled": False,
}


class FimfictionAdapter(SiteAdapter):
    def __init__(self):
        self._token: str | None = None
        self._http: httpx2.Client | None = None
        self._rate_limited: bool = False

    @property
    def is_rate_limited(self) -> bool:
        return self._rate_limited

    # Authenticates with Fimfiction via OAuth2
    def authenticate(self, config: dict) -> bool:
        self._http = httpx2.Client(timeout=30)

        bearer = config.get("bearer_token", "")

        if bearer:
            self._token = bearer
            logger.info("Using pre-configured Fimfiction bearer token")
            return self._verify_token()

        client_id = config.get("client_id", "")
        client_secret = config.get("client_secret", "")

        if not client_id or not client_secret:
            logger.error(
                "Fimfiction requires either a bearer_token or both "
                "client_id and client_secret"
            )
            return False

        return self._request_token(client_id, client_secret)

    # Searches Fimfiction for stories matching a character tag
    def search(self, tag: str, max_pages: int, delay: int, cutoff: datetime | None = None, language: str = "") -> list[WorkResult] | None:
        if self._rate_limited or self.site_unavailable:
            return None

        results: list[WorkResult] = []

        for page_num in range(max_pages):
            if page_num > 0:
                time.sleep(delay)

            page_results = self._fetch_page(tag, page_num * PAGE_SIZE, language)

            if page_results is None:
                if not results:
                    return None

                break

            if not page_results:
                break

            page_has_new = False

            for work in page_results:
                results.append(work)

                if cutoff and work.date_published >= cutoff:
                    page_has_new = True

            if cutoff and not page_has_new:
                logger.debug(
                    "No stories after cutoff on page %d, stopping early",
                    page_num + 1,
                )
                break

        logger.debug("Search complete: %d results", len(results))
        return results

    # Checks whether a character tag is valid on Fimfiction
    def validate_tag(self, tag: str) -> bool:
        data = self._api_get("/stories", {
            "filter[character]": tag,
            "page[size]": "1",
        })

        if data is None:
            return False

        return len(data.get("data", [])) > 0

    # Gets the expected tag format for Fimfiction
    def get_tag_format_help(self) -> str:
        return (
            "Fimfiction character tags use character IDs or names as shown on "
            "the site, e.g. 'fluttershy', 'rainbow-dash'. Separate multiple "
            "characters with commas."
        )

    # Closes the HTTP client
    def close(self) -> None:
        if self._http is not None:
            self._http.close()
            self._http = None

    # --- Authentication ---

    # Requests an OAuth2 access token using client credentials
    def _request_token(self, client_id: str, client_secret: str) -> bool:
        try:
            resp = self._http.post(
                TOKEN_URL,
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "grant_type": "client_credentials",
                },
            )

            if resp.status_code == 200:
                token_data = resp.json()
                self._token = token_data.get("access_token")

                if self._token:
                    logger.info("Fimfiction OAuth2 token obtained")
                    return True

                logger.error("Fimfiction token response missing access_token")
                return False

            logger.error(
                "Fimfiction token request failed with status %d",
                resp.status_code,
            )
            return False

        except httpx2.HTTPError as e:
            self._mark_unavailable("Fimfiction is unreachable - %s", e)
            return False

    # Verifies a pre-configured bearer token is valid
    def _verify_token(self) -> bool:
        data = self._api_get("/stories", {"page[size]": "1"})

        if data is None:
            if not self.site_unavailable:
                logger.error("Fimfiction bearer token appears to be invalid")
            return False

        logger.info("Fimfiction bearer token verified")
        return True

    # --- API requests ---

    # Makes an authenticated GET request to the Fimfiction API
    def _api_get(self, endpoint: str, params: dict | None = None) -> dict | None:
        if self._http is None or self._token is None:
            logger.error("Cannot make API request - not authenticated")
            return None

        url = f"{API_BASE}{endpoint}"

        try:
            resp = self._http.get(
                url,
                params=params or {},
                headers={
                    "Authorization": f"Bearer {self._token}",
                    "Accept": "application/json",
                },
            )

        except httpx2.HTTPError as e:
            self._mark_unavailable("Fimfiction API request failed - %s", e)
            return None

        if resp.status_code == 200:
            return resp.json()

        if resp.status_code == 429:
            self._handle_rate_limit(resp)
            return None

        if resp.status_code in (401, 403):
            logger.error(
                "Fimfiction authentication error (HTTP %d)", resp.status_code
            )
            return None

        if resp.status_code in (502, 503, 504):
            self._mark_unavailable(
                "Fimfiction returned HTTP %d - site appears to be down",
                resp.status_code,
            )
            return None

        logger.error("Fimfiction API error: HTTP %d for %s", resp.status_code, url)
        return None

    # --- Page fetching ---

    # Fetches a page of story results from the API
    def _fetch_page(self, tag: str, offset: int, language: str) -> list[WorkResult] | None:
        params = {
            "filter[character]": tag,
            "sort": "-date_modified",
            "page[size]": str(PAGE_SIZE),
            "page[offset]": str(offset),
        }

        if language:
            params["filter[language]"] = language

        data = self._api_get("/stories", params)

        if data is None:
            return None

        stories = data.get("data", [])

        if not stories:
            return []

        results = []

        for story in stories:
            converted = self._convert_story(story)

            if converted is not None:
                results.append(converted)

        logger.debug(
            "Page offset %d: %d stories, %d converted",
            offset, len(stories), len(results),
        )

        return results

    # --- Rate limiting ---

    # Handles a 429 rate limit response
    def _handle_rate_limit(self, resp: httpx2.Response) -> None:
        retry_after_raw = resp.headers.get("Retry-After")

        if retry_after_raw is not None:
            try:
                retry_after = int(retry_after_raw)

            except ValueError:
                retry_after = None

        else:
            retry_after = None

        if retry_after is not None and retry_after <= MAX_RETRY_AFTER:
            logger.warning(
                "Fimfiction rate limit hit. Backing off for %ds", retry_after
            )
            time.sleep(retry_after)
            return

        self._rate_limited = True
        logger.warning(
            "Fimfiction rate limit hit. Skipping remaining searches this run"
        )

    # Marks the site as unavailable
    def _mark_unavailable(self, message: str, *args) -> None:
        self.site_unavailable = True
        logger.warning(message + ". Will retry on next scheduled run", *args)

    # --- Data conversion ---

    # Converts a JSON:API story resource to a WorkResult
    @staticmethod
    def _convert_story(story: dict) -> WorkResult | None:
        try:
            attrs = story.get("attributes", {})
            story_id = int(story["id"])

            date_published_raw = attrs.get("date_published")

            if date_published_raw:
                date_published = datetime.fromisoformat(
                    date_published_raw.replace("Z", "+00:00")
                )

                if date_published.tzinfo is None:
                    date_published = date_published.replace(tzinfo=timezone.utc)

            else:
                date_published = datetime.min.replace(tzinfo=timezone.utc)

            num_chapters = attrs.get("num_chapters", 0)
            total_chapters = attrs.get("total_num_chapters")

            if total_chapters and total_chapters > 0:
                chapters = f"{num_chapters}/{total_chapters}"

            else:
                chapters = f"{num_chapters}/?"

            status = attrs.get("completion_status", "incomplete")
            is_complete = COMPLETION_STATUS_MAP.get(status, False)

            rating_value = attrs.get("content_rating", 0)
            rating = CONTENT_RATING_MAP.get(rating_value, "Not Rated")

            summary = attrs.get("short_description", "")

            if summary:
                summary = unescape(summary)

            characters = []
            char_data = story.get("relationships", {}).get("characters", {}).get("data", [])

            for char in char_data:
                char_name = char.get("id", "")

                if char_name:
                    characters.append(char_name)

            return WorkResult(
                work_id=story_id,
                title=attrs.get("title", "Untitled"),
                authors=[attrs.get("author", {}).get("name", "Unknown")],
                summary=summary,
                url=f"{SITE_BASE}/story/{story_id}",
                relationships=characters,
                date_published=date_published,
                word_count=attrs.get("num_words", 0),
                chapters=chapters,
                is_complete=is_complete,
                rating=rating,
                is_restricted=attrs.get("content_rating", 0) >= 2,
            )

        except (KeyError, ValueError, TypeError) as e:
            logger.warning("Failed to convert Fimfiction story: %s", e)
            return None
