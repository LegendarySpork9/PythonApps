# Load libraries
from Adapters.ao3 import AO3Adapter
from Adapters.base import SiteAdapter
from Adapters.fimfiction import FimfictionAdapter
from Adapters.xenforo import SpaceBattlesAdapter, SufficientVelocityAdapter

ADAPTER_REGISTRY: dict[str, type[SiteAdapter]] = {
    "ao3": AO3Adapter,
    "fimfiction": FimfictionAdapter,
    "spacebattles": SpaceBattlesAdapter,
    "sufficientvelocity": SufficientVelocityAdapter,
}


# Gets an adapter instance for the given site
def get_adapter(site: str) -> SiteAdapter | None:
    adapter_cls = ADAPTER_REGISTRY.get(site.lower())

    if adapter_cls is None:
        return None

    return adapter_cls()
