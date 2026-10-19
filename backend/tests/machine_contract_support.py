"""Test-only live response binding. Retain scope metadata/digests, never payloads or tokens."""

import hashlib
import re
import sys
from pathlib import Path

import pytest
from httpx import AsyncClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ci"))
from machine_contract import (  # noqa: E402 - test-only repository helper, never a product dependency
    INVENTORY,
    ContractError,
    load_contract,
    operation_for,
    validate_response,
)


def register_contract_token(config: pytest.Config, value: str, scopes: object) -> None:
    tokens = getattr(config, "_machine_contract_tokens", None)
    if tokens is None:
        tokens = config._machine_contract_tokens = {}
    # The issued plaintext already belongs to its fixture/response; retain only its digest here.
    tokens[hashlib.sha256(value.encode()).digest()] = frozenset(scopes)


@pytest.fixture(autouse=True)
def machine_response_guard(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    if request.node.get_closest_marker("integration") is None:
        return
    config = request.config
    doc = getattr(config, "_machine_contract_doc", None)
    if doc is None:
        doc = config._machine_contract_doc = load_contract()
        config._machine_contract_seen = set()
        config._machine_contract_missing_scopes = set()
    original = AsyncClient.send

    async def checked_send(client, outgoing, *args, **kwargs):
        response = await original(client, outgoing, *args, **kwargs)
        path = outgoing.url.path
        if (
            outgoing.method == "POST"
            and re.fullmatch(r"/api/v1/users/[^/]+/tokens", path)
            and response.status_code == 201
        ):
            issued = response.json()["data"]
            register_contract_token(config, issued["token"], issued["scopes"])
        authorization = outgoing.headers.get("authorization", "").split(" ", 1)
        if len(authorization) != 2 or authorization[0].lower() != "bearer":
            return response
        credential = authorization[1]
        if not credential.startswith("apt1."):
            return response
        operation = operation_for(doc, outgoing.method, path)
        if operation is None:
            return response
        try:
            validate_response(
                doc, operation, response.status_code, response.headers, response.json()
            )
        except (ContractError, ValueError) as error:
            # Only static operation name, HTTP status and fixed rule code are diagnostic output.
            rule = str(error) if isinstance(error, ContractError) else "invalid JSON response"
            terminal = config.pluginmanager.get_plugin("terminalreporter")
            if terminal:
                terminal.write_line(
                    f"Machine contract mismatch: {operation['operationId']} "
                    f"HTTP {response.status_code}; {rule}"
                )
            pytest.fail(
                "Machine contract response mismatch; sensitive values suppressed", pytrace=False
            )
        config._machine_contract_seen.add((operation["operationId"], response.status_code))
        if response.status_code == 403:
            scopes = getattr(config, "_machine_contract_tokens", {}).get(
                hashlib.sha256(credential.encode()).digest()
            )
            if scopes is not None:
                missing = set(operation["x-required-scopes"]) - scopes
                if len(missing) == 1:
                    config._machine_contract_missing_scopes.update(missing)
        return response

    monkeypatch.setattr(AsyncClient, "send", checked_send)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if not session.config.getoption("--require-services") or exitstatus:
        return
    config = session.config
    doc = getattr(config, "_machine_contract_doc", None)
    seen = getattr(config, "_machine_contract_seen", set())
    ids = (
        {op["operationId"] for methods in doc["paths"].values() for op in methods.values()}
        if doc
        else set()
    )
    successful = {name for name, status in seen if 200 <= status < 300}
    forbidden = {name for name, status in seen if status == 403}
    scopes = {scope for required in INVENTORY.values() for scope in required}
    missing = getattr(config, "_machine_contract_missing_scopes", set())
    terminal = config.pluginmanager.get_plugin("terminalreporter")
    passed = len(ids) == 21 and ids <= successful and ids <= forbidden and scopes <= missing
    if terminal:
        terminal.write_line(
            f"Machine contract live coverage: success={len(ids & successful)}/21 "
            f"forbidden={len(ids & forbidden)}/21 single-missing-scope={len(scopes & missing)}/13"
        )
        if not passed:
            terminal.write_line(
                "Machine contract incomplete operations: "
                + ",".join(sorted(ids - successful | ids - forbidden))
            )
            terminal.write_line(
                "Machine contract incomplete scopes: " + ",".join(sorted(scopes - missing))
            )
    if not passed:
        session.exitstatus = 1
    getattr(config, "_machine_contract_tokens", {}).clear()
