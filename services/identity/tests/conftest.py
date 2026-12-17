import pytest

from app.main import Settings, create_app
from sh_common.pytest_support import service_client
from sh_common.testing import TEST_PRIVATE_PEM

DEMO_PATIENT_ID = "11111111-1111-4111-8111-111111111111"


@pytest.fixture(scope="session")
async def client():
    async with service_client(create_app, Settings, "identity-service", "t_identity",
                              JWT_SIGNING_KEY_PEM=TEST_PRIVATE_PEM,
                              SYSTEM_CLIENTS="agent-lab:s3cret-lab:lab_results;bad-entry",
                              SEED_DEMO_USERS="true", DEMO_PATIENT_ID=DEMO_PATIENT_ID,
                              DEMO_DOCTOR_STAFF_ID="DOC-001",
                              PUBLIC_BASE_URL="https://apim.example.test/identity") as c:
        yield c
