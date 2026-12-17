import pytest

from app.main import Settings, create_app
from sh_common.pytest_support import service_client


@pytest.fixture(scope="session")
async def client():
    async with service_client(create_app, Settings, "patient-service", "t_patient") as c:
        yield c
