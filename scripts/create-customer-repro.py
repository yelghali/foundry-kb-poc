"""Reproduce the supplied index configuration using synthetic documents only."""

import json
import argparse

from azure.ai.projects import AIProjectClient
from azure.ai.projects.models import MCPTool, PromptAgentDefinition
from azure.identity import AzureCliCredential

from demo import Demo, INSTRUCTIONS, MODEL, ROOT, index_schema, validate_agent, validate_kb

INDEX = "seap-schema-repro"
SOURCE = "seap-schema-source"
KB = "seap-schema-kb"
AGENT = "seap-schema-agent"
CONNECTION = "seap-schema-mcp"
SUBSCRIPTION = "292e62e6-54a8-4c6a-b996-0c83f8cc29d0"


def customer_schema() -> dict:
    schema = index_schema("")
    schema["name"] = INDEX
    for field in schema["fields"]:
        field.update(stored=True, sortable=field["type"] == "Edm.Int32", facetable=False,
                     key=field["name"] == "id", synonymMaps=[])
        field.setdefault("searchable", False)
        field.setdefault("filterable", False)
        if field["name"] == "embedding":
            field.update(retrievable=True, vectorSearchProfile="vector-profile")
    schema["semantic"] = {"configurations": [{
        "name": "seap-semantic-config", "flightingOptIn": False,
        "rankingOrder": "BoostedRerankerScore",
        "prioritizedFields": {
            "titleField": {"fieldName": "title"},
            "prioritizedContentFields": [{"fieldName": n} for n in ("content", "embeddingText")],
            "prioritizedKeywordsFields": [
                {"fieldName": n} for n in ("documentName", "sectionNumber", "sourceType")
            ],
        },
    }]}
    schema["vectorSearch"] = {
        "algorithms": [{"name": "hnsw-config", "kind": "hnsw", "hnswParameters": {
            "metric": "cosine", "m": 4, "efConstruction": 400, "efSearch": 500,
        }}],
        "profiles": [{"name": "vector-profile", "algorithm": "hnsw-config"}],
        "vectorizers": [], "compressions": [],
    }
    return schema


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ada", action="store_true", help="Create a separate ada-002/vectorizer reproduction.")
    parser.add_argument("--resume", action="store_true", help="Explicitly resume this demo's partial reproduction.")
    args = parser.parse_args()
    global INDEX, SOURCE, KB, AGENT, CONNECTION
    embedding_model = "text-embedding-ada-002" if args.ada else "text-embedding-3-small"
    if args.ada:
        INDEX, SOURCE, KB, AGENT, CONNECTION = (
            "seap-ada-repro", "seap-ada-source", "seap-ada-kb", "seap-ada-agent", "seap-ada-mcp",
        )
    demo = Demo()
    demo.project.close()
    demo.credential.close()
    demo.credential = AzureCliCredential(subscription=SUBSCRIPTION, process_timeout=60)
    demo.project = AIProjectClient(
        endpoint=demo.env["AZURE_AI_PROJECT_ENDPOINT"], credential=demo.credential,
    )
    try:
        # Refuse to overwrite any existing index or unrelated configuration.
        existing = demo.search_call("GET", "indexes")
        if any(index["name"] == INDEX for index in existing["value"]) and not args.resume:
            raise RuntimeError(f"{INDEX} already exists; refusing to overwrite it")
        schema = customer_schema()
        if args.ada:
            schema["vectorSearch"]["profiles"][0]["vectorizer"] = "ada-vectorizer"
            schema["vectorSearch"]["vectorizers"] = [{
                "name": "ada-vectorizer", "kind": "azureOpenAI", "azureOpenAIParameters": {
                    "resourceUri": demo.openai, "deploymentId": embedding_model, "modelName": embedding_model,
                },
            }]
        demo.search_call("PUT", f"indexes/{INDEX}", schema)
        docs = json.loads((ROOT / "data" / "contracts.json").read_text(encoding="utf-8"))
        vectors = demo.request(
            "POST",
            f"{demo.openai}/openai/deployments/{embedding_model}/embeddings?api-version=2024-10-21",
            "https://cognitiveservices.azure.com/.default",
            {"input": [doc["content"] for doc in docs]},
        )
        embeddings = {item["index"]: item["embedding"] for item in vectors["data"]}
        for i, doc in enumerate(docs):
            doc.update({
                "@search.action": "upload", "parentId": doc["documentName"],
                "sourceType": "synthetic", "embeddingText": doc["content"],
                "sourceFile": f"https://example.org/synthetic/{doc['documentName']}.pdf",
                "embedding": embeddings[i],
            })
        indexed = demo.search_call("POST", f"indexes/{INDEX}/docs/index", {"value": docs})
        if not all(item["status"] for item in indexed["value"]):
            raise RuntimeError(f"Index upload failed: {indexed}")
        demo.search_call("PUT", f"knowledgesources/{SOURCE}", {
            "name": SOURCE, "kind": "searchIndex",
            "searchIndexParameters": {
                "searchIndexName": INDEX, "semanticConfigurationName": "seap-semantic-config",
                "sourceDataFields": [{"name": name} for name in (
                    "id", "content", "documentName", "sectionNumber", "sourcePageStart", "sourceFile",
                )],
            },
        })
        demo.search_call("PUT", f"knowledgebases/{KB}", {
            "name": KB, "knowledgeSources": [{"name": SOURCE}],
            "models": [{"kind": "azureOpenAI", "azureOpenAIParameters": {
                "resourceUri": demo.openai, "deploymentId": MODEL, "modelName": MODEL,
            }}],
            "retrievalReasoningEffort": {"kind": "low"},
            "outputMode": "answerSynthesis", "answerInstructions": INSTRUCTIONS,
        })
        url = f"{demo.search}/knowledgebases/{KB}/mcp?api-version={'2026-08-01-preview' if args.ada else '2025-11-01-preview'}"
        demo.request(
            "PUT",
            f"https://management.azure.com{demo.env['AZURE_AI_PROJECT_ID']}/connections/{CONNECTION}?api-version=2025-10-01-preview",
            "https://management.azure.com/.default",
            {"properties": {
                "category": "RemoteTool", "authType": "ProjectManagedIdentity",
                "target": url, "audience": "https://search.azure.com/",
                "isSharedToAll": True, "metadata": {"ApiType": "Azure"},
            }},
        )
        agent = demo.project.agents.create_version(
            agent_name=AGENT,
            definition=PromptAgentDefinition(model="gpt-5-mini" if args.ada else MODEL, instructions=INSTRUCTIONS, tools=[MCPTool(
                server_label="seap", server_url=url, project_connection_id=CONNECTION,
                require_approval="never", allowed_tools=["knowledge_base_retrieve"],
            )]),
        )
        demo.save(f"{INDEX}-created", {
            "index": schema, "agent": agent.as_dict(), "kb": KB, "source": SOURCE,
            "search_endpoint": demo.search, "project_endpoint": demo.env["AZURE_AI_PROJECT_ENDPOINT"],
        })
        results = {
            "kb-retrieve": demo.probe(f"{INDEX}-kb-retrieve", lambda: demo.search_call(
                "POST", f"knowledgebases/{KB}/retrieve",
                {"messages": [{"role": "user", "content": [{
                    "type": "text", "text": "Where are the mooring chains delivered?",
                }]}], "includeActivity": True},
            ), validate_kb),
            "agent": demo.probe(f"{INDEX}-agent-response",
                                lambda: demo.agent_response(AGENT), validate_agent),
        }
        demo.save(f"{INDEX}-summary", results)
        if not all(results.values()):
            raise RuntimeError(f"Reproduction tests failed: {results}")
        print(f"Created and verified index={INDEX}, KB={KB}, agent={AGENT}:{agent.version}")
    finally:
        demo.project.close()
        demo.credential.close()


if __name__ == "__main__":
    main()
