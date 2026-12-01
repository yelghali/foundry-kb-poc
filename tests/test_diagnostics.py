import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location(
    "diagnostics", Path(__file__).resolve().parents[1] / "scripts" / "test-foundry-iq.py",
)
diagnostics = importlib.util.module_from_spec(spec)
spec.loader.exec_module(diagnostics)


class DiagnosticEvidenceTests(unittest.TestCase):
    def test_kb_tool_name_uses_discovery_not_assumed_separator(self):
        names = diagnostics.retrieval_tool_names({"result": {"tools": [
            {"name": "azure_ai_search"}, {"name": "kb___knowledge_base_retrieve"},
        ]}})
        self.assertEqual(names, ("azure_ai_search", "kb___knowledge_base_retrieve"))

    def test_sse_notifications_do_not_hide_rpc_error(self):
        stream = (
            'event: message\r\ndata: {"jsonrpc":"2.0","method":"notifications/progress"}\r\n\r\n'
            'event: message\r\ndata: {"id":1,\r\ndata: "error":{"code":-32602,"message":"Access denied"}}\r\n\r\n'
        )
        payload = diagnostics.parse_payload(stream, "text/event-stream; charset=utf-8")
        self.assertEqual(diagnostics.tool_failure(payload)["message"], "Access denied")

    def test_rpc_success_containing_tool_failure_is_failure(self):
        payload = {"result": {"isError": True, "content": [{"text": "Forbidden"}]}}
        self.assertEqual(diagnostics.tool_failure(payload), payload["result"])

    def test_kb_activity_error_is_not_success(self):
        payload = {"response": [{}], "activity": [{"error": {"code": "QuotaExceeded"}}]}
        self.assertEqual(diagnostics.tool_failure(payload), payload["activity"][0])

    def test_multiple_sse_responses_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "received 2"):
            diagnostics.parse_payload(
                'data: {"id":1,"result":{}}\n\ndata: {"id":1,"result":{}}\n\n',
                "text/event-stream",
            )


if __name__ == "__main__":
    unittest.main()
