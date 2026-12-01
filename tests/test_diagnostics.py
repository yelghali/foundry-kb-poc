import importlib.util
from pathlib import Path
import unittest
from unittest.mock import MagicMock
from types import SimpleNamespace
import tempfile

spec = importlib.util.spec_from_file_location(
    "diagnostics", Path(__file__).resolve().parents[1] / "scripts" / "test-foundry-iq.py",
)
diagnostics = importlib.util.module_from_spec(spec)
spec.loader.exec_module(diagnostics)


class DiagnosticEvidenceTests(unittest.TestCase):
    def test_portal_mode_pins_saved_version_without_creating_resources(self):
        diag = diagnostics.Diagnostics.__new__(diagnostics.Diagnostics)
        diag.args = SimpleNamespace(
            agent_name=["ui-agent"], agent_version="18", query="retrieve contract",
            force_tool=False,
        )
        diag.project = MagicMock()
        diag.credential = MagicMock()
        diag.results = {}
        diag.project.agents.get_version.return_value = SimpleNamespace(
            version="18", definition=SimpleNamespace(as_dict=lambda: {
                "kind": "prompt", "model": "model", "tools": [],
            }),
        )
        client = diag.project.get_openai_client.return_value.__enter__.return_value
        raw = client.responses.with_raw_response.create.return_value
        raw.status_code = 200
        raw.headers = {}
        raw.http_response.json.return_value = {"status": "completed", "output": [
            {"type": "mcp_call", "output": '{"documents":[]}'},
        ]}
        with tempfile.TemporaryDirectory() as directory:
            diag.directory = Path(directory)
            self.assertEqual(diag.portal(), 0)
        kwargs = client.responses.with_raw_response.create.call_args.kwargs
        self.assertEqual(kwargs["extra_body"]["agent_reference"]["version"], "18")
        self.assertNotIn("tool_choice", kwargs)
        diag.project.toolboxes.create_version.assert_not_called()
        diag.project.agents.create_version.assert_not_called()

    def test_no_retrieval_diagnostic_is_not_success(self):
        self.assertEqual(diagnostics.tool_failure({
            "status": "completed", "diagnostic_error": "No retrieval",
        }), "No retrieval")

    def test_portal_tool_snapshot_excludes_secrets(self):
        tool = {"type": "mcp", "server_url": "https://search.search.windows.net/knowledgebases/kb/mcp",
                "headers": {"api-key": "secret"}, "authorization": "secret",
                "project_connection_id": "kb-connection"}
        snapshot = diagnostics.safe_tool(tool)
        self.assertNotIn("headers", snapshot)
        self.assertNotIn("authorization", snapshot)
        self.assertEqual(snapshot["project_connection_id"], "kb-connection")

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
