# Load libraries
from Adapters.ao3 import AO3Adapter
from Adapters.base import SiteAdapter

ADAPTER_REGISTRY: dict[str, type[SiteAdapter]] = {
    "ao3": AO3Adapter,
}


# Gets an adapter instance for the given site
def get_adapter(site: str) -> SiteAdapter | None:
    adapter_cls = ADAPTER_REGISTRY.get(site.lower())

    if adapter_cls is None:
        return None

    return adapter_cls()
