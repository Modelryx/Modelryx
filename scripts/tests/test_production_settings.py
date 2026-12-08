"""Production credential checks independent of database fixtures."""
import importlib.util
from pathlib import Path

import pytest
from pydantic import ValidationError

spec = importlib.util.spec_from_file_location(
    "production_config", Path(__file__).resolve().parents[2]
    / "server/src/server/modelryx/core/config.py",
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
Settings = module.Settings
VALID = {
    "jwt_secret": "JWT-a91Bc72De83Fg94Hi05Jk16Lm27No38P",
    "bootstrap_admin_password": "Admin-a91Bc72De83Fg94H",
    "internal_worker_key": "Worker-b82Cd73Ef64Gh95Ij06Kl17Mn28O",
}


@pytest.mark.parametrize(("field", "value"), [
    ("jwt_secret", "replace-with-at-least-32-random-characters"),
    ("jwt_secret", "x" * 40),
    ("jwt_secret", "short"),
    ("bootstrap_admin_password", "replace-with-secure-admin-password-32-chars"),
    ("bootstrap_admin_password", "admin"),
    ("bootstrap_admin_password", "abcdefgh"),
    ("internal_worker_key", "replace-with-a-long-random-worker-key"),
    ("internal_worker_key", None),
    ("internal_worker_key", "short"),
])
def test_production_rejects_unsafe_credentials(field, value):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, environment="production", **{**VALID, field: value})


def test_production_accepts_unique_credentials():
    assert Settings(_env_file=None, environment="production", **VALID).environment == "production"


def test_development_keeps_local_defaults():
    assert Settings(_env_file=None, environment="development").environment == "development"


def test_production_accepts_per_worker_keys_without_a_shared_key():
    dedicated = {
        **VALID,
        "internal_worker_key": None,
        "step_worker_key": "Step-c93De84Fg75Hi06Jk17Lm28No39Pq",
        "step_heartbeat_key": "Beat-d04Ef95Gh86Ij17Kl28Mn39Op40Qr",
    }
    assert Settings(_env_file=None, environment="production", **dedicated).step_worker_key


def test_production_rejects_one_key_reused_for_two_directions():
    key = "Step-c93De84Fg75Hi06Jk17Lm28No39Pq"
    with pytest.raises(ValidationError, match="different key"):
        Settings(
            _env_file=None,
            environment="production",
            **{**VALID, "step_worker_key": key, "step_heartbeat_key": key},
        )
