# Load libraries
import logging
import time
from datetime import datetime, timezone
from html import unescape

import httpx2

from Adapters.base import SiteAdapter, WorkResult

logger = logging.getLogger("archive_scanner.wattpad")

API_BASE = "https://www.wattpad.com/api/v3"
SITE_BASE = "https://www.wattpad.com"
PAGE_SIZE = 20
MAX_RETRY_AFTER = 300

MATURITY_MAP = {
    True: "Mature",
    False: "Everyone",
}


class WattpadAdapter(SiteAdapter):
    is_experimental = True

    def __init__(self):
        self._http: httpx2.Client | None = None
        self._rate_limited: bool = False

    @property
    def is_rate_limited(self) -> bool:
        return self._rate_limited

    # No authentication needed for Wattpad's public API
    def authenticate(self, config: dict) -> bool:
        self._http = httpx2.Client(timeout=30)
        logger.info("Wattpad adapter ready (no authentication required)")
        return True

    # Searches Wattpad for stories matching a tag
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

    # Checks whether a tag returns any results on Wattpad
    def validate_tag(self, tag: str) -> bool:
        data = self._api_get("/stories", {
            "query": tag,
            "limit": "1",
            "offset": "0",
        })

        if data is None:
            return False

        stories = data.get("stories", data.get("results", []))
        return len(stories) > 0

    # Gets the expected tag format for Wattpad
    def get_tag_format_help(self) -> str:
        return (
            "Wattpad uses freeform ship-name tags, e.g. 'drarry', 'bakudeku'. "
            "Use the tag as it appears in Wattpad's search or story tags."
        )

    # Closes the HTTP client
    def close(self) -> None:
        if self._http is not None:
            self._http.close()
            self._http = None

    # --- API requests ---

    # Makes a GET request to the Wattpad API
    def _api_get(self, endpoint: str, params: dict | None = None) -> dict | None:
        if self._http is None:
            logger.error("Cannot make API request - HTTP client not initialised")
            return None

        url = f"{API_BASE}{endpoint}"

        try:
            resp = self._http.get(url, params=params or {})

        except httpx2.HTTPError as e:
            self._mark_unavailable("Wattpad API request failed - %s", e)
            return None

        if resp.status_code == 200:
            try:
                return resp.json()

            except ValueError:
                logger.error("Wattpad API returned invalid JSON")
                return None

        if resp.status_code == 429:
            self._handle_rate_limit(resp)
            return None

        if resp.status_code in (502, 503, 504):
            self._mark_unavailable(
                "Wattpad returned HTTP %d - site appears to be down",
                resp.status_code,
            )
            return None

        logger.error("Wattpad API error: HTTP %d for %s", resp.status_code, url)
        return None

    # --- Page fetching ---

    # Fetches a page of story results from the API
    def _fetch_page(self, tag: str, offset: int, language: str) -> list[WorkResult] | None:
        params = {
            "query": tag,
            "limit": str(PAGE_SIZE),
            "offset": str(offset),
        }

        if language:
            params["language"] = language

        data = self._api_get("/stories", params)

        if data is None:
            return None

        stories = data.get("stories", data.get("results", []))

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
                "Wattpad rate limit hit. Backing off for %ds", retry_after
            )
            time.sleep(retry_after)
            return

        self._rate_limited = True
        logger.warning(
            "Wattpad rate limit hit. Skipping remaining searches this run"
        )

    # Marks the site as unavailable
    def _mark_unavailable(self, message: str, *args) -> None:
        self.site_unavailable = True
        logger.warning(message + ". Will retry on next scheduled run", *args)

    # --- Data conversion ---

    # Converts a Wattpad API story object to a WorkResult
    @staticmethod
    def _convert_story(story: dict) -> WorkResult | None:
        try:
            story_id = story.get("id")

            if story_id is None:
                return None

            story_id = int(story_id)

            date_modified_raw = story.get("modifyDate") or story.get("createDate")

            if date_modified_raw:
                date_modified_raw = str(date_modified_raw)

                if date_modified_raw.isdigit():
                    timestamp = int(date_modified_raw)

                    if timestamp > 1e12:
                        timestamp = timestamp // 1000

                    date_published = datetime.fromtimestamp(timestamp, tz=timezone.utc)

                else:
                    date_published = datetime.fromisoformat(
                        date_modified_raw.replace("Z", "+00:00")
                    )

                    if date_published.tzinfo is None:
                        date_published = date_published.replace(tzinfo=timezone.utc)

            else:
                date_published = datetime.min.replace(tzinfo=timezone.utc)

            num_parts = story.get("numParts", 0)
            completed = story.get("completed", False)
            chapters = f"{num_parts}/{'?' if not completed else num_parts}"
            is_mature = story.get("mature", False)
            rating = MATURITY_MAP.get(is_mature, "Everyone")
            user = story.get("user", {})
            author = user.get("name", "") or user.get("username", "Unknown")
            summary = story.get("description", "")

            if summary:
                summary = unescape(summary)

                if len(summary) > 500:
                    summary = summary[:500].rsplit(" ", 1)[0] + "..."

            tags = story.get("tags", [])

            return WorkResult(
                work_id=story_id,
                title=story.get("title", "Untitled"),
                authors=[author],
                summary=summary,
                url=f"{SITE_BASE}/story/{story_id}",
                relationships=tags[:10],
                date_published=date_published,
                word_count=story.get("length", 0),
                chapters=chapters,
                is_complete=completed,
                rating=rating,
                is_restricted=is_mature,
            )

        except (KeyError, ValueError, TypeError) as e:
            logger.warning("Failed to convert Wattpad story: %s", e)
            return None
