# Load libraries
import logging
import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape

import feedparser
import httpx2

from Adapters.base import SiteAdapter, WorkResult

logger = logging.getLogger("archive_scanner.xenforo")


class XenForoAdapter(SiteAdapter):
    _base_url: str = ""
    _site_name: str = "XenForo"

    def __init__(self):
        self._http: httpx2.Client | None = None

    @property
    def is_rate_limited(self) -> bool:
        return False

    # No authentication needed for public RSS feeds
    def authenticate(self, config: dict) -> bool:
        self._http = httpx2.Client(timeout=30)
        logger.info("%s adapter ready (no authentication required)", self._site_name)
        return True

    # Searches a XenForo forum subforum via its RSS feed
    def search(self, tag: str, max_pages: int, delay: int, cutoff: datetime | None = None, language: str = "") -> list[WorkResult] | None:
        if self.site_unavailable:
            return None

        if language:
            logger.debug(
                "%s RSS feeds do not support language filtering, ignoring language='%s'",
                self._site_name, language,
            )

        results: list[WorkResult] = []

        for page_num in range(1, max_pages + 1):
            if page_num > 1:
                time.sleep(delay)

            page_results = self._fetch_rss_page(tag, page_num)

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
                    "No threads after cutoff on page %d, stopping early",
                    page_num,
                )
                break

        logger.debug("Search complete: %d results", len(results))
        return results

    # Checks whether a forum tag returns any results
    def validate_tag(self, tag: str) -> bool:
        rss_url = self._build_rss_url(tag, 1)
        feed = self._parse_feed(rss_url)

        if feed is None:
            return False

        return len(feed.entries) > 0

    # Gets the expected tag format for this site
    def get_tag_format_help(self) -> str:
        return (
            f"{self._site_name} tags use the forum identifier in the format "
            f"'slug.id', e.g. 'creative-writing.18' or 'worm.115'. "
            f"Find the identifier in the forum URL on {self._site_name}."
        )

    # Closes the HTTP client
    def close(self) -> None:
        if self._http is not None:
            self._http.close()
            self._http = None

    # --- RSS fetching ---

    # Builds the RSS feed URL for a given forum tag and page
    def _build_rss_url(self, tag: str, page: int) -> str:
        url = f"{self._base_url}/forums/{tag}/index.rss"

        if page > 1:
            url += f"?page={page}"

        return url

    # Fetches and parses one page of RSS results
    def _fetch_rss_page(self, tag: str, page: int) -> list[WorkResult] | None:
        rss_url = self._build_rss_url(tag, page)
        feed = self._parse_feed(rss_url)

        if feed is None:
            return None

        if not feed.entries:
            return []

        results = []

        for entry in feed.entries:
            converted = self._convert_entry(entry, tag)

            if converted is not None:
                results.append(converted)

        logger.debug(
            "Page %d: %d entries, %d converted",
            page, len(feed.entries), len(results),
        )

        return results

    # Parses an RSS feed URL using feedparser
    def _parse_feed(self, url: str) -> feedparser.FeedParserDict | None:
        try:
            if self._http is not None:
                resp = self._http.get(url)

                if resp.status_code == 404:
                    logger.warning("RSS feed not found: %s", url)
                    return None

                if resp.status_code == 429:
                    self._mark_unavailable(
                        "%s rate limit hit", self._site_name,
                    )
                    return None

                if resp.status_code in (502, 503, 504):
                    self._mark_unavailable(
                        "%s returned HTTP %d - site appears to be down",
                        self._site_name, resp.status_code,
                    )
                    return None

                if resp.status_code != 200:
                    logger.error(
                        "%s RSS returned HTTP %d for %s",
                        self._site_name, resp.status_code, url,
                    )
                    return None

                feed = feedparser.parse(resp.text)

            else:
                feed = feedparser.parse(url)

        except httpx2.HTTPError as e:
            self._mark_unavailable(
                "%s is unreachable - %s", self._site_name, e,
            )
            return None

        if feed.bozo and not feed.entries:
            logger.error(
                "Failed to parse %s RSS feed: %s",
                self._site_name, feed.bozo_exception,
            )
            return None

        return feed

    # Marks the site as unavailable
    def _mark_unavailable(self, message: str, *args) -> None:
        self.site_unavailable = True
        logger.warning(message + ". Will retry on next scheduled run", *args)

    # --- Data conversion ---

    # Converts an RSS feed entry to a WorkResult
    def _convert_entry(self, entry: feedparser.FeedParserDict, tag: str) -> WorkResult | None:
        try:
            link = entry.get("link", "")
            thread_id = self._extract_thread_id(entry)

            if thread_id is None:
                logger.warning("Could not extract thread ID from: %s", link)
                return None

            date_published = self._parse_date(entry)

            author = entry.get("author", "")

            if not author:
                dc_creator = entry.get("dc_creator", "")

                if dc_creator:
                    author = dc_creator

            if not author:
                raw_author = entry.get("author_detail", {}).get("name", "")

                if raw_author:
                    author = raw_author

            summary = self._extract_summary(entry)

            return WorkResult(
                work_id=thread_id,
                title=entry.get("title", "Untitled"),
                authors=[author] if author else ["Unknown"],
                summary=summary,
                url=link,
                relationships=[tag],
                date_published=date_published,
                word_count=0,
                chapters="?/?",
                is_complete=False,
                rating="Not Rated",
                is_restricted=False,
            )

        except (KeyError, ValueError, TypeError) as e:
            logger.warning("Failed to convert %s RSS entry: %s", self._site_name, e)
            return None

    # Extracts the numeric thread ID from a feed entry
    @staticmethod
    def _extract_thread_id(entry: feedparser.FeedParserDict) -> int | None:
        guid = entry.get("id", "")

        urn_match = re.search(r"urn:xenforo:thread:(\d+)", guid)

        if urn_match:
            return int(urn_match.group(1))

        if guid.isdigit():
            return int(guid)

        link = entry.get("link", "")
        link_match = re.search(r"\.(\d+)/?$", link)

        if link_match:
            return int(link_match.group(1))

        return None

    # Parses the publication date from a feed entry
    @staticmethod
    def _parse_date(entry: feedparser.FeedParserDict) -> datetime:
        pub_date = entry.get("published", "")

        if pub_date:
            try:
                dt = parsedate_to_datetime(pub_date)
                return dt.astimezone(timezone.utc)

            except (ValueError, TypeError):
                pass

        parsed = entry.get("published_parsed")

        if parsed:
            try:
                return datetime(*parsed[:6], tzinfo=timezone.utc)

            except (ValueError, TypeError):
                pass

        return datetime.min.replace(tzinfo=timezone.utc)

    # Extracts a plain-text summary from a feed entry
    @staticmethod
    def _extract_summary(entry: feedparser.FeedParserDict) -> str:
        content_list = entry.get("content", [])

        if content_list:
            html_content = content_list[0].get("value", "")

        else:
            html_content = entry.get("summary", "")

        if not html_content:
            return ""

        text = re.sub(r"<[^>]+>", " ", html_content)
        text = unescape(text)
        text = re.sub(r"\s+", " ", text).strip()

        read_more_idx = text.rfind("Read more")

        if read_more_idx > 0:
            text = text[:read_more_idx].strip()

        if len(text) > 500:
            text = text[:500].rsplit(" ", 1)[0] + "..."

        return text


class SpaceBattlesAdapter(XenForoAdapter):
    _base_url = "https://forums.spacebattles.com"
    _site_name = "SpaceBattles"


class SufficientVelocityAdapter(XenForoAdapter):
    _base_url = "https://forums.sufficientvelocity.com"
    _site_name = "Sufficient Velocity"
