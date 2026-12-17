"""Agent-layer core (docs/05-agents-spec.md). Contract modules:

- models.py     AgentRequest / AgentResponse / Citation / ApprovalRequest (wire format between orchestrator and agents)
- base.py       BaseAgent: telemetry, guardrails, tool allow-list, audit; subclasses implement ``handle``
- llm.py        LLM access (Azure OpenAI via managed identity / key-less) + token metrics; FakeLLM for tests
- tools.py      ToolClient protocol + McpToolClient (calls MCP servers forwarding the user JWT); FakeToolClient
- retrieval.py  Retriever protocol + AzureSearchRetriever; FakeRetriever
- a2a.py        create_agent_app(agent) (A2A agent card + JSON-RPC message/send) and A2AClient
"""
