import os
import shutil
import tempfile
from pathlib import Path

import pytest

# La app lee DATA_DIR y AUTH_PIN al importarse: se fijan antes.
_TMP = Path(tempfile.mkdtemp(prefix="facturas-tests-"))
os.environ["DATA_DIR"] = str(_TMP)
os.environ["AUTH_PIN"] = "1234"
os.environ["SESSION_SECRET"] = "test-secret"
os.environ.pop("HA_WEBHOOK_URL", None)
os.environ.pop("FEEDBACK_VIGILANTE_TOKEN", None)

from fastapi.testclient import TestClient  # noqa: E402

from app import main  # noqa: E402


@pytest.fixture(autouse=True)
def limpio():
    shutil.rmtree(main.FEEDBACK_DIR, ignore_errors=True)
    main.FEEDBACK_DIR.mkdir(parents=True, exist_ok=True)
    yield


@pytest.fixture
def client():
    # La cookie de sesión es https_only: el cliente tiene que hablar https.
    return TestClient(main.app, base_url="https://testserver")
