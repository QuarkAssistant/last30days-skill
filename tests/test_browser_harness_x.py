"""Tests for browser_harness_x fallback."""

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).parent.parent / "skills" / "last30days" / "scripts"))

from lib import browser_harness_x, pipeline, schema


def test_parse_browser_harness_search_result():
    result = {
        "items": [
            {
                "text": "Amanda Dong at Google shared a sustainability update\nReply\nLike",
                "url": "https://x.com/example/status/12345",
                "datetime": "2026-04-20T12:00:00.000Z",
            }
        ]
    }

    with patch("lib.browser_harness_x.is_available", return_value=True), patch("subprocess.run") as run:
        run.return_value = subprocess.CompletedProcess(
            ["browser-harness"],
            0,
            stdout=json.dumps(result),
            stderr="",
        )
        response = browser_harness_x.search_x("Amanda Dong Google", "2026-04-01", "2026-04-29")

    items = browser_harness_x.parse_x_response(response, topic="Amanda Dong Google")

    assert len(items) == 1
    assert items[0]["id"] == "BHX12345"
    assert items[0]["author_handle"] == "example"
    assert items[0]["date"] == "2026-04-20"
    assert items[0]["url"] == "https://x.com/example/status/12345"
    assert "browser-harness" in items[0]["why_relevant"]


def test_xurl_error_falls_back_to_browser_harness():
    runtime = schema.ProviderRuntime(
        reasoning_provider="local",
        planner_model="local",
        rerank_model="local",
        x_search_backend="xurl",
    )
    subquery = schema.SubQuery(
        label="x",
        search_query="Amanda Dong Google",
        ranking_query="What is Amanda Dong sharing on X?",
        sources=["x"],
    )

    with patch("lib.pipeline.xurl_x.search_x", return_value={"error": "401 Unauthorized"}), \
         patch("lib.pipeline.xurl_x.parse_x_response", return_value=[]), \
         patch("lib.pipeline.browser_harness_x.is_available", return_value=True), \
         patch("lib.pipeline.browser_harness_x.search_x", return_value={"items": [{"id": "BHX1", "text": "hit", "url": "https://x.com/a/status/1"}], "url": "https://x.com/search?q=Amanda"}), \
         patch("lib.pipeline.browser_harness_x.parse_x_response", return_value=[{"id": "BHX1", "text": "hit", "url": "https://x.com/a/status/1"}]):
        items, artifact = pipeline._retrieve_stream(
            topic="Amanda Dong Google",
            subquery=subquery,
            source="x",
            config={},
            depth="quick",
            date_range=("2026-04-01", "2026-04-29"),
            runtime=runtime,
            mock=False,
        )

    assert items == [{"id": "BHX1", "text": "hit", "url": "https://x.com/a/status/1"}]
    assert artifact["backend"] == "browser-harness"
    assert artifact["resultCount"] == 1
