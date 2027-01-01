# Load libraries
import logging
import re
import time
from datetime import datetime, timezone
from html import unescape

import httpx2
from bs4 import BeautifulSoup

from Adapters.base import SiteAdapter, WorkResult

logger = logging.getLogger("archive_scanner.quotev")

SITE_BASE = "https://www.quotev.com"
PAGE_SIZE = 20
MAX_RETRY_AFTER = 300


class QuotevAdapter(SiteAdapter):
    is_experimental = True

    def __init__(self):
        self._http: httpx2.Client | None = None
        self._rate_limited: bool = False
        self._use_flaresolverr: bool = False

    @property
    def is_rate_limited(self) -> bool:
        return self._rate_limited

    # Checks connectivity and detects Cloudflare
    def authenticate(self, config: dict) -> bool:
        self._http = httpx2.Client(
            timeout=30,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                ),
            },
        )

        html = self._fetch_html(f"{SITE_BASE}/search/test")

        if html is None and not self.site_unavailable:
            logger.warning("Quotev direct access failed, checking FlareSolverr")

            if self._flaresolverr is not None and self._flaresolverr.is_available():
                self._use_flaresolverr = True
                logger.info("Quotev will use FlareSolverr for Cloudflare bypass")

            else:
                self.site_unavailable = True
                logger.warning(
                    "[Experimental] Quotev requires FlareSolverr but it is not available. "
                    "Will retry on next scheduled run"
                )
                return False

        logger.info(
            "Quotev adapter ready (FlareSolverr: %s)",
            "enabled" if self._use_flaresolverr else "not needed",
        )
        return True

    # Searches Quotev for stories matching a tag
    def search(self, tag: str, max_pages: int, delay: int, cutoff: datetime | None = None, language: str = "") -> list[WorkResult] | None:
        if self._rate_limited or self.site_unavailable:
            return None

        if language:
            logger.debug(
                "Quotev does not support language filtering, ignoring language='%s'",
                language,
            )

        results: list[WorkResult] = []

        for page_num in range(1, max_pages + 1):
            if page_num > 1:
                time.sleep(delay)

            page_results = self._fetch_search_page(tag, page_num)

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
                    page_num,
                )
                break

        logger.debug("Search complete: %d results", len(results))
        return results

    # Checks whether a tag returns any results on Quotev
    def validate_tag(self, tag: str) -> bool:
        results = self._fetch_search_page(tag, 1)

        if results is None:
            return False

        return len(results) > 0

    # Gets the expected tag format for Quotev
    def get_tag_format_help(self) -> str:
        return (
            "Quotev uses freeform tags, e.g. 'drarry', 'draco-x-harry'. "
            "Use the tag as it appears in Quotev's search or story tags."
        )

    # Closes the HTTP client
    def close(self) -> None:
        if self._http is not None:
            self._http.close()
            self._http = None

    # --- Page fetching ---

    # Fetches and parses a search results page
    def _fetch_search_page(self, tag: str, page: int) -> list[WorkResult] | None:
        url = f"{SITE_BASE}/search/{tag}"

        if page > 1:
            url += f"?page={page}"

        html = self._fetch_html(url)

        if html is None:
            return None

        return self._parse_search_results(html)

    # Fetches HTML content, using FlareSolverr if needed
    def _fetch_html(self, url: str) -> str | None:
        if self._use_flaresolverr:
            return self._fetch_via_flaresolverr(url)

        return self._fetch_direct(url)

    # Fetches a page directly with httpx2
    def _fetch_direct(self, url: str) -> str | None:
        if self._http is None:
            logger.error("Cannot fetch - HTTP client not initialised")
            return None

        try:
            resp = self._http.get(url)

        except httpx2.HTTPError as e:
            self._mark_unavailable("Quotev request failed - %s", e)
            return None

        if resp.status_code == 200:
            if self._is_cloudflare_challenge(resp.text):
                logger.warning("Cloudflare challenge detected on Quotev")

                if self._flaresolverr is not None and self._flaresolverr.is_available():
                    self._use_flaresolverr = True
                    logger.info("Switching to FlareSolverr for Quotev")
                    return self._fetch_via_flaresolverr(url)

                self._mark_unavailable(
                    "[Experimental] Quotev is behind Cloudflare and FlareSolverr is not available"
                )
                return None

            return resp.text

        if resp.status_code == 403:
            if self._flaresolverr is not None and self._flaresolverr.is_available():
                self._use_flaresolverr = True
                logger.info("Quotev returned 403, switching to FlareSolverr")
                return self._fetch_via_flaresolverr(url)

            self._mark_unavailable(
                "[Experimental] Quotev returned 403 and FlareSolverr is not available"
            )
            return None

        if resp.status_code == 429:
            self._handle_rate_limit(resp)
            return None

        if resp.status_code in (500, 502, 503, 504):
            self._mark_unavailable(
                "Quotev returned HTTP %d - site appears to be down",
                resp.status_code,
            )
            return None

        logger.error("Quotev HTTP error: %d for %s", resp.status_code, url)
        return None

    # Fetches a page through FlareSolverr
    def _fetch_via_flaresolverr(self, url: str) -> str | None:
        if self._flaresolverr is None:
            logger.error("FlareSolverr client not set")
            return None

        result = self._flaresolverr.fetch(url)

        if result is None:
            self._mark_unavailable(
                "[Experimental] FlareSolverr could not fetch Quotev page"
            )
            return None

        if result.status == 429:
            self._mark_unavailable("[Experimental] Quotev rate limit hit via FlareSolverr")
            return None

        if result.status in (502, 503, 504):
            self._mark_unavailable(
                "[Experimental] Quotev returned HTTP %d via FlareSolverr",
                result.status,
            )
            return None

        return result.html

    # --- HTML parsing ---

    # Parses search results HTML into WorkResult objects
    def _parse_search_results(self, html: str) -> list[WorkResult]:
        soup = BeautifulSoup(html, "html.parser")
        cards = soup.select(".quiz")
        results = []

        for card in cards:
            work = self._parse_story_card(card)

            if work is not None:
                results.append(work)

        logger.debug("Parsed %d story cards from %d listing entries", len(results), len(cards))
        return results

    # Parses a single story card element into a WorkResult
    @staticmethod
    def _parse_story_card(card) -> WorkResult | None:
        try:
            title_el = card.select_one("h2 a")

            if title_el is None:
                return None

            title = title_el.get_text(strip=True)
            story_url = title_el.get("href", "")

            if not story_url:
                return None

            if story_url.startswith("/"):
                story_url = f"{SITE_BASE}{story_url}"

            if "/story/" not in story_url:
                return None

            id_match = re.search(r"/story/(\d+)/", story_url)

            if id_match is None:
                return None

            story_id = int(id_match.group(1))
            author = "Unknown"

            for link in card.select("a"):
                href = link.get("href", "")

                if href.startswith("/"):
                    href = f"{SITE_BASE}{href}"

                if (
                    re.match(r"^https://www\.quotev\.com/[a-zA-Z0-9_]+$", href)
                    and "/story" not in href
                    and "/search" not in href
                    and "/stories" not in href
                ):
                    author = link.get_text(strip=True)
                    break

            date_published = datetime.min.replace(tzinfo=timezone.utc)
            time_el = card.select_one("time[datetime]")

            if time_el:
                try:
                    dt_str = time_el["datetime"]
                    date_published = datetime.fromisoformat(
                        dt_str.replace("Z", "+00:00")
                    )

                    if date_published.tzinfo is None:
                        date_published = date_published.replace(tzinfo=timezone.utc)

                except (ValueError, TypeError):
                    pass

            page_count = 0
            card_text = card.get_text()
            pages_match = re.search(r"(\d+)\s*pages?", card_text, re.IGNORECASE)

            if pages_match:
                page_count = int(pages_match.group(1))

            is_complete = "Completed" in card_text
            tags = []

            for link in card.select("a[href*='/stories/c/']"):
                tag_text = link.get_text(strip=True)

                if tag_text:
                    tags.append(tag_text)

            summary = ""
            inner = card.select_one(".innerquiz")

            if inner:
                for div in inner.find_all("div", recursive=True):
                    text = div.get_text(strip=True)

                    if (
                        len(text) > len(summary)
                        and len(text) > 30
                        and "Add to library" not in text
                        and "Discussion" not in text
                        and "pages" not in text[:20]
                    ):
                        summary = text

            if summary:
                summary = unescape(summary)

                if len(summary) > 500:
                    summary = summary[:500].rsplit(" ", 1)[0] + "..."

            return WorkResult(
                work_id=story_id,
                title=title,
                authors=[author],
                summary=summary,
                url=story_url,
                relationships=tags[:10],
                date_published=date_published,
                word_count=page_count,
                chapters=f"{page_count}/?",
                is_complete=is_complete,
                rating="Not Rated",
                is_restricted=False,
            )

        except (KeyError, ValueError, TypeError) as e:
            logger.warning("Failed to parse Quotev story card: %s", e)
            return None

    # --- Helpers ---

    # Checks whether response HTML contains a Cloudflare challenge
    @staticmethod
    def _is_cloudflare_challenge(html: str) -> bool:
        markers = [
            "Checking your browser",
            "Just a moment",
            "cf-browser-verification",
            "challenge-platform",
        ]

        return any(marker in html for marker in markers)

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
                "Quotev rate limit hit. Backing off for %ds", retry_after
            )
            time.sleep(retry_after)
            return

        self._rate_limited = True
        logger.warning(
            "Quotev rate limit hit. Skipping remaining searches this run"
        )

    # Marks the site as unavailable
    def _mark_unavailable(self, message: str, *args) -> None:
        self.site_unavailable = True
        logger.warning(message + ". Will retry on next scheduled run", *args)
