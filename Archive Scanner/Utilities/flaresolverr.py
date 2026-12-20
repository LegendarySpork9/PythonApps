# Load libraries
import logging
from dataclasses import dataclass

import os

import httpx2

logger = logging.getLogger("archive_scanner.flaresolverr")

SESSION_NAME = f"ArchiveScanner_{os.getpid()}"


@dataclass
class FlareSolverrResponse:
    status: int
    html: str
    cookies: dict[str, str]
    user_agent: str


class FlareSolverrClient:
    def __init__(self, url: str):
        self._url = url.rstrip("/")
        self._http = httpx2.Client(timeout=130)

    # Creates a named browser session
    def create_session(self) -> None:
        self.destroy_session()

        logger.debug("Creating FlareSolverr session '%s'", SESSION_NAME)

        self._post({
            "cmd": "sessions.create",
            "session": SESSION_NAME,
        })

    # Destroys the named browser session
    def destroy_session(self) -> None:
        try:
            self._post({
                "cmd": "sessions.destroy",
                "session": SESSION_NAME,
            })

        except Exception:
            pass

    # Fetches a page through FlareSolverr's headless browser
    def fetch(self, url: str, cookies: list[dict] | None = None) -> FlareSolverrResponse | None:
        logger.debug("FlareSolverr fetching %s", url)

        payload: dict = {
            "cmd": "request.get",
            "url": url,
            "session": SESSION_NAME,
            "maxTimeout": 120000,
        }

        if cookies:
            payload["cookies"] = cookies

        data = self._post(payload)

        if data is None or data.get("status") != "ok":
            logger.error("FlareSolverr request failed for %s: %s", url, data)
            return None

        solution = data["solution"]

        cookie_dict = {}
        
        for cookie in solution.get("cookies", []):
            cookie_dict[cookie["name"]] = cookie["value"]

        return FlareSolverrResponse(
            status=solution.get("status", 200),
            html=solution.get("response", ""),
            cookies=cookie_dict,
            user_agent=solution.get("userAgent", ""),
        )

    # Checks whether FlareSolverr is reachable
    def is_available(self) -> bool:
        try:
            resp = self._http.get(self._url)
            return resp.status_code == 200

        except Exception:
            return False

    # Closes the HTTP client
    def close(self) -> None:
        self.destroy_session()
        self._http.close()

    # Sends a POST request to the FlareSolverr API
    def _post(self, payload: dict) -> dict | None:
        try:
            resp = self._http.post(f"{self._url}/v1", json=payload)
            return resp.json()

        except httpx2.HTTPError as e:
            logger.error("FlareSolverr connection error: %s", e)
            return None

        except ValueError:
            logger.error("FlareSolverr returned invalid JSON")
            return None
