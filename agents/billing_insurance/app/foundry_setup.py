"""Create (or add a new version of) the Billing and Insurance agent in Azure AI Foundry Agent Service.

Usage (needs Azure login / managed identity; NOT run in CI or tests):
    FOUNDRY_PROJECT_ENDPOINT=https://<resource>.services.ai.azure.com/api/projects/<project> \\
    FOUNDRY_MODEL_DEPLOYMENT=gpt-4o-mini \\
    BILLING_MCP_URL=https://<mcp-servers-fqdn>/billing/mcp \\
    [BILLING_MCP_CONNECTION_ID=<project connection holding the MCP bearer token>] \\
    python -m app.foundry_setup

Prints the agent id (``<name>:<version>``) to put in FOUNDRY_AGENT_ID.
"""

from __future__ import annotations

import os

from app.agent import SYSTEM_FOUNDRY

AGENT_NAME = "billing-insurance"
BILLING_TOOLS = ["get_invoice", "get_charges", "precheck_claim"]  # same allow-list as the local agent


def main() -> str:
    from azure.ai.projects import AIProjectClient  # lazy: optional Azure dependency
    from azure.ai.projects.models import MCPTool, PromptAgentDefinition
    from azure.identity import DefaultAzureCredential

    mcp = MCPTool(server_label="billing", server_url=os.environ["BILLING_MCP_URL"], require_approval="never",
                  allowed_tools=BILLING_TOOLS,
                  project_connection_id=os.getenv("BILLING_MCP_CONNECTION_ID") or None)
    definition = PromptAgentDefinition(model=os.getenv("FOUNDRY_MODEL_DEPLOYMENT", "gpt-4o-mini"),
                                       instructions=SYSTEM_FOUNDRY, temperature=0.1, tools=[mcp])
    with AIProjectClient(endpoint=os.environ["FOUNDRY_PROJECT_ENDPOINT"],
                         credential=DefaultAzureCredential()) as project:
        agent = project.agents.create_version(agent_name=AGENT_NAME, definition=definition,
                                              description="Smart Hospital billing pre-check and bill explanation")
    agent_id = f"{agent.name}:{agent.version}"
    print(agent_id)
    return agent_id


if __name__ == "__main__":
    main()
