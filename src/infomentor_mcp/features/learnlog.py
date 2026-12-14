"""Paginated Lärlogg entries for linked children."""

from __future__ import annotations

from infomentor_mcp.errors import InvalidInput, UnexpectedInfoMentorResponse
from infomentor_mcp.features.attachments import AttachmentReader
from infomentor_mcp.hub.hub import Hub
from infomentor_mcp.models import LearnLogEntry


class LearnLog:
    PATH = "/learnlog/learnlog/getlearnlogs"
    MAX_PAGE_SIZE = 100

    def __init__(self, hub: Hub) -> None:
        self.hub = hub

    def items(
        self, child_ids: list[str] | None = None, *, page_number: int = 1, page_size: int = 20,
        include_attachments: bool = True,
    ) -> list[LearnLogEntry]:
        """Read one upstream page for each selected child, with optional attachment text."""
        if (
            isinstance(page_number, bool) or not isinstance(page_number, int) or page_number < 1
            or isinstance(page_size, bool) or not isinstance(page_size, int)
            or not 1 <= page_size <= self.MAX_PAGE_SIZE
        ):
            raise InvalidInput(
                "Use page_number >= 1 and page_size 1-100.", code="invalid_pagination",
            )
        return self.hub.run(
            lambda: self._items(
                child_ids, page_number=page_number, page_size=page_size,
                include_attachments=include_attachments,
            )
        )

    def read_selected(
        self, child_id: str, *, page_number: int, page_size: int,
    ) -> list[LearnLogEntry]:
        """Read one page of the pupil currently selected in Hub."""
        response = self.hub.transport.get(
            self.PATH,
            params={
                "learnLogType": 0,
                "pageNumber": page_number,
                "pageSize": page_size,
            },
        )
        try:
            rows = response.json()
        except ValueError:
            raise UnexpectedInfoMentorResponse(
                "Lärlogg response did not contain a list."
            ) from None
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise UnexpectedInfoMentorResponse("Lärlogg response contained invalid entries.")
        return [LearnLogEntry.from_hub(child_id, row) for row in rows]

    def _items(
        self, child_ids: list[str] | None, *, page_number: int, page_size: int,
        include_attachments: bool,
    ) -> list[LearnLogEntry]:
        items = []
        reader = AttachmentReader(self.hub.transport) if include_attachments else None
        with self.hub.pupils.visiting(child_ids) as children:
            for child in children:
                self.hub.pupils.select(child.id)
                child_items = self.read_selected(
                    child.id, page_number=page_number, page_size=page_size,
                )
                if reader:
                    reader.enrich_learnlog(child_items)
                items.extend(child_items)
        return items
