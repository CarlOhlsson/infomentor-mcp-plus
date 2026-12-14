"""Read plain-text message content referenced by a child's notification."""

from __future__ import annotations

import re

from infomentor_mcp.errors import InfoMentorError, InvalidInput, UnexpectedInfoMentorResponse
from infomentor_mcp.features.notifications import Notifications
from infomentor_mcp.hub.hub import Hub
from infomentor_mcp.models import Message, Notification


class Messages:
    PATH = "/Message/Message/GetMessage"

    def __init__(self, hub: Hub) -> None:
        self.hub = hub

    def from_notification(self, child_id: str, notification_id: str) -> Message:
        """Read only a message referenced by the requested child's own notification."""
        if (
            not child_id or not isinstance(notification_id, str)
            or not notification_id.isascii() or not notification_id.isdecimal()
        ):
            raise InvalidInput("Provide a child ID and a numeric message notification ID.")
        return self.hub.run(lambda: self._from_notification(child_id, notification_id))

    def _from_notification(self, child_id: str, notification_id: str) -> Message:
        with self.hub.pupils.visiting([child_id]) as (child,):
            self.hub.pupils.select(child.id)
            notification = next(
                (
                    item for item in Notifications(self.hub).read_selected(child.id)
                    if item.id == notification_id
                ),
                None,
            )
            if notification is None or notification.app_type is None or (
                notification.app_type.casefold() != "message"
            ):
                raise InfoMentorError(
                    "No matching message notification for the requested child.",
                    code="message_not_found",
                )
            message_id = self._message_id(notification)
            response = self.hub.transport.post(self.PATH, {"id": int(message_id)})
            try:
                payload = response.json()
            except ValueError:
                raise UnexpectedInfoMentorResponse(
                    "Message response was not valid JSON."
                ) from None
            return Message.from_hub(child.id, notification_id, message_id, payload)

    @staticmethod
    def _message_id(notification: Notification) -> str:
        reference = notification.source_reference
        if not reference:
            raise InfoMentorError(
                "The notification does not contain a supported message reference.",
                code="unsupported_notification",
            )
        match = re.fullmatch(r"/?#/message/show/([0-9]+)", reference)
        if match is None:
            raise InfoMentorError(
                "The notification does not contain a supported message reference.",
                code="unsupported_notification",
            )
        return match.group(1)
