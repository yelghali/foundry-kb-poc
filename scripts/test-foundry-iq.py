"""Compare admin retrieval with Foundry tool execution; never modify RBAC."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import uuid

import requests
from azure.ai.projects import AIProjectClient
from azure.ai.projects.models import (
    AISearchIndexResource,
    AzureAISearchToolboxTool,
    AzureAISearchToolResource,
    MCPToolboxTool,
)
from azure.core.exceptions import AzureError
from azure.identity import AzureCliCredential, get_bearer_token_provider
from openai import APIError


def parse_payload(text: str, content_type: str, rpc_id: int = 1) -> dict:
    if "text/event-stream" not in content_type.lower():
        return json.loads(text)
    responses = []
    for event in text.replace("\r\n", "\n").split("\n\n"):
        data = "\n".join(line[5:].lstrip() for line in event.splitlines() if line.startswith("data:"))
        if data and data != "[DONE]":
            payload = json.loads(data)
            if payload.get("id") == rpc_id:
                responses.append(payload)
    if len(responses) != 1:
        raise ValueError(f"Expected one JSON-RPC response for id {rpc_id}, received {len(responses)}")
    return responses[0]


def tool_failure(payload: dict) -> object:
    if payload.get("error"):
        return payload["error"]
    result = payload.get("result", {})
    if result.get("isError"):
        return result
    for activity in payload.get("activity", []):
        if activity.get("error"):
            return activity
    for item in payload.get("output", []):
        if item.get("error") or item.get("status") == "failed":
            return item
        if item.get("type") == "mcp_call" and item.get("output"):
            output = json.loads(item["output"])
            if isinstance(output, dict) and (output.get("error") or output.get("isError")):
                return output
    if payload.get("status") in ("failed", "incomplete", "cancelled"):
        return {"status": payload["status"], "details": payload.get("incomplete_details")}
    return None


def retrieval_tool_names(payload: dict) -> tuple[str, str]:
    tools = payload.get("result", {}).get("tools", [])
    native = [tool["name"] for tool in tools if tool["name"] == "azure_ai_search"]
    kb = [tool["name"] for tool in tools if tool["name"].endswith("knowledge_base_retrieve")]
    if len(native) != 1 or len(kb) != 1:
        raise ValueError(f"Expected one native Search tool and one KB tool, advertised: {[t['name'] for t in tools]}")
    return native[0], kb[0]


class Diagnostics:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.credential = AzureCliCredential(process_timeout=60)
        self.project = AIProjectClient(endpoint=args.project_endpoint, credential=self.credential)
        self.tokens = {
            scope: get_bearer_token_provider(self.credential, scope)
            for scope in ("https://search.azure.com/.default", "https://ai.azure.com/.default")
        }
        self.directory = Path(args.output_dir)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.results = {}

    def save(self, name: str, value: object) -> None:
        (self.directory / f"{name}.json").write_text(
            json.dumps(value, indent=2, ensure_ascii=True), encoding="utf-8",
        )

    def http(self, url: str, scope: str, body: dict) -> dict:
        client_id = str(uuid.uuid4())
        response = requests.post(
            url, json=body, timeout=(15, 180),
            headers={
                "Authorization": f"Bearer {self.tokens[scope]()}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream" if "/mcp?" in url else "application/json",
                "x-ms-client-request-id": client_id,
            },
        )
        try:
            payload = parse_payload(response.text, response.headers.get("Content-Type", ""))
        except ValueError as exc:
            payload = {"parse_error": str(exc), "raw_body": response.text}
        return {
            "http_status": response.status_code,
            "client_request_id": client_id,
            "service_request_ids": {
                key: value for key, value in response.headers.items()
                if key.lower() in ("x-ms-request-id", "apim-request-id", "request-id")
            },
            "payload": payload,
        }

    def probe(self, name: str, action) -> dict | None:
        try:
            record = action()
            payload = record["payload"]
            error = tool_failure(payload)
            ok = 200 <= record["http_status"] < 300 and not error and "parse_error" not in payload
            record["ok"] = ok
            self.save(name, record)
            self.results[name] = ok
            print(f"{'PASS' if ok else 'FAIL'} {name}: HTTP {record['http_status']}", flush=True)
            if not ok:
                print(json.dumps(error or payload, ensure_ascii=True), flush=True)
            return payload if ok else None
        except (AzureError, APIError, requests.RequestException, ValueError) as exc:
            details = {"ok": False, "error": str(exc)}
            if isinstance(exc, APIError):
                details["body"] = exc.body
                details["request_id"] = getattr(exc, "request_id", None)
            self.save(name, details)
            self.results[name] = False
            print(f"FAIL {name}: {exc}", flush=True)
            return None

    def agent(self, name: str) -> dict:
        with self.project.get_openai_client(agent_name=name) as client:
            raw = client.responses.with_raw_response.create(
                input=self.args.query, tool_choice="required",
            )
            payload = raw.http_response.json()
            if not any(item["type"] in ("mcp_call", "azure_ai_search_call")
                       for item in payload.get("output", [])):
                raise ValueError("Agent returned without executing a retrieval tool")
            return {"http_status": raw.status_code, "payload": payload}

    def run(self) -> int:
        args = self.args
        search = args.search_endpoint.rstrip("/")
        version = args.api_version
        kb_url = f"{search}/knowledgebases/{args.knowledge_base}"
        rpc = lambda method, params: {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        self.save("configuration", {
            **vars(args), "utc": datetime.now(timezone.utc).isoformat(),
            "warning": "Admin-token success does not establish project managed-identity permissions.",
        })
        self.probe("admin-index", lambda: self.http(
            f"{search}/indexes/{args.index}/docs/search?api-version={version}",
            "https://search.azure.com/.default", {"search": args.query, "top": 3},
        ))
        self.probe("admin-kb-retrieve", lambda: self.http(
            f"{kb_url}/retrieve?api-version={version}", "https://search.azure.com/.default",
            {"messages": [{"role": "user", "content": [{"type": "text", "text": args.query}]}],
             "includeActivity": True},
        ))
        self.probe("admin-kb-mcp", lambda: self.http(
            f"{kb_url}/mcp?api-version={version}", "https://search.azure.com/.default",
            rpc("tools/call", {
                "name": "knowledge_base_retrieve", "arguments": {"queries": [args.query]},
            }),
        ))
        for index, name in enumerate(args.agent_name):
            self.probe(f"agent-{index + 1}", lambda n=name: self.agent(n))

        toolbox_name = f"iq-diagnostic-{uuid.uuid4().hex[:12]}"
        created = False
        try:
            toolbox = self.project.toolboxes.create_version(
                name=toolbox_name,
                tools=[
                    AzureAISearchToolboxTool(azure_ai_search=AzureAISearchToolResource(indexes=[
                        AISearchIndexResource(
                            project_connection_id=args.search_connection,
                            index_name=args.index, query_type=args.query_type, top_k=3,
                        ),
                    ])),
                    MCPToolboxTool(
                        server_label="kb", server_url=f"{kb_url}/mcp?api-version={version}",
                        project_connection_id=args.kb_connection,
                        allowed_tools=["knowledge_base_retrieve"], require_approval="never",
                    ),
                ],
            )
            created = True
            endpoint = (
                f"{args.project_endpoint.rstrip('/')}/toolboxes/{toolbox.name}"
                f"/versions/{toolbox.version}/mcp?api-version=v1"
            )
            self.save("toolbox", {"name": toolbox.name, "version": toolbox.version, "endpoint": endpoint})
            scope = "https://ai.azure.com/.default"
            listing = self.probe("foundry-tools-list", lambda: self.http(endpoint, scope, rpc("tools/list", {})))
            if listing is None:
                raise ValueError("Tool discovery failed; see foundry-tools-list evidence")
            native_name, kb_name = retrieval_tool_names(listing)
            for label, tool, arguments in (
                ("index", native_name, {"query": args.query}),
                ("kb", kb_name, {"queries": [args.query]}),
            ):
                self.probe(f"foundry-{label}-call", lambda t=tool, a=arguments: self.http(
                    endpoint, scope, rpc("tools/call", {"name": t, "arguments": a}),
                ))
        except (AzureError, ValueError) as exc:
            self.results["toolbox-setup"] = False
            self.save("toolbox-setup-error", {"error": str(exc)})
            print(f"FAIL toolbox setup: {exc}", flush=True)
        finally:
            if created and not args.keep_toolbox:
                try:
                    self.project.toolboxes.delete(name=toolbox_name)
                except AzureError as exc:
                    self.results["toolbox-cleanup"] = False
                    self.save("toolbox-cleanup-error", {"name": toolbox_name, "error": str(exc)})
                    print(f"FAIL cleanup of {toolbox_name}: {exc}", flush=True)
            self.save("summary", self.results)
            self.project.close()
            self.credential.close()
        print(f"Evidence: {self.directory.resolve()}")
        return 0 if all(self.results.values()) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("project-endpoint", "search-endpoint", "index", "knowledge-base",
                 "search-connection", "kb-connection", "query"):
        parser.add_argument(f"--{name}", required=True)
    parser.add_argument("--api-version", default="2025-11-01-preview")
    parser.add_argument("--query-type", default="simple", choices=[
        "simple", "semantic", "vector", "vector_simple_hybrid", "vector_semantic_hybrid",
    ])
    parser.add_argument("--agent-name", action="append", default=[])
    parser.add_argument("--keep-toolbox", action="store_true")
    parser.add_argument("--output-dir", default=str(
        Path(__file__).resolve().parents[1] / "artifacts"
        / f"diagnostics-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:6]}"
    ))
    return Diagnostics(parser.parse_args()).run()


if __name__ == "__main__":
    sys.exit(main())
