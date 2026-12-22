from pathlib import Path
import sys
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import app as elixire_app
import web_server


def test_normalize_lang_code():
    assert elixire_app.normalize_lang_code("hi") == "Hindi"
    assert elixire_app.normalize_lang_code("EN") == "English"
    assert elixire_app.normalize_lang_code("mr") == "Marathi"


def test_format_llm_output_escapes_html_and_formats_steps():
    raw = "<think>internal</think>1. Open **Billing** <script>alert(1)</script>\n2. Save invoice"
    html = elixire_app.format_llm_output(raw)
    assert "<think>" not in html
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "<strong>Billing</strong>" in html
    assert "<ol" in html and "<li>Open <strong>Billing</strong>" in html


def test_health_and_chat_validation():
    client = web_server.app.test_client()
    assert client.get("/health").status_code == 200
    res = client.post("/chat", json={"message": "   "})
    assert res.status_code == 400


def test_chat_endpoint_with_mocked_pipeline():
    client = web_server.app.test_client()
    with (
        patch.object(
            web_server,
            "preprocess_user_query",
            return_value={"user_query_eng": "How to add stock?", "user_original_query_lang": "en"},
        ),
        patch.object(web_server, "get_relevant_chunks", return_value=["Go to Inventory -> Add Stock."]),
        patch.object(web_server, "generate_response", return_value="1. Go to Inventory\n2. Click Add Stock"),
        patch.object(web_server, "postprocess_answer", return_value="1. Go to Inventory\n2. Click Add Stock"),
    ):
        res = client.post("/chat", json={"message": "How to add stock?"})

    assert res.status_code == 200
    body = res.json
    assert body["success"] is True
    assert body["original_language"] == "en"
    assert "<ol" in body["answer"]
