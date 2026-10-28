"""ADR-028 offline checks only; no application imports, connections or full OAS certification."""

import ast
import hashlib
import json
import math
import re
from datetime import datetime
from pathlib import Path
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "docs/contracts/machine-api-v1.openapi.json"
SOURCE = ROOT / "backend/src/api_platform"
# Independently reviewed operation/scope inventory, not derived from the artifact being checked.
INVENTORY = {
    ("get", "/me"): ("profile.read",),
    ("get", "/data-types"): ("data.type.read",),
    ("get", "/data-types/{type_id}"): ("data.type.read",),
    ("post", "/data-records"): ("data.submit",),
    ("get", "/data-records"): ("data.read",),
    ("get", "/data-records/{record_id}"): ("data.read",),
    ("get", "/data-records/{record_id}/payload"): ("data.payload.read",),
    ("get", "/data-statistics/records"): ("data.read",),
    ("post", "/data-claims"): ("data.claim",),
    ("get", "/data-claims"): ("data.claim.read",),
    ("get", "/data-claims/{claim_id}"): ("data.claim.read",),
    ("get", "/data-claims/{claim_id}/payload"): ("data.claim.payload.read",),
    ("get", "/data-statistics/claims"): ("data.claim.read",),
    ("post", "/device-heartbeats"): ("device.heartbeat",),
    ("get", "/device-tasks"): ("task.read",),
    ("get", "/device-tasks/{task_id}"): ("task.read",),
    ("get", "/device-tasks/{task_id}/payload"): ("task.read", "task.payload.read"),
    ("post", "/device-task-pulls"): ("task.read", "task.pull"),
    ("get", "/device-task-pulls/{pull_id}"): ("task.read",),
    ("post", "/device-tasks/{task_id}/starts"): ("task.read", "task.execute"),
    ("post", "/device-tasks/{task_id}/reports"): ("task.read", "task.execute"),
}
OPERATION_IDS = {
    ("get", "/me"): "readMachineProfile",
    ("get", "/data-types"): "listDataTypes",
    ("get", "/data-types/{type_id}"): "readDataType",
    ("post", "/data-records"): "submitDataRecord",
    ("get", "/data-records"): "listOwnDataRecords",
    ("get", "/data-records/{record_id}"): "readOwnDataRecord",
    ("get", "/data-records/{record_id}/payload"): "readOwnDataRecordPayload",
    ("get", "/data-statistics/records"): "readOwnRecordsStatistics",
    ("post", "/data-claims"): "claimDataRecord",
    ("get", "/data-claims"): "listOwnDataClaims",
    ("get", "/data-claims/{claim_id}"): "readOwnDataClaim",
    ("get", "/data-claims/{claim_id}/payload"): "readOwnDataClaimPayload",
    ("get", "/data-statistics/claims"): "readOwnClaimsStatistics",
    ("post", "/device-heartbeats"): "sendDeviceHeartbeat",
    ("get", "/device-tasks"): "listOwnDeviceTasks",
    ("get", "/device-tasks/{task_id}"): "readOwnDeviceTask",
    ("get", "/device-tasks/{task_id}/payload"): "readOwnDeviceTaskPayload",
    ("post", "/device-task-pulls"): "pullOwnDeviceTask",
    ("get", "/device-task-pulls/{pull_id}"): "readOwnDeviceTaskPull",
    ("post", "/device-tasks/{task_id}/starts"): "startOwnDeviceTask",
    ("post", "/device-tasks/{task_id}/reports"): "reportOwnDeviceTask",
}
MODEL_BINDINGS = {
    "SubmitRecord": ("data_records", "SubmitRecord"),
    "ClaimBody": ("data_claims", "ClaimBody"),
    "EmptyBody": ("auth", "EmptyBody"),
    "PullTask": ("device_tasks", "PullTask"),
    "StartTask": ("device_tasks", "StartTask"),
    "ReportTask": ("device_tasks", "ReportTask"),
}
# Request fields a client may leave out (everything else in a body is required).
OPTIONAL_REQUEST_FIELDS = {"ClaimBody": {"order"}}
SOURCE_BINDINGS = {
    *(
        "presentation/" + name + ".py"
        for name in (
            "auth",
            "identity",
            "http",
            "data_types",
            "data_records",
            "data_claims",
            "data_statistics",
            "device_presence",
            "device_tasks",
        )
    ),
    *(
        "application/" + name + ".py"
        for name in (
            "identity_http",
            "identity_tokens",
            "data_queries",
            "data_claims",
            "data_records",
            "data_statistics",
            "device_presence",
            "device_tasks",
        )
    ),
    "domain/data_definition.py",
    "domain/data_rules.py",
    "domain/task_rules.py",
    "bootstrap/app.py",
    "bootstrap/settings.py",
    "bootstrap/auth_operations.py",
    "bootstrap/task_operations.py",
    "bootstrap/data_operations.py",
    "infrastructure/credentials.py",
    "infrastructure/token_limiter.py",
}


class ContractError(ValueError):
    """Fixed diagnostics never include response values or secrets."""


def require(condition: bool, code: str) -> None:
    if not condition:
        raise ContractError(code)


def pairs(items: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in items:
        require(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def reject_constant(_: str) -> None:
    raise ContractError("non-finite JSON constant")


def load_contract(path: Path = CONTRACT) -> dict:
    try:
        value = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=pairs,
            parse_constant=reject_constant,
        )
    except (ValueError, UnicodeError):
        raise ContractError("invalid contract JSON") from None
    require(isinstance(value, dict), "contract must be an object")
    return value


def resolve(doc: dict, target: str) -> dict:
    parts = target.split("/")
    require(
        len(parts) == 4
        and parts[0:2] == ["#", "components"]
        and parts[2] in {"schemas", "responses"},
        "external or unsupported reference",
    )
    group, key = parts[2:]
    require(key in doc["components"][group], "unresolved component reference")
    return doc["components"][group][key]


def response_for(doc: dict, operation: dict, status: str) -> dict:
    result = operation["responses"][status]
    return resolve(doc, result["$ref"]) if "$ref" in result else result


def walk(value: object):
    yield value
    if isinstance(value, dict):
        for child in value.values():
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


def source_routes(source: Path) -> set[tuple[str, str]]:
    routes = set()
    for path in (source / "presentation").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        prefixes = {}
        for node in tree.body:
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)
                and node.value.func.id == "APIRouter"
            ):
                for keyword in node.value.keywords:
                    if keyword.arg == "prefix":
                        prefixes[node.targets[0].id] = ast.literal_eval(keyword.value)
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for dec in node.decorator_list:
                if (
                    isinstance(dec, ast.Call)
                    and isinstance(dec.func, ast.Attribute)
                    and isinstance(dec.func.value, ast.Name)
                    and dec.func.value.id in prefixes
                    and dec.func.attr in {"get", "post", "put", "delete"}
                ):
                    routes.add(
                        (dec.func.attr, prefixes[dec.func.value.id] + ast.literal_eval(dec.args[0]))
                    )
    return routes


def class_fields(source: Path, module: str, name: str) -> set[str]:
    tree = ast.parse((source / f"presentation/{module}.py").read_text(encoding="utf-8"))
    classes = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}

    def fields(key: str) -> set[str]:
        result = set()
        for node in classes[key].body:
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                result.add(node.target.id)
        for base in classes[key].bases:
            if isinstance(base, ast.Name) and base.id in classes:
                result |= fields(base.id)
        return result

    return fields(name)


def summary_fields(source: Path, module: str) -> set[str]:
    tree = ast.parse((source / f"presentation/{module}.py").read_text(encoding="utf-8"))
    function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "summary")
    result = next(n.value for n in ast.walk(function) if isinstance(n, ast.Return))
    if isinstance(result, ast.Dict):
        return {ast.literal_eval(key) for key in result.keys}
    return {keyword.arg for keyword in result.keywords}


def check_contract(doc: dict, source: Path = SOURCE) -> None:
    require(doc.get("openapi") == "3.1.0", "OpenAPI version changed")
    require(doc.get("servers") == [{"url": "/"}], "only relative server allowed")
    require(doc.get("security") == [{"ApiToken": []}], "authentication description changed")
    schemes = doc["components"]["securitySchemes"]
    require(set(schemes) == {"ApiToken"}, "unexpected credential scheme")
    require(
        all(
            schemes["ApiToken"].get(key) == expected
            for key, expected in (("type", "http"), ("scheme", "bearer"), ("bearerFormat", "apt1"))
        ),
        "existing opaque bearer required",
    )
    expected_ops = {(method, "/api/v1" + path) for method, path in INVENTORY}
    operations = {
        (method, path): operation
        for path, methods in doc["paths"].items()
        for method, operation in methods.items()
    }
    require(set(operations) == expected_ops, "operation whitelist drift")
    require(expected_ops <= source_routes(source), "operation absent in source")
    ids = [op["operationId"] for op in operations.values()]
    require(len(set(ids)) == len(ids), "duplicate operationId")
    for (method, path), op in operations.items():
        require(
            op["operationId"] == OPERATION_IDS[method, path.removeprefix("/api/v1")],
            "stable operationId drift",
        )
        expected_scopes = list(INVENTORY[method, path.removeprefix("/api/v1")])
        require(op["x-required-scopes"] == expected_scopes, "scope combination drift")
        require(op.get("security") == [{"ApiToken": []}], "operation authentication drift")
        gates = []
        if path.startswith("/api/v1/data-"):
            gates += ["API_DATA_ENABLED"]
            if "/data-claims" in path or path.endswith("/claims"):
                gates += ["API_DATA_CLAIMS_ENABLED"]
        if path.startswith(("/api/v1/device-tasks", "/api/v1/device-task-pulls")):
            gates = ["API_DEVICES_ENABLED", "API_DEVICE_TASKS_ENABLED"]
        if path.endswith("/device-heartbeats"):
            gates = ["API_DEVICES_ENABLED", "API_DEVICE_PRESENCE_ENABLED"]
        require(op["x-feature-gates"] == gates, "feature gate drift")
        require(op.get("x-requires-identity-resources") is True, "identity precondition missing")
        expected_paths = set(re.findall(r"{([^}]+)}", path))
        parameters = op.get("parameters", [])
        require(
            {p["name"] for p in parameters if p["in"] == "path"} == expected_paths,
            "path parameter drift",
        )
        require(
            len({(p["in"], p["name"]) for p in parameters}) == len(parameters),
            "duplicate parameter",
        )
        require(bool(op.get("x-recovery")), "recovery semantics missing")
        require(op["x-sensitive-response"] == path.endswith("/payload"), "sensitivity drift")
        require("default" not in op["responses"], "unbounded response fallback")
        for status in op["responses"]:
            response = response_for(doc, op, status)
            schema = response["content"]["application/json"]["schema"]
            require(
                schema["properties"]["code"] == {"type": "integer", "const": int(status)},
                "HTTP/envelope mismatch",
            )
            require(
                response["headers"]["Cache-Control"]["schema"]["const"] == "no-store",
                "cache policy missing",
            )
            if status == "429":
                require(
                    response["headers"]["Retry-After"]["schema"]["const"] == "900",
                    "retry header drift",
                )
        if "requestBody" in op:
            require(method == "post" and op["requestBody"]["required"], "body method drift")
            require(
                op["x-max-request-bytes"] == (65536 if path.endswith("/data-records") else 16384),
                "request limit drift",
            )
    for value in walk(doc):
        if not isinstance(value, dict):
            continue
        if "$ref" in value:
            resolve(doc, value["$ref"])
        if "required" in value and isinstance(value["required"], list):
            require(
                set(value["required"]) <= set(value.get("properties", {})),
                "required property missing",
            )
        require(not {"example", "examples"} & value.keys(), "examples prohibited in baseline")
        if value.get("type") == "object" and "properties" in value:
            require(value.get("additionalProperties") is False, "fixed metadata must be closed")
            require(
                not {
                    "nonce",
                    "ciphertext",
                    "key_id",
                    "digest",
                    "fingerprint",
                    "token",
                    "access_token",
                    "password",
                }
                & value["properties"].keys(),
                "secret field in fixed schema",
            )
    serialized = json.dumps(doc)
    require(
        re.search(r"apt1\.[0-9a-f-]{36}\.[A-Za-z0-9_-]{43}", serialized) is None,
        "credential-shaped value prohibited",
    )
    require(
        re.search(r"(?:postgres(?:ql)?(?:\+asyncpg)?|redis)://", serialized) is None,
        "connection URL prohibited",
    )
    require("-----BEGIN" not in serialized, "key material prohibited")
    for name, (module, model) in MODEL_BINDINGS.items():
        schema = doc["components"]["schemas"][name]
        require(
            set(schema["properties"]) == class_fields(source, module, model),
            "request model fields drift",
        )
        require(
            set(schema["required"])
            == set(schema["properties"]) - OPTIONAL_REQUEST_FIELDS.get(name, set()),
            "required request field drift",
        )
    for name, module in (
        ("Record", "data_records"),
        ("DataType", "data_types"),
        ("Claim", "data_claims"),
    ):
        require(
            set(doc["components"]["schemas"][name]["properties"]) == summary_fields(source, module),
            "metadata response fields drift",
        )
    task_tree = ast.parse((source / "application/device_tasks.py").read_text(encoding="utf-8"))
    fact = next(n for n in task_tree.body if isinstance(n, ast.ClassDef) and n.name == "TaskFact")
    fact_fields = {n.target.id for n in fact.body if isinstance(n, ast.AnnAssign)}
    expected_task = (fact_fields - {"delivery_epoch", "review_required"}) | {
        "has_result",
        "has_reconciliation",
        "deadline_at",
        "observation",
        "observation_reason",
        "requires_manual_review",
        "checked_at",
    }
    require(
        set(doc["components"]["schemas"]["Task"]["properties"]) == expected_task,
        "task metadata fields drift",
    )
    bindings = doc["x-source-ast-sha256"]
    require(set(bindings) == SOURCE_BINDINGS, "source bindings missing")
    for relative, digest in bindings.items():
        require(
            ".." not in Path(relative).parts and not Path(relative).is_absolute(),
            "unsafe source path",
        )
        tree = ast.parse((source / relative).read_text(encoding="utf-8"))
        actual = hashlib.sha256(ast.dump(tree, include_attributes=False).encode()).hexdigest()
        require(actual == digest, "review source change against contract before updating snapshot")


def main() -> int:
    try:
        check_contract(load_contract())
    except (ContractError, KeyError, TypeError, OSError, SyntaxError):
        print(
            "Machine contract check failed; inspect locally without exposing "
            "payloads or credentials."
        )
        return 1
    print(
        "Machine contract static checks passed: 21 operations / 19 paths / 13 scopes; "
        "not full standards certification."
    )
    return 0


def operation_for(doc: dict, method: str, path: str) -> dict | None:
    """Match declared paths only; never include an actual identifier in diagnostics."""
    for template, methods in doc["paths"].items():
        expression = re.sub(r"\\\{[^}]+\\\}", "[^/]+", re.escape(template))
        if re.fullmatch(expression, path) and method.lower() in methods:
            return methods[method.lower()]
    return None


def validate_value(doc: dict, schema: dict, value: object, depth: int = 0) -> None:
    """Project's explicitly bounded schema subset; errors never contain observed values."""
    require(depth < 128, "schema recursion limit")
    supported = {
        "$ref",
        "anyOf",
        "type",
        "const",
        "enum",
        "properties",
        "required",
        "additionalProperties",
        "items",
        "minimum",
        "maximum",
        "minLength",
        "maxLength",
        "pattern",
        "format",
        "minItems",
        "maxItems",
        "uniqueItems",
        "description",
        "default",
    }
    require(
        isinstance(schema, dict)
        and all(key in supported or key.startswith("x-") for key in schema),
        "unsupported schema keyword",
    )
    if "$ref" in schema:
        validate_value(doc, resolve(doc, schema["$ref"]), value, depth + 1)
        return
    if "anyOf" in schema:
        for branch in schema["anyOf"]:
            try:
                validate_value(doc, branch, value, depth + 1)
                return
            except ContractError:
                pass
        raise ContractError("schema alternatives rejected")
    kind = schema.get("type")
    number = type(value) is int or (type(value) is float and math.isfinite(value))
    matches = {
        "null": value is None,
        "boolean": type(value) is bool,
        "integer": number and (type(value) is int or value.is_integer()),
        "number": number,
        "string": isinstance(value, str),
        "object": isinstance(value, dict),
        "array": isinstance(value, list),
    }
    require(kind in matches and matches[kind], "schema type rejected")
    if "const" in schema:
        require(value == schema["const"], "schema constant rejected")
    if "enum" in schema:
        require(value in schema["enum"], "schema enum rejected")
    if kind in {"integer", "number"}:
        require("minimum" not in schema or value >= schema["minimum"], "schema minimum rejected")
        require("maximum" not in schema or value <= schema["maximum"], "schema maximum rejected")
    if kind == "string":
        require(
            "format" not in schema or schema["format"] in {"uuid", "date-time"},
            "unsupported string format",
        )
        require(len(value) >= schema.get("minLength", 0), "schema string length rejected")
        require(
            "maxLength" not in schema or len(value) <= schema["maxLength"],
            "schema string length rejected",
        )
        require(
            "pattern" not in schema or re.fullmatch(schema["pattern"], value) is not None,
            "schema pattern rejected",
        )
        if schema.get("format") == "uuid":
            try:
                require(str(UUID(value)) == value, "schema UUID rejected")
            except ValueError:
                raise ContractError("schema UUID rejected") from None
        if schema.get("format") == "date-time":
            # fromisoformat also accepts week/compact dates, omitted seconds and
            # second-resolution offsets. Those are not the declared wire shape.
            require(
                re.fullmatch(
                    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                    r"(?:\.[0-9]+)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])",
                    value,
                )
                is not None,
                "schema timestamp rejected",
            )
            try:
                parsed = datetime.fromisoformat(value)
                require(
                    "T" in value and parsed.utcoffset() is not None, "schema timestamp rejected"
                )
            except ValueError:
                raise ContractError("schema timestamp rejected") from None
    if kind == "object":
        properties = schema.get("properties", {})
        require(set(schema.get("required", [])) <= value.keys(), "schema required field absent")
        for key, child in value.items():
            if key in properties:
                validate_value(doc, properties[key], child, depth + 1)
            else:
                additional = schema.get("additionalProperties", True)
                require(additional is not False, "schema extra field rejected")
                if isinstance(additional, dict):
                    validate_value(doc, additional, child, depth + 1)
    if kind == "array":
        require(len(value) >= schema.get("minItems", 0), "schema array length rejected")
        require(
            "maxItems" not in schema or len(value) <= schema["maxItems"],
            "schema array length rejected",
        )
        if schema.get("uniqueItems"):
            encoded = [json.dumps(v, sort_keys=True) for v in value]
            require(len(set(encoded)) == len(encoded), "schema duplicate array item")
        for child in value:
            validate_value(doc, schema["items"], child, depth + 1)


def validate_response(
    doc: dict, operation: dict, status: int, headers: object, value: object
) -> None:
    require(str(status) in operation["responses"], "undeclared response status")
    response = response_for(doc, operation, str(status))
    require(
        headers.get("content-type", "").split(";")[0].strip().lower() == "application/json",
        "response content type rejected",
    )
    validate_value(doc, response["content"]["application/json"]["schema"], value)
    for name, description in response.get("headers", {}).items():
        actual = headers.get(name.lower())
        require(actual is not None or not description.get("required"), "response header absent")
        if actual is not None:
            validate_value(doc, description["schema"], actual)
    require("set-cookie" not in headers, "machine response must not change cookies")


if __name__ == "__main__":
    raise SystemExit(main())
