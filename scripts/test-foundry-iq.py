"""Compare admin retrieval with Foundry tool execution; never modify RBAC."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
import uuid
from urllib.parse import urlsplit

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
    if payload.get("diagnostic_error"):
        return payload["diagnostic_error"]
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


def kb_arguments(listing: dict, query: str, name: str = "knowledge_base_retrieve") -> dict:
    tool = next((t for t in listing.get("result", {}).get("tools", []) if t["name"] == name), None)
    if tool is None:
        raise ValueError(f"MCP tool {name} not advertised")
    schema = tool.get("inputSchema", {})
    properties = schema.get("properties", {})
    for field in ("query_variants", "queries", "query"):
        prop = properties.get(field, {})
        if prop.get("type") == "array" and prop.get("items", {}).get("type") == "string":
            maximum = prop["items"].get("maxLength")
            if maximum is not None and len(query) > maximum:
                raise ValueError(f"{field} question exceeds advertised maxLength={maximum}; shorten it explicitly")
            arguments = {field: [query]}
            break
        if prop.get("type") == "string":
            arguments = {field: query}
            break
    else:
        raise ValueError(f"Unsupported KB input schema; inspect tools/list: {schema}")
    missing = set(schema.get("required", [])) - arguments.keys()
    if missing:
        raise ValueError(f"Additional required MCP arguments need explicit values: {sorted(missing)}")
    return arguments


def safe_tool(tool: dict) -> dict:
    """Keep routing information, never embedded headers or authorization."""
    keys = ("type", "server_label", "server_url", "project_connection_id",
            "allowed_tools", "require_approval", "azure_ai_search")
    return {key: tool[key] for key in keys if key in tool}


class Diagnostics:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.credential = AzureCliCredential(
            process_timeout=60, subscription=getattr(args, "subscription", None),
        )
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
        started = datetime.now(timezone.utc).isoformat()
        clock = time.monotonic()
        try:
            record = action()
            payload = record["payload"]
            error = tool_failure(payload)
            ok = 200 <= record["http_status"] < 300 and not error and "parse_error" not in payload
            record["ok"] = ok
            record["started_utc"] = started
            record["duration_ms"] = round((time.monotonic() - clock) * 1000)
            self.save(name, record)
            self.results[name] = ok
            print(f"{'PASS' if ok else 'FAIL'} {name}: HTTP {record['http_status']}", flush=True)
            if not ok:
                print(json.dumps(error or payload, ensure_ascii=True), flush=True)
            return payload if ok else None
        except (AzureError, APIError, requests.RequestException, ValueError) as exc:
            details = {
                "ok": False, "error": str(exc), "started_utc": started,
                "duration_ms": round((time.monotonic() - clock) * 1000),
            }
            if isinstance(exc, APIError):
                details["body"] = exc.body
                details["request_id"] = getattr(exc, "request_id", None)
                details["http_status"] = getattr(exc, "status_code", None)
            self.save(name, details)
            self.results[name] = False
            print(f"FAIL {name}: {exc}", flush=True)
            return None

    def retrieve(self, url: str) -> dict:
        scope = "https://search.azure.com/.default"
        record = self.http(url, scope, {
            "messages": [{"role": "user", "content": [{"type": "text", "text": self.args.query}]}],
            "includeActivity": True,
        })
        if record["http_status"] == 400 and "Messages input not supported" in json.dumps(record["payload"]):
            self.save(f"minimal-retrieve-original-{uuid.uuid4().hex[:8]}", record)
            print("KB requires intents input for minimal retrieval; retrying with semantic intent.", flush=True)
            return self.http(url, scope, {
                "intents": [{"type": "semantic", "search": self.args.query}],
                "includeActivity": True,
            })
        return record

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

    def portal(self) -> int:
        """Inspect saved UI agent versions without creating any diagnostic resources."""
        try:
            for number, name in enumerate(self.args.agent_name, 1):
                prefix = f"agent-{number}"
                try:
                    if self.args.agent_version:
                        version = self.project.agents.get_version(
                            agent_name=name, agent_version=self.args.agent_version,
                        )
                    else:
                        version = next(iter(self.project.agents.list_versions(
                            agent_name=name, limit=1, order="desc",
                        )))
                    definition = version.definition.as_dict()
                    tools = [safe_tool(tool) for tool in definition.get("tools", [])]
                    self.save(f"{prefix}-configuration", {
                        "name": name, "version": version.version,
                        "kind": definition.get("kind"), "model": definition.get("model"),
                        "tools": tools,
                        "note": "Saved version only; unsaved portal edits are not visible.",
                    })
                    self.results[f"{prefix}-configuration"] = True
                    for index, tool in enumerate(tools, 1):
                        label = f"{prefix}-tool-{index}"
                        connection_ids = []
                        if tool.get("project_connection_id"):
                            connection_ids.append(tool["project_connection_id"])
                        for item in tool.get("azure_ai_search", {}).get("indexes", []):
                            if item.get("project_connection_id"):
                                connection_ids.append(item["project_connection_id"])
                        connections = {}
                        for connection_id in connection_ids:
                            connection_name = connection_id.rstrip("/").split("/")[-1]
                            connection = self.project.connections.get(connection_name).as_dict()
                            connections[connection_id] = connection
                            self.save(f"{label}-connection-{connection_name}", {
                                key: connection[key] for key in
                                ("name", "id", "type", "target", "metadata") if key in connection
                            } | {"auth_type": connection.get("credentials", {}).get("type")})
                        if tool.get("type") == "mcp":
                            url = tool.get("server_url", "")
                            parts = urlsplit(url)
                            if "/indexes/" in parts.path:
                                self.results[f"{label}-endpoint"] = False
                                self.save(f"{label}-endpoint-error", {
                                    "error": "An index REST URL is not a KB MCP endpoint.", "url": url,
                                })
                            elif parts.hostname and parts.hostname.endswith(".search.windows.net"):
                                rpc = lambda method, params: {
                                    "jsonrpc": "2.0", "id": 1, "method": method, "params": params,
                                }
                                listing = self.probe(f"{label}-admin-mcp-list", lambda u=url: self.http(
                                    u, "https://search.azure.com/.default", rpc("tools/list", {}),
                                ))
                                if listing and any(
                                    t["name"] == "knowledge_base_retrieve"
                                    for t in listing.get("result", {}).get("tools", [])
                                ):
                                    arguments = kb_arguments(listing, self.args.query)
                                    self.probe(f"{label}-admin-mcp-call", lambda u=url: self.http(
                                        u, "https://search.azure.com/.default", rpc("tools/call", {
                                            "name": "knowledge_base_retrieve",
                                            "arguments": arguments,
                                        }),
                                    ))
                                if parts.path.endswith("/mcp"):
                                    self.probe(f"{label}-admin-retrieve", lambda u=url: self.retrieve(
                                        u.replace("/mcp?", "/retrieve?"),
                                    ))
                        for item in tool.get("azure_ai_search", {}).get("indexes", []):
                            connection = connections.get(item.get("project_connection_id"), {})
                            target = connection.get("target", "").rstrip("/")
                            if target:
                                self.probe(f"{label}-admin-index", lambda t=target, i=item: self.http(
                                    f"{t}/indexes/{i['index_name']}/docs/search?api-version={self.args.api_version}",
                                    "https://search.azure.com/.default",
                                    {"search": self.args.query, "top": 3},
                                ))
                    selected_version = version.version
                    def invoke() -> dict:
                        with self.project.get_openai_client(max_retries=0) as client:
                            raw = client.responses.with_raw_response.create(
                                input=self.args.query,
                                extra_body={"agent_reference": {
                                    "type": "agent_reference", "name": name, "version": selected_version,
                                }},
                                **({"tool_choice": "required"} if self.args.force_tool else {}),
                            )
                            payload = raw.http_response.json()
                            retrieval_called = any(
                                item.get("type") in ("mcp_call", "azure_ai_search_call")
                                for item in payload.get("output", [])
                            )
                            self.save(f"{attempt_prefix}-execution", {
                                "retrieval_called": retrieval_called,
                                "output_types": [item.get("type") for item in payload.get("output", [])],
                                "tool_calls": [
                                    {key: item[key] for key in ("type", "name", "arguments", "error", "status")
                                     if key in item}
                                    for item in payload.get("output", [])
                                    if item.get("type") in ("mcp_call", "azure_ai_search_call")
                                ],
                                "note": "No retrieval call means the query did not test retrieval.",
                            })
                            if not retrieval_called and not tool_failure(payload):
                                payload["diagnostic_error"] = (
                                    "Agent did not execute retrieval; this response does not test the tool. "
                                    "Use a retrieval-specific query or --force-tool as a separate experiment."
                                )
                            return {"http_status": raw.status_code,
                                    "request_id": raw.headers.get("x-request-id"),
                                    "payload": payload}
                    attempts = []
                    repeat = getattr(self.args, "repeat", 1)
                    for attempt in range(1, repeat + 1):
                        attempt_prefix = prefix if repeat == 1 else f"{prefix}-attempt-{attempt}"
                        self.probe(f"{attempt_prefix}-response", invoke)
                        attempts.append({
                            "attempt": attempt,
                            "passed": self.results[f"{attempt_prefix}-response"],
                            "evidence": f"{attempt_prefix}-response.json",
                        })
                        if attempt < repeat:
                            time.sleep(getattr(self.args, "interval", 0))
                    self.save(f"{prefix}-attempt-summary", {
                        "agent": name, "version": selected_version,
                        "force_tool": self.args.force_tool,
                        "sdk_max_retries": 0, "fresh_response_each_attempt": True,
                        "passed": sum(item["passed"] for item in attempts),
                        "failed": sum(not item["passed"] for item in attempts),
                        "attempts": attempts,
                    })
                except (AzureError, ValueError, StopIteration) as exc:
                    self.results[f"{prefix}-configuration"] = False
                    self.save(f"{prefix}-configuration-error", {"error": str(exc)})
                    print(f"FAIL {prefix} configuration: {exc}", flush=True)
            self.save("summary", self.results)
            print(f"Evidence: {self.directory.resolve()}")
            return 0 if self.results and all(self.results.values()) else 1
        finally:
            self.project.close()
            self.credential.close()

    def run(self) -> int:
        args = self.args
        if args.portal_agent:
            return self.portal()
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
        self.probe("admin-kb-retrieve", lambda: self.retrieve(
            f"{kb_url}/retrieve?api-version={version}",
        ))
        kb_listing = self.probe("admin-kb-mcp-list", lambda: self.http(
            f"{kb_url}/mcp?api-version={version}", "https://search.azure.com/.default",
            rpc("tools/list", {}),
        ))
        if kb_listing:
            self.probe("admin-kb-mcp", lambda: self.http(
                f"{kb_url}/mcp?api-version={version}", "https://search.azure.com/.default",
                rpc("tools/call", {
                    "name": "knowledge_base_retrieve", "arguments": kb_arguments(kb_listing, args.query),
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
                ("kb", kb_name, kb_arguments(listing, args.query, kb_name)),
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
    for name in ("project-endpoint", "query"):
        parser.add_argument(f"--{name}", required=True)
    for name in ("search-endpoint", "index", "knowledge-base", "search-connection", "kb-connection"):
        parser.add_argument(f"--{name}")
    parser.add_argument("--portal-agent", action="store_true",
                        help="Read and invoke saved portal agents; creates no toolbox or other resources.")
    parser.add_argument("--agent-version", help="Saved version shown in the portal; otherwise newest saved version.")
    parser.add_argument("--force-tool", action="store_true", help="Require a tool call (changes default UI behavior).")
    parser.add_argument("--repeat", type=int, default=1, help="Portal-agent attempts, 1-20; each is saved separately.")
    parser.add_argument("--interval", type=float, default=0, help="Seconds between portal-agent attempts, 0-60.")
    parser.add_argument("--subscription", help="Azure CLI subscription ID; does not change the default CLI account.")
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
    args = parser.parse_args()
    if not 1 <= args.repeat <= 20 or not 0 <= args.interval <= 60:
        parser.error("--repeat must be 1-20 and --interval must be 0-60")
    if not args.portal_agent and (args.repeat != 1 or args.interval != 0):
        parser.error("--repeat/--interval require --portal-agent")
    if args.portal_agent:
        if not args.agent_name:
            parser.error("--portal-agent requires --agent-name")
    elif not all((args.search_endpoint, args.index, args.knowledge_base,
                  args.search_connection, args.kb_connection)):
        parser.error("Without --portal-agent, supply Search endpoint, index, KB and both connections")
    return Diagnostics(args).run()


if __name__ == "__main__":
    sys.exit(main())
