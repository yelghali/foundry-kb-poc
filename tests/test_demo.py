import importlib.util
import json
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location(
    "demo", Path(__file__).resolve().parents[1] / "scripts" / "demo.py",
)
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)


class RetrievalValidationTests(unittest.TestCase):
    def test_completed_response_with_tool_error_is_rejected(self):
        response = {
            "status": "completed", "output": [
                {"type": "mcp_call", "error": {"code": "unauthorized"}},
                {"type": "message", "content": [{"text": "Brazil", "annotations": [{"id": 1}]}]},
            ],
        }
        with self.assertRaisesRegex(AssertionError, "Tool error"):
            demo.validate_agent(response)

    def test_ungrounded_response_is_rejected(self):
        with self.assertRaisesRegex(AssertionError, "No tool execution"):
            demo.validate_agent({"status": "completed", "output": [
                {"type": "message", "content": [{"text": "Brazil"}]},
            ]})

    def test_kb_activity_error_is_rejected(self):
        with self.assertRaisesRegex(AssertionError, "activity"):
            demo.validate_kb({
                "response": [{"text": "Brazil"}], "references": [{"id": 1}],
                "activity": [{"error": {"code": "Forbidden"}}],
            })

    def test_json_rpc_error_is_rejected(self):
        with self.assertRaisesRegex(AssertionError, "JSON-RPC error"):
            demo.validate_tools({"error": {"code": -32602, "message": "Invalid params"}})

    def test_mcp_tool_error_inside_successful_rpc_is_rejected(self):
        with self.assertRaisesRegex(AssertionError, "MCP tool execution error"):
            demo.validate_mcp_call({
                "result": {"isError": True, "content": [{"text": "Forbidden"}]},
            })

    def test_native_citation_must_link_to_retrieved_url(self):
        url = "https://example.org/real-source"
        response = {
            "status": "completed", "output": [
                {"type": "azure_ai_search_call", "arguments": "{}"},
                {"type": "azure_ai_search_call_output", "output": json.dumps({
                    "documents": [{"content": "Brazil port, section 2.3.3"}],
                    "additionalProperties": {"get_urls": [url]},
                })},
                {"type": "message", "content": [{
                    "text": f"Brazil port, section 2.3.3 [Exhibit]({url})", "annotations": [],
                }]},
            ],
        }
        demo.validate_agent(response)
        response["output"][-1]["content"][0]["text"] = (
            "Brazil port, section 2.3.3 [Exhibit](https://example.org/invented)"
        )
        with self.assertRaisesRegex(AssertionError, "No source annotations or links"):
            demo.validate_agent(response)

    def test_text_reference_must_match_retrieved_page(self):
        response = {
            "status": "completed", "output": [
                {"type": "azure_ai_search_call"},
                {"type": "azure_ai_search_call_output", "output": json.dumps({
                    "documents": [{
                        "content": "Document: Exhibit-I-DEMO; section: 2.3.3; page: 12. Brazil port.",
                    }],
                })},
                {"type": "message", "content": [{
                    "text": "Brazil port (Exhibit-I-DEMO, 2.3.3, p.12).", "annotations": [],
                }]},
            ],
        }
        demo.validate_agent(response)
        response["output"][-1]["content"][0]["text"] = "Brazil port (Exhibit-I-DEMO, 2.3.3, p.99)."
        with self.assertRaisesRegex(AssertionError, "exact document/section/page"):
            demo.validate_agent(response)

    def test_discovery_without_execution_is_not_grounding(self):
        with self.assertRaisesRegex(AssertionError, "No tool execution"):
            demo.validate_agent({
                "status": "completed", "output": [
                    {"type": "mcp_list_tools", "tools": [{"name": "knowledge_base_retrieve"}]},
                    {"type": "message", "content": [{
                        "text": "Brazil, 2.3.3", "annotations": [{"type": "url_citation"}],
                    }]},
                ],
            })


if __name__ == "__main__":
    unittest.main()
