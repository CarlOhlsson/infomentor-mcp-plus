import asyncio
from io import BytesIO
from zipfile import ZipFile

import httpx
import pytest

from infomentor_mcp.app.mcp import McpApp
from infomentor_mcp.app.service import InfoMentorService
from infomentor_mcp.errors import UnexpectedInfoMentorResponse
from infomentor_mcp.features.learnlog import LearnLog

LEARNLOG = "/learnlog/learnlog/getlearnlogs"


def call(server, tool, args=None):
    return asyncio.run(server.call_tool(tool, args or {})).structured_content


def test_get_learnlog_uses_verified_get_fields_and_selected_child(fake_hub, store):
    fake_hub.route(LEARNLOG, lambda request, child: [
        {
            "id": 123, "title": "Synthetic title", "text": "Synthetic entry",
            "lastModifiedOn": "Synthetic time",
        },
    ], method="GET")

    result = call(
        McpApp(InfoMentorService(store)).build(),
        "get_learnlog",
        {"child_ids": ["first"], "page_number": 2, "page_size": 5},
    )

    assert result["items"][0]["id"] == "123"
    assert result["items"][0]["child_ids"] == ["first"]
    assert result["items"][0]["text"] == "Synthetic entry"
    assert result["items"][0]["last_modified_on"] == "Synthetic time"
    assert result["items"][0]["attachments"] == []
    assert "raw" not in result["items"][0]
    assert result["page_number"] == 2 and result["page_size"] == 5
    assert fake_hub.read_by(LEARNLOG) == ["first"]
    request = fake_hub.requests(LEARNLOG)[0]
    assert request.method == "GET"
    assert dict(request.url.params) == {
        "learnLogType": "0", "pageNumber": "2", "pageSize": "5",
    }


def test_get_learnlog_extracts_verified_pdf_or_docx_attachment(fake_hub, store):
    content = BytesIO()
    with ZipFile(content, "w") as archive:
        archive.writestr(
            "word/document.xml",
            '''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
              <w:body><w:p><w:r><w:t>Synthetic attachment text</w:t></w:r></w:p></w:body>
            </w:document>''',
        )
    fake_hub.route(LEARNLOG, lambda request, child: [{
        "id": 7,
        "title": "Synthetic title",
        "text": "Synthetic entry",
        "lastModifiedOn": "Synthetic time",
        "attachments": [{
            "fileId": 123,
            "fileName": "weekly.docx",
            "extension": "docx",
            "fileType": "Document",
            "downloadUrl": (
                "https://hub.infomentor.se/Resources/Resource/Download/123"
                "?api=IM2&moduleType=LearnLogAttachment&connectionId=7"
            ),
        }],
    }], method="GET")
    fake_hub.route(
        "/Resources/Resource/Download/123",
        lambda request, child: httpx.Response(200, content=content.getvalue()),
        method="GET",
    )

    result = call(
        McpApp(InfoMentorService(store)).build(), "get_learnlog", {"child_ids": ["first"]},
    )

    attachment = result["items"][0]["attachments"][0]
    assert attachment["status"] == "extracted"
    assert attachment["text"] == "Synthetic attachment text"
    request = fake_hub.requests("/Resources/Resource/Download/123")[0]
    assert dict(request.url.params) == {
        "api": "IM2", "moduleType": "LearnLogAttachment", "connectionId": "7",
    }


def test_get_learnlog_can_skip_attachment_download(fake_hub, store):
    fake_hub.route(LEARNLOG, lambda request, child: [{
        "id": 7,
        "attachments": [{
            "fileId": 123,
            "fileName": "weekly.pdf",
            "downloadUrl": (
                "/Resources/Resource/Download/123"
                "?api=IM2&moduleType=LearnLogAttachment&connectionId=7"
            ),
        }],
    }], method="GET")

    result = call(
        McpApp(InfoMentorService(store)).build(),
        "get_learnlog",
        {"child_ids": ["first"], "include_attachments": False},
    )

    attachment = result["items"][0]["attachments"][0]
    assert attachment["status"] == "available" and attachment["text"] is None
    assert not fake_hub.requests("/Resources/Resource/Download/123")


def test_get_learnlog_rejects_external_attachment_reference(fake_hub, store):
    fake_hub.route(LEARNLOG, lambda request, child: [{
        "id": 7,
        "attachments": [{
            "fileId": 123,
            "fileName": "weekly.pdf",
            "downloadUrl": (
                "https://evil.test/Resources/Resource/Download/123"
                "?api=IM2&moduleType=LearnLogAttachment&connectionId=7"
            ),
        }],
    }], method="GET")

    result = call(
        McpApp(InfoMentorService(store)).build(), "get_learnlog", {"child_ids": ["first"]},
    )

    attachment = result["items"][0]["attachments"][0]
    assert attachment["status"] == "invalid_reference"
    assert attachment["id"] is None
    assert all(
        request.url.host == "hub.infomentor.se"
        for request in fake_hub.httpx_mock.get_requests()
    )


def test_get_learnlog_rejects_bad_page_before_request(fake_hub, store):
    server = McpApp(InfoMentorService(store)).build()

    result = call(server, "get_learnlog", {"page_number": 0})

    assert result["error"]["code"] == "invalid_pagination"
    assert not fake_hub.httpx_mock.get_requests()


@pytest.mark.parametrize("response", [{"items": []}, [None], [{"title": "No ID"}]])
def test_get_learnlog_rejects_unexpected_response_shape(fake_hub, hub, response):
    fake_hub.route(LEARNLOG, lambda request, child: response, method="GET")

    with pytest.raises(UnexpectedInfoMentorResponse):
        LearnLog(hub).items(["first"])
