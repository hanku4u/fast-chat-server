"""``MatrixServer.federation``: the pieces of the Server-Server API, wired together."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fast_chat_server.federation.backfill import BackfillHandler
from fast_chat_server.federation.client import FederationClient
from fast_chat_server.federation.inbound import InboundHandler
from fast_chat_server.federation.keyring import KeyRing
from fast_chat_server.federation.membership import MembershipHandler
from fast_chat_server.federation.outbound import OutboundSender

if TYPE_CHECKING:
    from fast_chat_server.app import MatrixServer


class FederationService:
    def __init__(self, server: MatrixServer) -> None:
        self.server = server
        self.client = FederationClient(server)
        self.keyring = KeyRing(server)
        self.inbound = InboundHandler(server)
        self.outbound = OutboundSender(server)
        self.membership = MembershipHandler(server)
        self.backfill = BackfillHandler(server)

    @property
    def enabled(self) -> bool:
        return self.server.settings.federation.mode != "disabled"

    async def start(self) -> None:
        if self.enabled:
            await self.outbound.start()

    async def stop(self) -> None:
        await self.outbound.stop()
