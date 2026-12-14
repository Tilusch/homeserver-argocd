import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import schema_check

CRD = """\
apiVersion: apiextensions.k8s.io/v1
kind: CustomResourceDefinition
metadata:
  name: widgets.example.com
spec:
  group: example.com
  names:
    kind: Widget
  versions:
    - name: v1
      schema:
        openAPIV3Schema:
          type: object
          properties:
            metadata:
              type: object
              properties:
                name:
                  type: string
                  maxLength: 20
            spec:
              type: object
              properties:
                size:
                  type: integer
                note:
                  type: string
                  nullable: true
                labels:
                  type: object
                  additionalProperties:
                    type: string
                parts:
                  type: array
                  items:
                    type: object
                    properties:
                      name:
                        type: string
                raw:
                  type: object
                  x-kubernetes-preserve-unknown-fields: true
                  properties:
                    known:
                      type: string
                choice:
                  type: object
                  properties:
                    a:
                      type: string
                    b:
                      type: string
                  oneOf:
                    - required: [a]
                      properties:
                        a:
                          type: string
                    - required: [b]
    - name: v1alpha1
      served: false
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: other
"""


class CrdSchemas(unittest.TestCase):
    def setUp(self):
        self.schemas = dict(schema_check.crd_schemas(CRD))
        self.schema = self.schemas["example.com/widget_v1.json"]
        self.spec = self.schema["properties"]["spec"]

    def test_one_schema_per_version_that_has_one(self):
        self.assertEqual(list(self.schemas), ["example.com/widget_v1.json"])

    def test_unknown_fields_are_refused_where_the_crd_lists_the_fields(self):
        self.assertIs(self.schema["additionalProperties"], False)
        self.assertIs(self.spec["additionalProperties"], False)
        self.assertIs(self.spec["properties"]["parts"]["items"]["additionalProperties"], False)

    def test_free_form_parts_stay_free(self):
        self.assertEqual(self.spec["properties"]["labels"]["additionalProperties"], {"type": "string"})
        self.assertNotIn("additionalProperties", self.spec["properties"]["raw"])

    def test_alternatives_inside_one_of_are_left_alone(self):
        self.assertNotIn("additionalProperties", self.spec["properties"]["choice"]["oneOf"][0])

    def test_nullable_field_accepts_null(self):
        self.assertEqual(self.spec["properties"]["note"]["type"], ["string", "null"])

    def test_every_resource_may_carry_its_identity_and_any_metadata(self):
        properties = self.schema["properties"]
        self.assertEqual(properties["apiVersion"], {"type": "string"})
        self.assertEqual(properties["kind"], {"type": "string"})
        self.assertEqual(properties["metadata"], {"type": "object"})

    def test_schemas_are_written_where_kubeconform_looks_for_them(self):
        with tempfile.TemporaryDirectory() as directory:
            rendered = Path(directory, "rendered.yaml")
            rendered.write_text(CRD, encoding="utf-8")
            count = schema_check.write_schemas(rendered, Path(directory, "schemas"))
            written = json.loads(Path(directory, "schemas", "example.com", "widget_v1.json").read_text())
        self.assertEqual(count, 1)
        self.assertEqual(written["properties"]["spec"]["properties"]["size"], {"type": "integer"})


class Report(unittest.TestCase):
    def run_report(self, result, environment=None):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "result.json")
            path.write_text(result if isinstance(result, str) else json.dumps(result), encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
                with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "GITHUB_STEP_SUMMARY": "", **(environment or {})}):
                    status = schema_check.report(path)
        return status, output.getvalue()

    def test_all_valid_passes_with_a_count(self):
        result = {"resources": [{"kind": "Service", "name": "web", "version": "v1", "status": "statusValid", "msg": ""}]}
        status, output = self.run_report(result)
        self.assertEqual(status, 0)
        self.assertIn("::notice title=Schema validation::1 valid, 0 invalid, 0 without a schema", output)

    def test_invalid_object_fails_and_names_the_object_and_the_field(self):
        result = {
            "resources": [
                {
                    "kind": "Deployment", "name": "web", "version": "apps/v1", "status": "statusInvalid",
                    "msg": "problem validating schema",
                    "validationErrors": [{"path": "/spec/template/spec", "msg": "additionalProperties 'containrs' not allowed"}],
                },
                {"kind": "Service", "name": "web", "version": "v1", "status": "statusValid", "msg": ""},
            ]
        }
        status, output = self.run_report(result)
        self.assertEqual(status, 1)
        self.assertIn("::error title=schema::the rendered Deployment web (apps/v1) does not match its schema", output)
        self.assertIn("/spec/template/spec: additionalProperties 'containrs' not allowed", output)

    def test_older_status_names_and_errors_count_too(self):
        result = {
            "resources": [
                {"kind": "ReplicationController", "version": "v1", "status": "INVALID", "msg": "Additional property templates is not allowed"},
                {"kind": "Widget", "version": "example.com/v1", "status": "statusError", "msg": "could not compile schema"},
            ]
        }
        status, output = self.run_report(result)
        self.assertEqual(status, 1)
        self.assertEqual(output.count("::error title=schema::"), 2)
        self.assertIn("Additional property templates is not allowed", output)

    def test_object_without_a_schema_is_a_warning_not_a_failure(self):
        result = {"resources": [{"kind": "Middleware", "name": "redirect", "version": "traefik.io/v1alpha1", "status": "statusSkipped", "msg": ""}]}
        status, output = self.run_report(result)
        self.assertEqual(status, 0)
        self.assertIn("::warning title=Schema validation::1 rendered object(s) have no schema", output)
        self.assertIn("Middleware (traefik.io/v1alpha1)", output)

    def test_crd_objects_themselves_are_not_validated_and_not_reported(self):
        result = {"resources": [{"kind": "CustomResourceDefinition", "name": "widgets.example.com", "version": "apiextensions.k8s.io/v1", "status": "statusSkipped", "msg": ""}]}
        status, output = self.run_report(result)
        self.assertEqual(status, 0)
        self.assertNotIn("::warning", output)

    def test_output_that_is_not_a_result_fails(self):
        status, output = self.run_report("could not open file")
        self.assertEqual(status, 1)
        self.assertIn("kubeconform gave no result", output)


if __name__ == "__main__":
    unittest.main()
