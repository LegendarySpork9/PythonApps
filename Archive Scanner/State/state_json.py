# Load libraries
import json
import logging
import os
from datetime import datetime

from State import StateBackend

logger = logging.getLogger("archive_scanner.state_json")

ID_CAP_PER_TAG = 500
STATE_FILENAME = "seen_works.json"


class JsonStateBackend(StateBackend):
    def __init__(self, state_dir: str):
        self._path = os.path.join(state_dir, STATE_FILENAME)
        self._state: dict[str, list[int]] = self._load_file()

    # Loads the state file from disk
    def _load_file(self) -> dict[str, list[int]]:
        if not os.path.exists(self._path):
            logger.info("No %s found, starting with empty state", STATE_FILENAME)
            return {}

        try:
            with open(self._path, "r", encoding="utf-8") as f:
                data = json.load(f)
                
        except json.JSONDecodeError:
            logger.warning("%s is corrupted, resetting to empty state", STATE_FILENAME)
            return {}

        if not isinstance(data, dict):
            logger.warning("%s has unexpected format, resetting to empty state", STATE_FILENAME)
            return {}

        return data

    # Writes the state file to disk
    def _save_file(self) -> None:
        tmp_path = self._path + ".tmp"

        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(self._state, f, indent=2)

        os.replace(tmp_path, self._path)

    # Loads seen work IDs for a key
    def load(self, key: str) -> list[int]:
        return list(self._state.get(key, []))

    # Saves seen work IDs for a key
    def save(self, key: str, work_ids: list[int]) -> None:
        self._state[key] = work_ids[-ID_CAP_PER_TAG:]
        self._save_file()

    # Adds new work IDs to the existing set
    def add_works(self, key: str, new_ids: list[int]) -> None:
        existing = self._state.get(key, [])
        existing.extend(new_ids)
        self._state[key] = existing[-ID_CAP_PER_TAG:]
        self._save_file()

    # Gets all stored keys
    def get_all_keys(self) -> list[str]:
        return [k for k in self._state.keys() if k != "last_scan"]

    # Gets the last scan timestamp for a key
    def get_last_scan(self, key: str) -> datetime | None:
        scans = self._state.get("last_scan", {})
        raw = scans.get(key)

        if raw is None:
            return None

        try:
            return datetime.fromisoformat(raw)

        except (ValueError, TypeError):
            return None

    # Sets the last scan timestamp for a key
    def set_last_scan(self, key: str, timestamp: datetime) -> None:
        if "last_scan" not in self._state:
            self._state["last_scan"] = {}

        self._state["last_scan"][key] = timestamp.isoformat()
        self._save_file()
