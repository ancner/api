"""Mutation checks for the offline contract guard; no service or credential fixtures."""

import copy
import unittest
from unittest.mock import patch

from machine_contract import (
    ContractError,
    check_contract,
    load_contract,
    operation_for,
    pairs,
    resolve,
    response_for,
    validate_response,
    validate_value,
)


def response(document, status):
    return response_for(document, document["paths"]["/api/v1/me"]["get"], status)


class MachineContractChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.baseline = load_contract()

    def document(self):
        return copy.deepcopy(self.baseline)

    def rejected(self, change):
        document = self.document()
        change(document)
        with self.assertRaises(ContractError):
            check_contract(document)

    def test_current_source_and_contract(self):
        check_contract(self.document())

    def test_management_operation_cannot_enter(self):
        self.rejected(lambda d: d["paths"].update({"/api/v1/users": {"get": {}}}))

    def test_scope_and_gate_weakening_rejected(self):
        for field, value in (("x-required-scopes", ["task.read"]), ("x-feature-gates", [])):
            with self.subTest(field=field):
                self.rejected(
                    lambda d, field=field, value=value: d["paths"][
                        "/api/v1/device-tasks/{task_id}/payload"
                    ]["get"].update({field: value})
                )

    def test_duplicate_operation_id_rejected(self):
        self.rejected(
            lambda d: d["paths"]["/api/v1/data-types"]["get"].update(
                operationId=d["paths"]["/api/v1/me"]["get"]["operationId"]
            )
        )

    def test_credential_scheme_and_anonymous_override_rejected(self):
        self.rejected(
            lambda d: d["components"]["securitySchemes"]["ApiToken"].update(scheme="basic")
        )
        self.rejected(lambda d: d["paths"]["/api/v1/me"]["get"].update(security=[]))

    def test_absolute_server_rejected(self):
        self.rejected(lambda d: d.update(servers=[{"url": "https://example.invalid"}]))

    def test_external_and_dangling_references_rejected(self):
        for target in ("https://example.invalid/schema", "#/components/schemas/Missing"):
            with self.subTest(target=target):
                with self.assertRaises(ContractError):
                    resolve(self.baseline, target)

    def test_secret_examples_and_secret_fields_rejected(self):
        self.rejected(lambda d: d["info"].update(examples=["synthetic value"]))
        self.rejected(
            lambda d: d["components"]["schemas"]["Record"]["properties"].update(
                nonce={"type": "string"}
            )
        )

    def test_connection_and_credential_shaped_values_rejected(self):
        for value in (
            "redis://example.invalid",
            "-----BEGIN PRIVATE KEY-----",
            "apt1." + "0" * 36 + "." + "x" * 43,
        ):
            with self.subTest(kind=value[:5]):
                self.rejected(lambda d, value=value: d["info"].update(description=value))

    def test_missing_or_changed_source_binding_rejected(self):
        self.rejected(lambda d: d["x-source-ast-sha256"].pop("presentation/auth.py"))
        self.rejected(lambda d: d["x-source-ast-sha256"].update({"presentation/auth.py": "0" * 64}))

    def test_request_and_response_fields_cannot_silently_disappear(self):
        for name, field in (
            ("SubmitRecord", "submission_id"),
            ("Task", "observation"),
            ("Record", "owner_id"),
        ):
            with self.subTest(name=name):

                def change(d, name=name, field=field):
                    schema = d["components"]["schemas"][name]
                    schema["properties"].pop(field)
                    schema["required"].remove(field)

                self.rejected(change)

    def test_closed_metadata_and_request_limits(self):
        self.rejected(
            lambda d: d["components"]["schemas"]["Claim"].update(additionalProperties=True)
        )
        self.rejected(
            lambda d: d["paths"]["/api/v1/data-records"]["post"].update(
                {"x-max-request-bytes": 16384}
            )
        )

    def test_http_status_and_no_store_and_retry_header(self):
        self.rejected(
            lambda d: response(d, "200")["content"]["application/json"]["schema"]["properties"][
                "code"
            ].update(const=201)
        )
        self.rejected(
            lambda d: response(d, "200")["headers"]["Cache-Control"]["schema"].update(
                const="public"
            )
        )
        self.rejected(
            lambda d: response(d, "429")["headers"]["Retry-After"]["schema"].update(const="2")
        )

    def test_duplicate_json_keys_rejected(self):
        with self.assertRaises(ContractError):
            pairs([("openapi", "3.1.0"), ("openapi", "3.1.0")])

    def test_nonfinite_contract_json_rejected(self):
        with patch("pathlib.Path.read_text", return_value='{"openapi":NaN}'):
            with self.assertRaises(ContractError):
                load_contract()

    def test_unique_but_renamed_operation_id_rejected(self):
        self.rejected(lambda d: d["paths"]["/api/v1/me"]["get"].update(operationId="renamed"))

    def test_exact_operation_match_and_management_exclusion(self):
        for path, expected in (
            ("/api/v1/data-records/identifier", "readOwnDataRecord"),
            ("/api/v1/data-records/identifier/payload", "readOwnDataRecordPayload"),
        ):
            self.assertEqual(operation_for(self.baseline, "GET", path)["operationId"], expected)
        self.assertIsNone(operation_for(self.baseline, "GET", "/api/v1/users"))
        self.assertIsNone(operation_for(self.baseline, "POST", "/api/v1/device-tasks"))

    def test_recursive_business_object_separate_from_closed_metadata(self):
        validate_value(
            self.baseline,
            {"$ref": "#/components/schemas/BusinessObject"},
            {"nested": [None, True, 1, 0.5, {"token": "synthetic-external-value"}]},
        )
        with self.assertRaises(ContractError):
            validate_value(
                self.baseline,
                {"type": "object", "properties": {}, "additionalProperties": False},
                {"payload": {}},
            )

    def test_primitive_type_enum_and_bounds(self):
        cases = [
            ({"type": "integer"}, True),
            ({"type": "number"}, float("nan")),
            ({"type": "integer", "minimum": 1}, 0),
            ({"type": "integer", "maximum": 10}, 11),
            ({"type": "string", "enum": ["queued"]}, "running"),
            ({"type": "string", "maxLength": 2}, "long"),
        ]
        for schema, value in cases:
            with self.subTest(schema=schema):
                with self.assertRaises(ContractError):
                    validate_value(self.baseline, schema, value)
        validate_value(self.baseline, {"type": "integer"}, 1.0)

    def test_uuid_timestamp_and_required_fields(self):
        for schema, value in [
            ({"type": "string", "format": "uuid"}, "wrong"),
            ({"type": "string", "format": "date-time"}, "2026-10-19T00:00:00"),
            ({"type": "object", "required": ["id"]}, {}),
        ]:
            with self.assertRaises(ContractError):
                validate_value(self.baseline, schema, value)
        validate_value(
            self.baseline, {"type": "string", "format": "date-time"}, "2026-10-19T00:00:00+00:00"
        )

    def test_iso_parser_extensions_do_not_pass_wire_timestamp_validation(self):
        schema = {"type": "string", "format": "date-time"}
        for value in (
            "20261020T12:30:00+00:00",
            "2026-W43-2T12:30:00+00:00",
            "2026-10-20T12:30+00:00",
            "2026-10-20T12:30:00+00:00:30",
            "2026-10-20T12:30:00+00:60",
            "2026-10-20T12:30:00,5Z",
            "2026-10-20T12:30:00.5+0000",
            "2026-02-30T12:30:00Z",
            "2026-10-20T24:00:00Z",
            "2026-10-20T12:30:00+24:00",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ContractError) as result:
                    validate_value(self.baseline, schema, value)
                self.assertNotIn(value, str(result.exception))

    def test_existing_wire_timestamp_forms_remain_valid(self):
        schema = {"type": "string", "format": "date-time"}
        for value in (
            "2026-10-20T12:30:00Z",
            "2026-10-20T12:30:00+00:00",
            "2026-10-20T12:30:00.123456+00:00",
            "2026-10-20T12:30:00.123456789Z",
            "2026-10-20T12:30:00+08:00",
            "2026-10-20T12:30:00-05:30",
            "2024-02-29T23:59:59Z",
        ):
            with self.subTest(value=value):
                validate_value(self.baseline, schema, value)

    def test_array_limits_uniqueness_and_nullable(self):
        schema = {
            "type": "array",
            "items": {"type": "string"},
            "uniqueItems": True,
            "minItems": 1,
            "maxItems": 2,
        }
        for value in ([], ["a", "a"], ["a", "b", "c"], [1]):
            with self.assertRaises(ContractError):
                validate_value(self.baseline, schema, value)
        validate_value(self.baseline, {"anyOf": [{"type": "null"}, {"type": "string"}]}, None)

    def test_response_headers_status_and_cookie_mutation(self):
        operation = self.baseline["paths"]["/api/v1/me"]["get"]
        body = {
            "code": 403,
            "message": "Request rejected",
            "data": {"error_code": "AUTH_FORBIDDEN"},
        }
        headers = {"cache-control": "no-store", "content-type": "application/json"}
        validate_response(self.baseline, operation, 403, headers, body)
        for changed in (
            {"cache-control": "public"},
            {"content-type": "text/html"},
            {"set-cookie": "synthetic=only"},
            {"x-request-id": "invalid"},
        ):
            with self.assertRaises(ContractError):
                validate_response(self.baseline, operation, 403, headers | changed, body)
        with self.assertRaises(ContractError):
            validate_response(self.baseline, operation, 204, headers, body)

    def test_sensitive_error_values_never_enter_diagnostics(self):
        secret = "synthetic-sensitive-value"
        with self.assertRaises(ContractError) as result:
            validate_value(self.baseline, {"type": "integer"}, secret)
        self.assertNotIn(secret, str(result.exception))

    def test_unimplemented_schema_rules_are_not_silently_ignored(self):
        for schema in ({"type": "string", "allOf": []}, {"type": "string", "format": "email"}):
            with self.assertRaises(ContractError):
                validate_value(self.baseline, schema, "synthetic")


if __name__ == "__main__":
    unittest.main()
