import unittest

import render_diff

BASE = """\
# Source: chart/templates/deployment.yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
  namespace: site
spec:
  replicas: 1   # one is enough
  template:
    spec:
      containers:
        - name: web
          image: nginx:1.27
---
apiVersion: v1
kind: Service
metadata:
  name: web
  namespace: site
spec:
  ports:
    - port: 80
"""


class RenderedManifests(unittest.TestCase):
    def test_same_objects_without_comments_and_in_another_order_are_no_difference(self):
        head = """\
apiVersion: v1
kind: Service
metadata:
  namespace: site
  name: web
spec:
  ports:
    - port: 80
---
kind: Deployment
apiVersion: apps/v1
metadata:
  name: web
  namespace: site
spec:
  replicas: 1
  template:
    spec:
      containers:
        - image: nginx:1.27
          name: web
"""
        verdict, markdown = render_diff.report(BASE, head)
        self.assertEqual(verdict, "no difference in 2 rendered objects")
        self.assertIn("same 2 objects", markdown)

    def test_changed_value_is_shown_as_a_diff_of_that_object(self):
        verdict, markdown = render_diff.report(BASE, BASE.replace("replicas: 1", "replicas: 2"))
        self.assertEqual(verdict, "1 changed, 0 added, 0 removed, of 2 rendered objects")
        self.assertIn("**Changed: `Deployment site/web`**", markdown)
        self.assertIn("-  replicas: 1", markdown)
        self.assertIn("+  replicas: 2", markdown)
        self.assertNotIn("Service site/web", markdown)

    def test_added_and_removed_objects_are_listed(self):
        head = BASE.split("---")[0] + "---\napiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: settings\n"
        verdict, markdown = render_diff.report(BASE, head)
        self.assertEqual(verdict, "0 changed, 1 added, 1 removed, of 2 rendered objects")
        self.assertIn("- `ConfigMap -/settings`", markdown)
        self.assertIn("- `Service site/web`", markdown)

    def test_two_objects_with_the_same_name_are_both_compared(self):
        twice = BASE + "---\n" + BASE.split("---")[1]
        verdict, _ = render_diff.report(twice, twice.replace("port: 80", "port: 81", 1))
        self.assertEqual(verdict, "1 changed, 0 added, 0 removed, of 3 rendered objects")

    def test_an_equals_sign_as_a_value_is_read_as_text(self):
        crd = "kind: CustomResourceDefinition\nmetadata:\n  name: matchers\nspec:\n  enum:\n    - '!='\n    - =\n    - =~\n"
        verdict, _ = render_diff.report(crd, crd)
        self.assertEqual(verdict, "no difference in 1 rendered objects")
        self.assertEqual(render_diff.objects(crd)["CustomResourceDefinition -/matchers"]["spec"]["enum"], ["!=", "=", "=~"])

    def test_empty_documents_are_skipped(self):
        verdict, _ = render_diff.report("---\n---\n" + BASE, BASE + "---\n")
        self.assertEqual(verdict, "no difference in 2 rendered objects")


if __name__ == "__main__":
    unittest.main()
