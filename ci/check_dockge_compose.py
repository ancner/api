"""Check the actual Compose-resolved mount boundaries without starting production services."""

import json
import sys

config = json.load(sys.stdin)
services = config["services"]
assert config["name"] == "api"
assert services["postgres"]["environment"]["POSTGRES_USER"] == "api_bootstrap"
assert services["postgres"]["healthcheck"]["test"] == [
    "CMD",
    "pg_isready",
    "-h",
    "127.0.0.1",
    "-U",
    "api_bootstrap",
    "-d",
    "bundle",
]
for name in ("backend", "verify", "ops"):
    service = services[name]
    assert service["environment"] == {"API_ENVIRONMENT": "production"}
    assert service["user"] == "10001:10001"
    assert not service.get("ports")
    mounts = {item["target"]: item for item in service["volumes"]}
    expected = {"/run/bundle", "/opt/dockge/run.py", "/opt/bundle/runtime.py"}
    if name == "ops":
        expected.add("/run/migration")
    assert set(mounts) == expected
    assert all(item["read_only"] for item in mounts.values())
    assert not any("postgres" in item["source"] for item in mounts.values())
    assert mounts["/run/bundle"]["source"] == "/A/stack/api/data/config/app"
assert services["ops"]["profiles"] == ["ops"]
assert services["backend"]["depends_on"]["verify"]["condition"] == "service_completed_successfully"
for name in ("postgres", "redis"):
    assert not services[name].get("ports")
    assert set(services[name]["networks"]) == {"data"}
    assert all(
        item["source"].startswith("/A/stack/api/data/") for item in services[name]["volumes"]
    )
assert config["networks"]["data"]["internal"] is True
assert all(service["pull_policy"] == "never" for service in services.values())
print(
    "Dockge resolved production Compose: management/migration mounts isolated; "
    "internal ports and bind paths passed."
)
