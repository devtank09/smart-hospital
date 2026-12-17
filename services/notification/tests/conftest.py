import pytest

from app.main import Settings, create_app
from sh_common.pytest_support import service_client


@pytest.fixture(scope="session")
async def client():
    async with service_client(create_app, Settings, "notification-service", "t_notification",
                              SENDER_ENABLED="false", MOCK_PROVIDER_FAILURE_RATE="0") as c:
        yield c
