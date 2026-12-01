import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app
from app.models.github import Repository
from app.services.github_analysis_worker import GitHubAnalysisWorker
from app.services.file_classifier import classify_file, process_changed_file, process_changed_files


class TestFileClassifier(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.test_engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        cls.TestingSessionLocal = sessionmaker(
            autocommit=False, autoflush=False, bind=cls.test_engine
        )
        Base.metadata.create_all(bind=cls.test_engine)

        def override_get_db():
            db = cls.TestingSessionLocal()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        app.dependency_overrides.clear()
        Base.metadata.drop_all(bind=cls.test_engine)
        cls.test_engine.dispose()

    def setUp(self):
        self.db = self.TestingSessionLocal()
        for table in reversed(Base.metadata.sorted_tables):
            self.db.execute(table.delete())
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def test_supported_source_languages(self):
        expected = {
            "src/payment.ts": "TypeScript",
            "src/payment.js": "JavaScript",
            "src/PaymentService.cs": "C#",
            "src/payment.py": "Python",
        }
        for path, language in expected.items():
            with self.subTest(path=path):
                result = classify_file(path)
                self.assertEqual(result["classification"], "source_code")
                self.assertEqual(result["language"], language)
                self.assertTrue(result["is_ast_eligible"])

    def test_test_files_are_separate_from_production_source(self):
        paths = (
            "tests/test_payment.py",
            "src/payment_test.py",
            "src/payment.test.ts",
            "src/payment.spec.tsx",
            "tests/PaymentServiceTests.cs",
            "app/__tests__/payment.js",
        )
        for path in paths:
            with self.subTest(path=path):
                result = classify_file(path)
                self.assertEqual(result["classification"], "test")
                self.assertTrue(result["is_ast_eligible"])

    def test_configuration_dependency_documentation_and_unsupported_categories(self):
        cases = {
            "config/appsettings.Development.json": "configuration",
            ".env.example": "configuration",
            "package-lock.json": "dependency",
            "src/TestImpact.csproj": "dependency",
            "requirements-dev.txt": "dependency",
            "README.md": "documentation",
            "eslint.config.js": "configuration",
            "docs/guide.rst": "documentation",
            "assets/data.unknown": "unsupported",
        }
        for path, category in cases.items():
            with self.subTest(path=path):
                self.assertEqual(classify_file(path)["classification"], category)

    def test_generated_and_binary_files_are_excluded(self):
        generated = classify_file("src/obj/Generated.cs")
        self.assertEqual(generated["classification"], "generated")
        self.assertTrue(generated["is_excluded"])
        self.assertEqual(generated["exclusion_reason"], "generated_directory")

        generated_artifact = classify_file("src/payment.min.js")
        self.assertEqual(generated_artifact["classification"], "generated")
        self.assertEqual(generated_artifact["exclusion_reason"], "generated_file")

        generated_csharp = classify_file("src/Models.g.cs")
        self.assertEqual(generated_csharp["classification"], "generated")
        self.assertTrue(generated_csharp["is_excluded"])

        binary = classify_file("assets/logo.png")
        self.assertEqual(binary["classification"], "binary")
        self.assertTrue(binary["is_excluded"])
        self.assertEqual(binary["exclusion_reason"], "binary_file")
        self.assertFalse(binary["is_ast_eligible"])

    def test_changed_file_metadata_status_aliases_and_patch_are_preserved(self):
        records = [
            {"filename": "src/new.py", "status": "added", "additions": 2, "deletions": 0, "patch": "@@ new"},
            {"filename": "src/edit.ts", "status": "modified", "additions": 3, "deletions": 1, "patch": "@@ edit"},
            {"filename": "src/old.js", "status": "removed", "additions": 0, "deletions": 4},
            {
                "filename": "src/renamed.cs",
                "previous_filename": "src/old.cs",
                "status": "renamed",
                "additions": 1,
                "deletions": 1,
                "patch": "@@ rename",
            },
        ]
        results = process_changed_files(records)
        self.assertEqual(
            [result["change_type"] for result in results],
            ["added", "modified", "deleted", "renamed"],
        )
        self.assertEqual(results[0]["patch"], "@@ new")
        self.assertEqual(results[1]["additions"], 3)
        self.assertEqual(results[1]["deletions"], 1)
        self.assertIsNone(results[2]["patch"])
        self.assertEqual(results[3]["previous_filename"], "src/old.cs")

    def test_persisted_file_change_objects_and_missing_optional_fields(self):
        persisted = SimpleNamespace(
            file_path="src\\payments\\payment.py",
            change_type="modified",
            lines_added=2,
            lines_deleted=1,
            patch=None,
        )
        result = process_changed_file(persisted)
        self.assertEqual(result["file_name"], "payment.py")
        self.assertEqual(result["file_extension"], ".py")
        self.assertEqual(result["language"], "Python")
        self.assertIsNone(result["patch"])

        minimal = process_changed_file({"filename": "tools/datafile"})
        self.assertEqual(minimal["change_type"], "unknown")
        self.assertEqual(minimal["classification"], "unsupported")
        self.assertEqual(minimal["additions"], 0)
        self.assertEqual(minimal["deletions"], 0)
        self.assertIsNone(minimal["patch"])

    def test_classifies_multiple_files_without_excluding_tests_or_configuration(self):
        results = process_changed_files(
            [
                {"filename": "src/service.cs", "status": "modified"},
                {"filename": "tests/test_service.py", "status": "added"},
                {"filename": "config/settings.yaml", "status": "modified"},
                {"filename": "docs/README.md", "status": "modified"},
                {"filename": "node_modules/pkg/index.js", "status": "modified"},
            ]
        )
        self.assertEqual(
            [item["classification"] for item in results],
            ["source_code", "test", "configuration", "documentation", "generated"],
        )
        self.assertTrue(results[1]["is_ast_eligible"])
        self.assertFalse(results[2]["is_excluded"])
        self.assertTrue(results[4]["is_excluded"])

    @patch("app.services.github_analysis_worker.GitHubService")
    def test_pr_workflow_returns_processed_files_and_retrieves_them(self, github_service_class):
        repository = Repository(
            owner="octocat",
            name="test-impact",
            url="https://github.com/octocat/test-impact",
            default_branch="main",
            provider="github_cloud",
        )
        self.db.add(repository)
        self.db.commit()
        self.db.refresh(repository)

        github_service = github_service_class.return_value
        github_service.fetch_pull_request.return_value = {
            "number": 7,
            "base": {"ref": "main"},
            "head": {"ref": "feature"},
            "user": {"login": "developer"},
            "merged_at": None,
            "state": "open",
            "title": "Classify changed files",
            "body": "PR description",
            "created_at": "2026-01-01T00:00:00Z",
        }
        github_service.fetch_commits.return_value = []
        github_service.fetch_changed_files.return_value = [
            {
                "filename": "tests/test_payment.py",
                "status": "modified",
                "additions": 2,
                "deletions": 1,
                "patch": "@@ payment test",
            },
            {
                "filename": "node_modules/pkg/index.js",
                "status": "added",
                "additions": 0,
                "deletions": 0,
            },
        ]
        github_service.fetch_diff.return_value = "PR-wide diff"

        response = self.client.post(
            "/analyze-pr",
            json={"repository": "octocat/test-impact", "pr_number": 7},
        )
        self.assertEqual(response.status_code, 202, response.text)
        accepted = response.json()
        worker = GitHubAnalysisWorker(session_factory=self.TestingSessionLocal)
        self.assertEqual(worker._claim_task(), accepted["job_id"])
        worker._process_task(accepted["job_id"])

        results = self.client.get(accepted["results_url"])
        self.assertEqual(results.status_code, 200, results.text)
        processed = results.json()["analysis"]["processed_files"]
        self.assertEqual(processed[0]["classification"], "test")
        self.assertEqual(processed[0]["patch"], "@@ payment test")
        self.assertEqual(processed[1]["classification"], "generated")
        self.assertTrue(processed[1]["is_excluded"])

        retrieved = self.client.get(
            f"/repositories/{repository.id}/pull-requests/7"
        )
        self.assertEqual(retrieved.status_code, 200, retrieved.text)
        self.assertEqual(retrieved.json()["processed_files"], processed)


if __name__ == "__main__":
    unittest.main()
