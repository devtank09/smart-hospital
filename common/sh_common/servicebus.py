"""Service Bus client factory: connection string (local emulator) or managed identity (Azure)."""

from __future__ import annotations

from azure.servicebus.aio import ServiceBusClient

from sh_common.config import ServiceSettings


def make_client(settings: ServiceSettings) -> ServiceBusClient:
    if settings.servicebus_connection_string:
        return ServiceBusClient.from_connection_string(settings.servicebus_connection_string)
    from azure.identity.aio import DefaultAzureCredential

    ns = settings.servicebus_namespace
    if not ns.endswith(".servicebus.windows.net"):
        ns = f"{ns}.servicebus.windows.net"
    return ServiceBusClient(fully_qualified_namespace=ns, credential=DefaultAzureCredential())
