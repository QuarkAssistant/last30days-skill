"""Tests for linkedin.py - LinkedIn scoped web-search retrieval."""

import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / "skills" / "last30days" / "scripts"))

from lib import linkedin, normalize


def test_linkedin_query_adds_site_filter():
    query = linkedin._linkedin_query("OpenClaw")

    assert "OpenClaw" in query
    assert "site:linkedin.com/posts" in query
    assert "site:linkedin.com/company" in query


def test_linkedin_query_preserves_existing_site_filter():
    query = "OpenClaw site:linkedin.com/posts"

    assert linkedin._linkedin_query(query) == query


def test_linkedin_url_filter():
    assert linkedin._is_linkedin_url("https://www.linkedin.com/posts/example") is True
    assert linkedin._is_linkedin_url("https://linkedin.com/company/example") is True
    assert linkedin._is_linkedin_url("https://example.com/posts/linkedin") is False


@patch("lib.linkedin.http.request")
def test_brave_search_filters_to_linkedin(mock_request):
    mock_request.return_value = {
        "web": {
            "results": [
                {
                    "title": "OpenClaw on LinkedIn",
                    "url": "https://www.linkedin.com/posts/example_openclaw-activity-123",
                    "description": "A recent professional discussion.",
                    "page_age": "2026-04-20T00:00:00",
                },
                {
                    "title": "Not LinkedIn",
                    "url": "https://example.com/openclaw",
                    "description": "Should be ignored.",
                    "page_age": "2026-04-20T00:00:00",
                },
            ]
        }
    }

    items, artifact = linkedin.search_linkedin(
        "OpenClaw",
        ("2026-04-01", "2026-04-29"),
        {"BRAVE_API_KEY": "dummy"},
        backend="brave",
    )

    assert len(items) == 1
    assert items[0]["url"].startswith("https://www.linkedin.com/posts/")
    assert items[0]["metadata"]["linkedin_type"] == "post"
    assert artifact["resultCount"] == 1


def test_normalize_linkedin_item():
    raw = [{
        "id": "LI1",
        "title": "OpenClaw on LinkedIn",
        "url": "https://www.linkedin.com/posts/example_openclaw-activity-123",
        "source_domain": "www.linkedin.com",
        "snippet": "A recent professional discussion.",
        "date": "2026-04-20",
        "date_confidence": "med",
        "metadata": {"linkedin_type": "post"},
    }]

    items = normalize.normalize_source_items("linkedin", raw, "2026-04-01", "2026-04-29")

    assert len(items) == 1
    item = items[0]
    assert item.source == "linkedin"
    assert item.title == "OpenClaw on LinkedIn"
    assert item.container == "www.linkedin.com"
    assert item.metadata["linkedin_type"] == "post"


@patch("lib.linkedin.http.request")
def test_exa_search_adds_evergreen_profile_fallback(mock_request):
    mock_request.side_effect = [
        {
            "results": [
                {
                    "title": "Recent but noisy Google post",
                    "url": "https://www.linkedin.com/posts/google_recent-activity-123",
                    "text": "A recent Google post that mentions Amanda as a first name only.",
                    "publishedDate": "2026-04-20T00:00:00.000Z",
                }
            ]
        },
        {
            "results": [
                {
                    "title": "Amanda Dong - sustainability | procurement & supply chain - LinkedIn",
                    "url": "https://www.linkedin.com/in/amandamdong",
                    "text": "Program Manager, Net Zero Supplier Sustainability at Google.",
                }
            ]
        },
    ]

    items = linkedin._exa(
        '"Amanda Dong" Google (site:linkedin.com/posts OR site:linkedin.com/pulse OR site:linkedin.com/in OR site:linkedin.com/company)',
        ("2026-04-01", "2026-04-29"),
        "dummy",
        8,
    )

    assert len(items) == 2
    assert items[0]["url"] == "https://www.linkedin.com/in/amandamdong"
    assert items[0]["date"] is None
    assert items[0]["metadata"]["linkedin_type"] == "profile"
    assert "startPublishedDate" in mock_request.call_args_list[0].kwargs["json_data"]
    assert "startPublishedDate" not in mock_request.call_args_list[1].kwargs["json_data"]
    assert mock_request.call_args_list[1].kwargs["json_data"]["query"].endswith("site:linkedin.com/in")
