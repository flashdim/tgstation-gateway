from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]


class DocumentationTest(unittest.TestCase):
    def test_each_component_has_a_readme(self):
        titles = {
            "auth": "# Authorization gateway",
            "landing": "# Landing page",
            "manager": "# Player manager",
            "player": "# Player container",
        }
        for component, title in titles.items():
            with self.subTest(component=component):
                readme = ROOT / component / "README.md"
                self.assertTrue(readme.is_file())
                self.assertTrue(readme.read_text().startswith(title))

    def test_root_documents_the_two_compose_examples_and_their_environment(self):
        compose_files = sorted(path.name for path in ROOT.glob("compose*.yaml"))
        self.assertEqual(compose_files, ["compose.auth.yaml", "compose.yaml"])

        readme = (ROOT / "README.md").read_text()
        for name in compose_files:
            self.assertIn(name, readme)

        variables = {
            key
            for compose in (ROOT / "compose.yaml", ROOT / "compose.auth.yaml")
            for key in re.findall(
                r"^      ([A-Z][A-Z0-9_]+):", compose.read_text(), re.M
            )
        }
        for variable in variables:
            if variable.startswith("SELKIES_UI_SIDEBAR_SHOW_"):
                self.assertIn("SELKIES_UI_SIDEBAR_SHOW_*", readme)
            else:
                self.assertIn(variable, readme)

    def test_module_docs_point_to_their_implementation(self):
        self.assertIn("manager/seccomp.json", (ROOT / "manager/README.md").read_text())
        self.assertIn("`container/`", (ROOT / "player/README.md").read_text())
        self.assertIn("occupancy", (ROOT / "landing/README.md").read_text())
        self.assertIn("gateway", (ROOT / "auth/README.md").read_text())


if __name__ == "__main__":
    unittest.main()
