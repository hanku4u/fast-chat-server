"""Cross-request coordination: notifications and a shared cache.

Two backends with the same interface:

* in-memory (default): single process.
* Redis / Dragonfly (``redis_url`` set): shared across workers. Only plain
  commands (GET/SET/DEL, PUBLISH/SUBSCRIBE) are used, so Dragonfly works too.
"""

from fast_chat_server.bus.base import Bus, Cache, Notifier, Subscription
from fast_chat_server.bus.factory import create_bus

__all__ = ["Bus", "Cache", "Notifier", "Subscription", "create_bus"]
