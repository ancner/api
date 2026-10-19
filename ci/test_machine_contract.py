"""Mutation checks for the offline contract guard; no service or credential fixtures."""

import copy
import unittest

from machine_contract import (
    ContractError,
    check_contract,
    load_contract,
    pairs,
    resolve,
    response_for,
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


if __name__ == "__main__":
    unittest.main()
