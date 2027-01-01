# Load libraries
import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone

logger = logging.getLogger("archive_scanner.config")


@dataclass
class AO3Config:
    username: str
    password: str


@dataclass
class SmtpConfig:
    host: str
    port: int
    username: str
    password: str
    use_tls: bool = True


@dataclass
class EmailConfig:
    from_address: str
    to_address: str
    subject_prefix: str = "[Archive Scanner]"


@dataclass
class Relationship:
    site: str
    tag: str
    track_from: datetime
    display_name: str = ""


@dataclass
class StorageConfig:
    mode: str = "json"
    sqlite_path: str = ""


@dataclass
class SearchConfig:
    max_pages: int = 2
    delay_between_requests_seconds: int = 3
    language: str = ""


@dataclass
class FlareSolverrConfig:
    url: str = ""


@dataclass
class FimfictionConfig:
    client_id: str = ""
    client_secret: str = ""
    bearer_token: str = ""


@dataclass
class GraphApiConfig:
    tenant_id: str = ""
    client_id: str = ""
    client_secret: str = ""
    sender_address: str = ""


@dataclass
class VaultConfig:
    address: str = ""
    role_id: str = ""
    ca_cert: str = ""


@dataclass
class AppConfig:
    relationships: list[Relationship]
    smtp: SmtpConfig
    email: EmailConfig
    ao3: AO3Config | None = None
    storage: StorageConfig = field(default_factory=StorageConfig)
    search: SearchConfig = field(default_factory=SearchConfig)
    flaresolverr: FlareSolverrConfig = field(default_factory=FlareSolverrConfig)
    fimfiction: FimfictionConfig = field(default_factory=FimfictionConfig)
    graph_api: GraphApiConfig = field(default_factory=GraphApiConfig)
    vault: VaultConfig = field(default_factory=VaultConfig)


# Loads and validates the configuration file
def load_config(config_path: str) -> AppConfig | None:
    if not os.path.exists(config_path):
        logger.error("config.json not found at %s", config_path)
        return None

    try:
        with open(config_path, "r", encoding="utf-8") as f:
            raw = json.load(f)

    except json.JSONDecodeError as e:
        logger.error("config.json contains invalid JSON: %s", e)
        return None

    required_sections = ["relationships", "smtp", "email"]
    missing = [s for s in required_sections if s not in raw]

    if missing:
        for section in missing:
            logger.error("config.json missing required section: '%s'", section)
        return None

    ao3_raw = raw.get("ao3")

    if ao3_raw:
        ao3 = _parse_ao3(ao3_raw)

        if ao3 is None:
            logger.warning(
                "ao3 section present but invalid — continuing without AO3 credentials, "
                "restricted works will not be accessible"
            )

    else:
        ao3 = None
        logger.info(
            "ao3 section not present in config — AO3 will run in unauthenticated mode, "
            "restricted works will not be accessible"
        )

    relationships = _parse_relationships(raw["relationships"])

    if not relationships:
        logger.error("No valid relationships found in config")
        return None

    smtp = _parse_smtp(raw["smtp"])

    if smtp is None:
        return None

    email_config = _parse_email(raw["email"])

    if email_config is None:
        return None

    storage = _parse_storage(raw.get("storage", {}))
    search = _parse_search(raw.get("search", {}))
    flaresolverr = _parse_flaresolverr(raw.get("flaresolverr", {}))
    fimfiction = _parse_fimfiction(raw.get("fimfiction", {}))
    graph_api = _parse_graph_api(raw.get("graph_api", {}))
    vault = _parse_vault(raw.get("vault", {}))

    return AppConfig(
        ao3=ao3,
        relationships=relationships,
        smtp=smtp,
        email=email_config,
        storage=storage,
        search=search,
        flaresolverr=flaresolverr,
        fimfiction=fimfiction,
        graph_api=graph_api,
        vault=vault,
    )


# Parses the AO3 config section
def _parse_ao3(data: dict) -> AO3Config | None:
    for field_name in ("username", "password"):
        if field_name not in data or not data[field_name]:
            logger.error("ao3 section missing required field: '%s'", field_name)
            return None

    return AO3Config(username=data["username"], password=data["password"])


# Parses the SMTP config section
def _parse_smtp(data: dict) -> SmtpConfig | None:
    for field_name in ("host", "port", "username", "password"):
        if field_name not in data:
            logger.error("smtp section missing required field: '%s'", field_name)
            return None

    if not isinstance(data["port"], int):
        logger.error("smtp.port must be an integer, got: %s", type(data["port"]).__name__)
        return None

    return SmtpConfig(
        host=data["host"],
        port=data["port"],
        username=data["username"],
        password=data["password"],
        use_tls=data.get("use_tls", True),
    )


# Parses the email config section
def _parse_email(data: dict) -> EmailConfig | None:
    for field_name in ("from_address", "to_address"):
        if field_name not in data or not data[field_name]:
            logger.error("email section missing required field: '%s'", field_name)
            return None

    return EmailConfig(
        from_address=data["from_address"],
        to_address=data["to_address"],
        subject_prefix=data.get("subject_prefix", "[Archive Scanner]"),
    )


# Parses the relationships config section
def _parse_relationships(data: list) -> list[Relationship]:
    if not isinstance(data, list) or not data:
        logger.error("relationships must be a non-empty list")
        return []

    valid = []

    for i, rel in enumerate(data):
        if not isinstance(rel, dict):
            logger.error("relationships[%d] is not an object", i)
            continue

        site = rel.get("site")
        tag = rel.get("tag")

        if not site or not tag:
            logger.error("relationships[%d] missing 'site' or 'tag'", i)
            continue

        track_from_raw = rel.get("track_from")

        if not track_from_raw:
            logger.error(
                "Relationship '%s:%s' missing track_from — "
                "this field is required to prevent flooding on first run",
                site, tag,
            )
            continue

        try:
            parsed = datetime.fromisoformat(track_from_raw)

            if parsed.tzinfo is not None:
                track_from = parsed.astimezone(timezone.utc)

            else:
                track_from = parsed.replace(tzinfo=timezone.utc)
            
        except (ValueError, TypeError) as e:
            logger.error(
                "Relationship '%s:%s' has invalid track_from '%s': %s",
                site, tag, track_from_raw, e,
            )
            continue

        display_name = rel.get("display_name", "")

        valid.append(Relationship(site=site, tag=tag, track_from=track_from, display_name=display_name))

    return valid


# Parses the storage config section
def _parse_storage(data: dict) -> StorageConfig:
    mode = data.get("mode", "json")

    if mode not in ("json", "sqlite"):
        logger.warning(
            "Unrecognised storage mode '%s', defaulting to 'json'", mode
        )
        mode = "json"

    sqlite_path = data.get("sqlite_path", "")

    if mode == "sqlite" and not sqlite_path:
        logger.warning(
            "storage.mode is 'sqlite' but sqlite_path is empty, defaulting to 'json'"
        )
        mode = "json"

    return StorageConfig(mode=mode, sqlite_path=sqlite_path)


# Parses the search config section
def _parse_search(data: dict) -> SearchConfig:
    max_pages = data.get("max_pages", 2)
    delay = data.get("delay_between_requests_seconds", 3)

    if not isinstance(max_pages, int) or max_pages < 1:
        logger.warning("search.max_pages must be a positive integer, defaulting to 2")
        max_pages = 2

    if not isinstance(delay, int) or delay < 0:
        logger.warning(
            "search.delay_between_requests_seconds must be a non-negative integer, "
            "defaulting to 3"
        )
        delay = 3

    language = data.get("language", "")

    if not isinstance(language, str):
        logger.warning("search.language must be a string, ignoring")
        language = ""

    return SearchConfig(
        max_pages=max_pages,
        delay_between_requests_seconds=delay,
        language=language,
    )


# Parses the FlareSolverr config section
def _parse_flaresolverr(data: dict) -> FlareSolverrConfig:
    url = data.get("url", "")

    if url and not url.startswith("http"):
        logger.warning("flaresolverr.url must start with http, ignoring: '%s'", url)
        url = ""

    return FlareSolverrConfig(url=url)


# Parses the Fimfiction config section
def _parse_fimfiction(data: dict) -> FimfictionConfig:
    return FimfictionConfig(
        client_id=data.get("client_id", ""),
        client_secret=data.get("client_secret", ""),
        bearer_token=data.get("bearer_token", ""),
    )


# Parses the Vault config section
def _parse_vault(data: dict) -> VaultConfig:
    address = data.get("address", "")
    role_id = data.get("role_id", "")

    if address and not address.startswith("http"):
        logger.warning("vault.address must start with http, ignoring: '%s'", address)
        address = ""

    if address and not role_id:
        logger.warning("vault.address is set but vault.role_id is empty, Vault will not be used")
        address = ""

    ca_cert = data.get("ca_cert", "")

    return VaultConfig(address=address, role_id=role_id, ca_cert=ca_cert)


# Parses the Graph API config section
def _parse_graph_api(data: dict) -> GraphApiConfig:
    tenant_id = data.get("tenant_id", "")
    client_id = data.get("client_id", "")
    client_secret = data.get("client_secret", "")

    if tenant_id and client_id and client_secret:
        logger.info("Graph API credentials configured")

    sender_address = data.get("sender_address", "")

    return GraphApiConfig(
        tenant_id=tenant_id,
        client_id=client_id,
        client_secret=client_secret,
        sender_address=sender_address,
    )
