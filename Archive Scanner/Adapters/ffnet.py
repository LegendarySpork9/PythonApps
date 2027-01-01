# Load libraries
import logging
import re
import time
from datetime import datetime, timezone

from bs4 import BeautifulSoup

from Adapters.base import SiteAdapter, WorkResult

logger = logging.getLogger("archive_scanner.ffnet")

SITE_BASE = "https://www.fanfiction.net"
PAGE_SIZE = 25

RATING_MAP = {
    "K": "General",
    "K+": "General",
    "T": "Teen",
    "M": "Mature",
}

LANGUAGE_MAP = {
    "en": "1",
    "fr": "2",
    "es": "3",
    "de": "4",
    "zh": "5",
    "ja": "6",
    "pt": "7",
    "ru": "8",
    "it": "9",
    "pl": "10",
    "nl": "11",
    "ko": "14",
}


class FFNetAdapter(SiteAdapter):
    def __init__(self):
        self._rate_limited: bool = False

    @property
    def is_rate_limited(self) -> bool:
        return self._rate_limited

    # Authenticates with FFNet via FlareSolverr
    def authenticate(self, config: dict) -> bool:
        if self._flaresolverr is None:
            self.site_unavailable = True
            logger.warning(
                "[Experimental] FFNet adapter requires FlareSolverr for Cloudflare bypass "
                "but no FlareSolverr client is configured. Will retry on next scheduled run"
            )
            return False

        if not self._flaresolverr.is_available():
            self.site_unavailable = True
            logger.warning(
                "[Experimental] FFNet adapter requires FlareSolverr but it is not reachable. "
                "Will retry on next scheduled run"
            )
            return False

        try:
            self._flaresolverr.create_session()

        except Exception as e:
            self.site_unavailable = True
            logger.warning(
                "[Experimental] FFNet FlareSolverr session creation failed: %s. "
                "Will retry on next scheduled run", e,
            )
            return False

        result = self._flaresolverr.fetch(SITE_BASE)

        if result is None:
            self.site_unavailable = True
            logger.warning(
                "[Experimental] FFNet is unreachable via FlareSolverr. "
                "Will retry on next scheduled run"
            )
            return False

        if result.status in (403, 429, 503):
            self.site_unavailable = True
            logger.warning(
                "[Experimental] FFNet returned HTTP %d via FlareSolverr — "
                "Cloudflare may be blocking access. Will retry on next scheduled run",
                result.status,
            )
            return False

        logger.info("FFNet adapter ready via FlareSolverr")
        return True

    # Searches FFNet for stories matching a character pair
    def search(self, tag: str, max_pages: int, delay: int, cutoff: datetime | None = None, language: str = "") -> list[WorkResult] | None:
        if self._rate_limited or self.site_unavailable:
            return None

        results: list[WorkResult] = []

        for page_num in range(1, max_pages + 1):
            if page_num > 1:
                time.sleep(delay)

            page_results = self._fetch_listing_page(tag, page_num, language)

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

    # Checks whether a tag specification returns any results
    def validate_tag(self, tag: str) -> bool:
        results = self._fetch_listing_page(tag, 1)

        if results is None:
            return False

        return len(results) > 0

    # Gets the expected tag format for FFNet
    def get_tag_format_help(self) -> str:
        return (
            "FFNet tags use the format 'category/Fandom?c1=ID&c2=ID'. "
            "Find character IDs by inspecting FFNet's filter dropdowns in your browser. "
            "Example: 'book/Harry-Potter?c1=1&c2=5549' for Harry/Draco."
        )

    # --- Page fetching ---

    # Fetches and parses a listing page via FlareSolverr
    def _fetch_listing_page(self, tag: str, page: int, language: str = "") -> list[WorkResult] | None:
        url = self._build_listing_url(tag, page, language)
        html = self._fetch_html(url)

        if html is None:
            return None

        return self._parse_listing(html)

    # Builds the FFNet listing URL from the tag specification
    @staticmethod
    def _build_listing_url(tag: str, page: int, language: str = "") -> str:
        if "?" in tag:
            base_path, params = tag.split("?", 1)
            url = f"{SITE_BASE}/{base_path}/?{params}&srt=1&r=10&p={page}"

        else:
            url = f"{SITE_BASE}/{tag}/?srt=1&r=10&p={page}"

        if language:
            lan_id = LANGUAGE_MAP.get(language.lower(), language)
            url += f"&lan={lan_id}"

        return url

    # Fetches page HTML through FlareSolverr
    def _fetch_html(self, url: str) -> str | None:
        if self._flaresolverr is None:
            logger.error("[Experimental] FFNet cannot fetch without FlareSolverr")
            return None

        result = self._flaresolverr.fetch(url)

        if result is None:
            self._mark_unavailable(
                "[Experimental] FlareSolverr could not fetch FFNet page"
            )
            return None

        if result.status == 429:
            self._rate_limited = True
            logger.warning(
                "[Experimental] FFNet rate limit hit via FlareSolverr. "
                "Skipping remaining searches this run"
            )
            return None

        if result.status in (403, 503):
            self._mark_unavailable(
                "[Experimental] FFNet returned HTTP %d — Cloudflare may be blocking access",
                result.status,
            )
            return None

        if result.status in (502, 504):
            self._mark_unavailable(
                "[Experimental] FFNet returned HTTP %d - site appears to be down",
                result.status,
            )
            return None

        return result.html

    # --- HTML parsing ---

    # Parses a listing page into WorkResult objects
    def _parse_listing(self, html: str) -> list[WorkResult]:
        soup = BeautifulSoup(html, "html.parser")
        entries = soup.select(".z-list")
        results = []

        for entry in entries:
            work = self._parse_story_entry(entry)

            if work is not None:
                results.append(work)

        logger.debug(
            "Parsed %d stories from %d listing entries",
            len(results), len(entries),
        )
        return results

    # Parses a single .z-list story entry into a WorkResult
    @staticmethod
    def _parse_story_entry(entry) -> WorkResult | None:
        try:
            title_el = entry.select_one(".stitle")

            if title_el is None:
                return None

            title = title_el.get_text(strip=True)
            story_path = title_el.get("href", "")

            if not story_path:
                return None

            id_match = re.search(r"/s/(\d+)/", story_path)

            if id_match is None:
                return None

            story_id = int(id_match.group(1))
            story_url = f"{SITE_BASE}{story_path}"

            author = "Unknown"

            for link in entry.select("a"):
                href = link.get("href", "")

                if href.startswith("/u/"):
                    author = link.get_text(strip=True)
                    break

            meta_el = entry.select_one(".xgray") or entry.select_one(".xcontrast_txt")
            meta_text = meta_el.get_text() if meta_el else ""
            rating = _extract_rating(meta_text)
            word_count = _extract_number(meta_text, r"Words:\s*([\d,]+)")
            chapters_posted = _extract_number(meta_text, r"Chapters:\s*([\d,]+)") or 1
            date_published = _extract_date(meta_el)
            is_complete = "Complete" in meta_text
            characters = _extract_characters(meta_text)
            summary = ""
            indent_div = entry.select_one(".z-indent")

            if indent_div:
                for node in indent_div.children:
                    if isinstance(node, str):
                        text = node.strip()

                        if len(text) > 20:
                            summary = text
                            break

                    elif hasattr(node, "name") and node.name == "div" and "xgray" not in (node.get("class") or []):
                        text = node.get_text(strip=True)

                        if len(text) > 20 and "Rated:" not in text:
                            summary = text
                            break

                if summary and len(summary) > 500:
                    summary = summary[:500].rsplit(" ", 1)[0] + "..."

            return WorkResult(
                work_id=story_id,
                title=title,
                authors=[author],
                summary=summary,
                url=story_url,
                relationships=characters,
                date_published=date_published,
                word_count=word_count,
                chapters=f"{chapters_posted}/{'?' if not is_complete else chapters_posted}",
                is_complete=is_complete,
                rating=rating,
                is_restricted=False,
            )

        except (KeyError, ValueError, TypeError) as e:
            logger.warning("Failed to parse FFNet story entry: %s", e)
            return None

    # Marks the site as unavailable
    def _mark_unavailable(self, message: str, *args) -> None:
        self.site_unavailable = True
        logger.warning(message + ". Will retry on next scheduled run", *args)


# --- Metadata extraction helpers ---

# Extracts the rating from metadata text
def _extract_rating(meta: str) -> str:
    match = re.search(r"Rated:\s*(?:Fiction\s+)?([KTMA][+]?)", meta)

    if match:
        return RATING_MAP.get(match.group(1), match.group(1))

    return "Not Rated"


# Extracts a numeric value matching a pattern from metadata text
def _extract_number(meta: str, pattern: str) -> int:
    match = re.search(pattern, meta)

    if match:
        return int(match.group(1).replace(",", ""))

    return 0


# Extracts the most recent date from metadata span's inner elements
def _extract_date(meta_el) -> datetime:
    if meta_el is None:
        return datetime.min.replace(tzinfo=timezone.utc)

    spans = meta_el.select("span[data-xutime]")

    if spans:
        timestamps = []

        for span in spans:
            try:
                ts = int(span["data-xutime"])
                timestamps.append(ts)

            except (ValueError, KeyError):
                pass

        if timestamps:
            most_recent = max(timestamps)
            return datetime.fromtimestamp(most_recent, tz=timezone.utc)

    meta_text = meta_el.get_text()
    date_match = re.search(
        r"(?:Updated|Published):\s+(\w+\s+\d+(?:,\s*\d{4})?)", meta_text
    )

    if date_match:
        date_str = date_match.group(1)

        for fmt in ("%b %d, %Y", "%b %d"):
            try:
                parsed = datetime.strptime(date_str, fmt)

                if parsed.year == 1900:
                    parsed = parsed.replace(year=datetime.now().year)

                return parsed.replace(tzinfo=timezone.utc)

            except ValueError:
                continue

    return datetime.min.replace(tzinfo=timezone.utc)


# Extracts character names from FFNet metadata
def _extract_characters(meta: str) -> list[str]:
    published_match = re.search(
        r"Published:\s*(?:<[^>]+>[^<]*</[^>]+>|[A-Z][a-z]+ \d+(?:, \d{4})?|\d+[hmd] ago)",
        meta,
    )

    if not published_match:
        return []

    after_published = meta[published_match.end():]
    after_published = re.sub(r"^\s*-\s*", "", after_published).strip()

    if not after_published:
        return []

    after_published = after_published.replace("Complete", "").strip()
    after_published = re.sub(r"^\s*-\s*", "", after_published).strip()

    if not after_published:
        return []

    characters = []

    for bracket_match in re.finditer(r"\[([^\]]+)\]", after_published):
        for char in bracket_match.group(1).split(","):
            char = char.strip()

            if char:
                characters.append(char)

    remaining = re.sub(r"\[([^\]]+)\]", "", after_published).strip()
    remaining = re.sub(r"^\s*,?\s*", "", remaining).strip()

    if remaining:
        for char in remaining.split(","):
            char = char.strip()

            if char:
                characters.append(char)

    return characters
