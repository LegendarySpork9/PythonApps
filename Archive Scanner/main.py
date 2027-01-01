# Load libraries
import logging
import os
import sys
import time
from datetime import datetime, timezone

from Utilities.logging_setup import setup_logging
from Utilities.config import load_config, AppConfig, AO3Config
from Utilities.flaresolverr import FlareSolverrClient
from Utilities.email_builder import build_digest_email
from Utilities.email_sender import send_email
from State import get_state_backend, StateBackend
from Adapters import get_adapter
from Adapters.base import SiteAdapter, WorkResult

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

logger = logging.getLogger("archive_scanner.main")


# Runs the archive scanner
def main():
    setup_logging(SCRIPT_DIR)
    logger.info("Archive Scanner starting")

    config = load_config(os.path.join(SCRIPT_DIR, "config.json"))

    if config is None:
        logger.error("Failed to load configuration, exiting")
        sys.exit(1)

    _apply_vault_secrets(config)

    logger.info("Configuration loaded successfully")
    logger.info("Storage mode: %s", config.storage.mode)
    logger.info("Relationships configured: %d", len(config.relationships))

    state = get_state_backend(config, SCRIPT_DIR)
    logger.info("State backend initialised: %s", type(state).__name__)

    flaresolverr = _init_flaresolverr(config)
    adapters = _init_adapters(config, flaresolverr)

    if not adapters:
        logger.error("No adapters available, exiting")
        sys.exit(1)

    new_works_by_tag, scanned_keys, display_names = _poll_relationships(config, state, adapters)
    total_new = sum(len(works) for works in new_works_by_tag.values())

    if total_new > 0:
        logger.info(
            "Found %d new work(s) across %d tag(s)", total_new, len(new_works_by_tag)
        )

        subject, html_body = build_digest_email(
            new_works_by_tag, config.email.subject_prefix, display_names
        )

        if send_email(config.smtp, config.email, subject, html_body, config.graph_api):
            _update_state(state, new_works_by_tag, scanned_keys)

        else:
            logger.error("Email send failed — state not updated, works will be retried next run")
            _close_adapters(adapters)

            if flaresolverr is not None:
                flaresolverr.close()

            sys.exit(1)

    else:
        _update_state(state, {}, scanned_keys)
        logger.info("No new works found")

    _close_adapters(adapters)

    if flaresolverr is not None:
        flaresolverr.close()

    logger.info("Archive Scanner finished")


# Loads secrets from Vault and overrides config values
def _apply_vault_secrets(config: AppConfig) -> None:
    vault = config.vault

    if not vault.address:
        return

    from hunter_vault import get_secrets

    logger.info("Vault configured at %s, loading secrets", vault.address)

    vault_cfg = {"vault": {"address": vault.address, "role_id": vault.role_id, "ca_cert": vault.ca_cert}}

    ao3_secrets = get_secrets(vault_cfg, "archive-scanner/ao3")

    if ao3_secrets:
        if config.ao3 is not None:
            config.ao3.username = ao3_secrets.get("username", config.ao3.username)
            config.ao3.password = ao3_secrets.get("password", config.ao3.password)
            logger.info("AO3 credentials loaded from Vault")

        else:
            username = ao3_secrets.get("username", "")
            password = ao3_secrets.get("password", "")

            if username and password:
                config.ao3 = AO3Config(username=username, password=password)
                logger.info("AO3 credentials loaded from Vault")

            else:
                logger.warning("Vault ao3 secrets incomplete — running without AO3 credentials")

    else:
        if config.ao3 is not None:
            logger.warning("AO3 secrets not available from Vault, using config file values")

        else:
            logger.warning(
                "AO3 credentials not available from config or Vault — "
                "authenticated AO3 operations will be skipped"
            )

    smtp_secrets = get_secrets(vault_cfg, "archive-scanner/smtp")

    if smtp_secrets:
        config.smtp.host = smtp_secrets.get("host", config.smtp.host)
        config.smtp.username = smtp_secrets.get("username", config.smtp.username)
        config.smtp.password = smtp_secrets.get("password", config.smtp.password)

        if "port" in smtp_secrets:
            try:
                config.smtp.port = int(smtp_secrets["port"])
                
            except (ValueError, TypeError):
                pass

        logger.info("SMTP credentials loaded from Vault")

    else:
        logger.warning("SMTP secrets not available from Vault, using config file values")

    fim_secrets = get_secrets(vault_cfg, "archive-scanner/fimfiction")

    if fim_secrets:
        config.fimfiction.client_id = fim_secrets.get("client_id", config.fimfiction.client_id)
        config.fimfiction.client_secret = fim_secrets.get("client_secret", config.fimfiction.client_secret)
        config.fimfiction.bearer_token = fim_secrets.get("bearer_token", config.fimfiction.bearer_token)
        logger.info("Fimfiction credentials loaded from Vault")

    else:
        logger.warning("Fimfiction secrets not available from Vault, using config file values")

    graph_secrets = get_secrets(vault_cfg, "archive-scanner/graph_api")

    if graph_secrets:
        config.graph_api.tenant_id = graph_secrets.get("tenant_id", config.graph_api.tenant_id)
        config.graph_api.client_id = graph_secrets.get("client_id", config.graph_api.client_id)
        config.graph_api.client_secret = graph_secrets.get("client_secret", config.graph_api.client_secret)
        logger.info("Graph API credentials loaded from Vault")

    else:
        logger.warning("Graph API secrets not available from Vault, using config file values")


# Initialises the FlareSolverr client if configured
def _init_flaresolverr(config: AppConfig) -> FlareSolverrClient | None:
    if not config.flaresolverr.url:
        return None

    client = FlareSolverrClient(config.flaresolverr.url)

    if client.is_available():
        logger.info("FlareSolverr available at %s", config.flaresolverr.url)
        return client

    logger.warning(
        "FlareSolverr configured at %s but not reachable - continuing without it",
        config.flaresolverr.url,
    )
    client.close()
    return None


# Initialises and authenticates site adapters
def _init_adapters(
    config: AppConfig, flaresolverr: FlareSolverrClient | None
) -> dict[str, SiteAdapter]:
    sites_needed = set(rel.site.lower() for rel in config.relationships)
    adapters: dict[str, SiteAdapter] = {}

    for site in sites_needed:
        adapter = get_adapter(site)

        if adapter is None:
            logger.warning("No adapter available for site '%s', skipping", site)
            continue

        if flaresolverr is not None:
            adapter.set_flaresolverr(flaresolverr)

        adapter.set_request_delay(config.search.delay_between_requests_seconds)

        if site == "ao3":
            if config.ao3 is not None:
                creds = {"username": config.ao3.username, "password": config.ao3.password}

            else:
                logger.warning("AO3 credentials not available — running in unauthenticated mode")
                creds = {}

        elif site == "fimfiction":
            creds = {
                "client_id": config.fimfiction.client_id,
                "client_secret": config.fimfiction.client_secret,
                "bearer_token": config.fimfiction.bearer_token,
            }

        elif site in ("spacebattles", "sufficientvelocity", "wattpad", "quotev", "ffnet"):
            creds = {}

        else:
            logger.warning("No credentials configured for site '%s'", site)
            continue

        try:
            if adapter.authenticate(creds):
                adapters[site] = adapter
                logger.info("Authenticated with %s", site)

            elif adapter.site_unavailable:
                pass

            else:
                logger.error(
                    "Authentication failed for %s, skipping all %s relationships",
                    site, site,
                )

        except Exception as e:
            if adapter.is_experimental:
                logger.warning(
                    "[Experimental] %s adapter failed during authentication: %s", site, e
                )

            else:
                logger.error("Unexpected error authenticating with %s: %s", site, e)

    return adapters


# Polls each relationship for new works
def _poll_relationships(
    config: AppConfig,
    state: StateBackend,
    adapters: dict[str, SiteAdapter],
) -> tuple[dict[str, list[WorkResult]], list[str], dict[str, str]]:
    new_works_by_tag: dict[str, list[WorkResult]] = {}
    display_names: dict[str, str] = {}
    scanned_keys: list[str] = []
    first_search = True

    for rel in config.relationships:
        site = rel.site.lower()
        adapter = adapters.get(site)
        log_name = rel.display_name or rel.tag

        if adapter is None:
            logger.debug("Skipping '%s:%s' — no adapter", site, log_name)
            continue

        if adapter.site_unavailable:
            logger.debug("Skipping '%s:%s' - site unavailable", site, log_name)
            continue

        if hasattr(adapter, "is_rate_limited") and adapter.is_rate_limited:
            logger.warning("Skipping '%s:%s' - adapter is rate-limited", site, log_name)
            continue

        if not first_search:
            time.sleep(config.search.delay_between_requests_seconds)

        first_search = False
        state_key = f"{site}:{rel.tag}"
        seen_ids = set(state.load(state_key))

        if rel.display_name:
            display_names[state_key] = rel.display_name

        last_scan = state.get_last_scan(state_key)
        cutoff = max(rel.track_from, last_scan) if last_scan else rel.track_from

        logger.info("Searching %s for '%s'", site, log_name)

        try:
            results = adapter.search(
                rel.tag,
                config.search.max_pages,
                config.search.delay_between_requests_seconds,
                cutoff,
                config.search.language,
            )

        except Exception as e:
            if adapter.is_experimental:
                logger.warning(
                    "[Experimental] %s search failed for '%s': %s", site, log_name, e
                )
                continue

            raise

        if results is None:
            logger.warning("Search failed for '%s', will retry next run", log_name)
            continue

        if not results:
            logger.info("No results for '%s'", log_name)
            scanned_keys.append(state_key)
            continue

        unseen = [w for w in results if w.work_id not in seen_ids]

        if not unseen:
            logger.info(
                "All %d result(s) for '%s' already seen", len(results), log_name
            )
            scanned_keys.append(state_key)
            continue

        new_works = []
        silent_mark = []

        for work in unseen:
            if work.date_published >= cutoff:
                new_works.append(work)

            else:
                silent_mark.append(work.work_id)

        if silent_mark:
            state.add_works(state_key, silent_mark)
            logger.info(
                "Silently marked %d old work(s) as seen for '%s'",
                len(silent_mark), log_name,
            )

        if new_works:
            new_works_by_tag[state_key] = new_works
            logger.info("Found %d new work(s) for '%s'", len(new_works), log_name)

        scanned_keys.append(state_key)

    return new_works_by_tag, scanned_keys, display_names


# Saves new work IDs and updates last scan timestamps
def _update_state(
    state: StateBackend,
    new_works_by_tag: dict[str, list[WorkResult]],
    scanned_keys: list[str],
) -> None:
    now = datetime.now(timezone.utc)

    for state_key, works in new_works_by_tag.items():
        new_ids = [w.work_id for w in works]
        state.add_works(state_key, new_ids)
        logger.debug("Saved %d new ID(s) for '%s'", len(new_ids), state_key)

    for state_key in scanned_keys:
        state.set_last_scan(state_key, now)


# Closes all adapter connections
def _close_adapters(adapters: dict[str, SiteAdapter]) -> None:
    for site, adapter in adapters.items():
        try:
            adapter.close()
            
        except Exception:
            pass


if __name__ == "__main__":
    main()
