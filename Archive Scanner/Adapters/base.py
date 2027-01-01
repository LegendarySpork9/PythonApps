# Load libraries
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from Utilities.flaresolverr import FlareSolverrClient


@dataclass
class WorkResult:
    work_id: int
    title: str
    authors: list[str]
    summary: str
    url: str
    relationships: list[str]
    date_published: datetime
    word_count: int
    chapters: str
    is_complete: bool
    rating: str
    is_restricted: bool


class SiteAdapter(ABC):
    site_unavailable: bool = False
    is_experimental: bool = False
    _flaresolverr: FlareSolverrClient | None = None
    _request_delay: int = 6

    # Sets the FlareSolverr client for Cloudflare bypass
    def set_flaresolverr(self, client: FlareSolverrClient) -> None:
        self._flaresolverr = client

    # Sets the delay between requests in seconds
    def set_request_delay(self, delay: int) -> None:
        self._request_delay = delay

    # Authenticates with the site
    @abstractmethod
    def authenticate(self, config: dict) -> bool:
        ...

    # Searches for works matching a tag
    @abstractmethod
    def search(self, tag: str, max_pages: int, delay: int, cutoff: datetime | None = None, language: str = "") -> list[WorkResult] | None:
        ...

    # Checks whether a tag is valid on this site
    @abstractmethod
    def validate_tag(self, tag: str) -> bool:
        ...

    # Gets the expected tag format for this site
    @abstractmethod
    def get_tag_format_help(self) -> str:
        ...

    # Releases any resources held by the adapter
    def close(self) -> None:
        pass
