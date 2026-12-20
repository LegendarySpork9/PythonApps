# Load libraries
import logging

import hvac
import keyring

logger = logging.getLogger("archive_scanner.vault")

KEYRING_SERVICE = "vault"


# Retrieves secrets from HashiCorp Vault using AppRole authentication
def get_secrets(vault_address: str, role_id: str, secret_path: str, ca_cert: str = "") -> dict | None:
    secret_id = _get_secret_id(role_id)

    if secret_id is None:
        return None

    verify = ca_cert if ca_cert else True

    try:
        client = hvac.Client(url=vault_address, verify=verify)
        client.auth.approle.login(role_id=role_id, secret_id=secret_id)

        response = client.secrets.kv.v2.read_secret_version(path=secret_path)
        return response["data"]["data"]

    except hvac.exceptions.InvalidRequest as e:
        logger.warning("Vault authentication failed: %s", e)
        return None

    except hvac.exceptions.Forbidden as e:
        logger.warning("Vault access denied for path '%s': %s", secret_path, e)
        return None

    except Exception as e:
        logger.warning("Vault unavailable: %s", e)
        return None


# Retrieves the Secret ID from the OS credential store
def _get_secret_id(role_id: str) -> str | None:
    try:
        secret_id = keyring.get_password(KEYRING_SERVICE, role_id)

        if not secret_id:
            logger.warning("No Vault Secret ID found in credential store for role '%s'", role_id)
            return None

        return secret_id

    except Exception as e:
        logger.warning("Failed to read Vault Secret ID from credential store: %s", e)
        return None
