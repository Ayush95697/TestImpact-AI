import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app
from app.models.github import (
    FileChange,
    GitHubAnalysisTask,
    GitHubCommit,
    GitHubDependencyGraphEdge,
    GitHubDependencyGraphNode,
    GitHubDependencyImpactMetric,
    PullRequest,
    Repository,
)
from app.routers.github import register_repository
from app.schemas.github import RepositoryCreate
from app.services.ast_analysis import (
    ParsedSourceArtifact,
    analyze_processed_files,
    analyze_processed_files_with_artifacts,
)
from app.services.ast_parsers import parse_source
from app.services.dependency_analysis import (
    analyze_dependencies,
    build_repository_symbol_index,
)
from app.services.file_classifier import process_changed_file
from app.services.github_analysis_worker import GitHubAnalysisWorker
from app.services.github_service import GitHubService, GitHubServiceError
from app.services.pipeline_orchestrator import run_github_pr_pipeline


class TestASTAnalysis(unittest.TestCase):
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

    @patch("app.main.stop_github_analysis_worker")
    @patch("app.main.start_github_analysis_worker")
    def test_application_lifespan_starts_and_stops_analysis_worker(
        self,
        start_worker,
        stop_worker,
    ):
        with TestClient(app) as client:
            response = client.get("/health")
            self.assertEqual(response.status_code, 200)
        start_worker.assert_called_once_with()
        stop_worker.assert_called_once_with()

    def test_repository_integrity_error_remains_a_conflict_response(self):
        db = MagicMock()
        db.query.return_value.filter.return_value.first.return_value = None
        db.commit.side_effect = IntegrityError("insert", {}, Exception("duplicate"))
        repository_in = RepositoryCreate(
            name="ast-demo",
            owner="octocat",
            url="https://github.com/octocat/ast-demo",
            default_branch="main",
            provider="github_cloud",
        )

        with self.assertRaises(HTTPException) as raised:
            register_repository(repository_in, db)

        self.assertEqual(raised.exception.status_code, 409)
        db.rollback.assert_called_once_with()

    def test_extracts_symbols_and_imports_from_all_supported_languages(self):
        samples = {
            "TypeScript": (
                ".ts",
                "import { Item } from './item';\n"
                "export class Cart {\n"
                "  add(item: Item): void { }\n"
                "}\n"
                "export function total(price: number, tax = 0) { return price + tax; }\n",
                {"class": {"Cart"}, "method": {"add"}, "function": {"total"}},
                "./item",
            ),
            "JavaScript": (
                ".js",
                "import item from './item';\n"
                "export class Cart { add(value) { return value; } }\n"
                "export function total(price, tax = 0) { return price + tax; }\n",
                {"class": {"Cart"}, "method": {"add"}, "function": {"total"}},
                "./item",
            ),
            "C#": (
                ".cs",
                "using System;\n"
                "namespace Shop {\n"
                "  public class Cart {\n"
                "    public int Add(int value) { return value; }\n"
                "  }\n"
                "  public static class Pricing {\n"
                "    public static int Total(int price) => price;\n"
                "  }\n"
                "}\n",
                {"class": {"Cart", "Pricing"}, "method": {"Add", "Total"}},
                "System",
            ),
            "Python": (
                ".py",
                "import os\n"
                "from typing import Any\n"
                "class Cart:\n"
                "    def add(self, item: Any):\n"
                "        return item\n"
                "def total(price, tax=0):\n"
                "    return price + tax\n",
                {"class": {"Cart"}, "method": {"add"}, "function": {"total"}},
                "os",
            ),
        }

        for language, (extension, source, expected_types, expected_import) in samples.items():
            with self.subTest(language=language):
                parsed = parse_source(language, source, extension)
                self.assertFalse(parsed.has_syntax_errors)
                symbols_by_type = {}
                for symbol in parsed.symbols:
                    symbols_by_type.setdefault(symbol["type"], set()).add(symbol["name"])
                for symbol_type, expected_names in expected_types.items():
                    self.assertTrue(expected_names.issubset(symbols_by_type[symbol_type]))
                self.assertIn(expected_import, {item["module"] for item in parsed.imports})
                for symbol in parsed.symbols:
                    self.assertGreaterEqual(symbol["start_line"], 1)
                    self.assertGreaterEqual(symbol["end_line"], symbol["start_line"])
                function = next(
                    (symbol for symbol in parsed.symbols if symbol["name"] in {"total", "Add", "add"}),
                    None,
                )
                if function is not None:
                    self.assertTrue(function["parameters"])

    def test_extracts_typescript_tsx_and_javascript_jsx(self):
        tsx = parse_source(
            "TypeScript",
            "export function View() { return <div />; }\n",
            ".tsx",
        )
        jsx = parse_source(
            "JavaScript",
            "export function View() { return <div />; }\n",
            ".jsx",
        )
        self.assertIn("View", {item["name"] for item in tsx.symbols})
        self.assertIn("View", {item["name"] for item in jsx.symbols})

    def test_added_modified_and_deleted_functions_are_compared(self):
        file_info = process_changed_file(
            {"filename": "src/functions.py", "status": "modified"}
        )
        sources = {
            ("src/functions.py", "base"): (
                "def keep(value):\n    return value\n\n"
                "def change(value):\n    return value + 1\n\n"
                "def remove():\n    return 0\n"
            ),
            ("src/functions.py", "head"): (
                "def keep(value):\n    return value\n\n"
                "def change(value):\n    return value + 2\n\n"
                "def add(amount):\n    return amount\n"
            ),
        }
        results = analyze_processed_files(
            [file_info],
            base_commit="base",
            head_commit="head",
            fetch_source=lambda path, sha: sources[(path, sha)],
        )

        result = results[0]
        self.assertEqual(result["parse_status"], "success")
        changes = {symbol["name"]: symbol["change_type"] for symbol in result["symbols"]}
        self.assertEqual(
            changes,
            {"add": "added", "change": "modified", "remove": "deleted"},
        )
        self.assertNotIn("keep", changes)

    def test_class_and_method_changes_are_reported(self):
        file_info = process_changed_file(
            {"filename": "src/cart.py", "status": "modified"}
        )
        sources = {
            ("src/cart.py", "base"): (
                "class Cart:\n"
                "    def keep(self):\n        return 1\n"
                "    def change(self):\n        return 1\n"
                "    def remove(self):\n        return 0\n"
                "class OldCart:\n    pass\n"
            ),
            ("src/cart.py", "head"): (
                "class Cart:\n"
                "    def keep(self):\n        return 1\n"
                "    def change(self):\n        return 2\n"
                "    def add(self):\n        return 3\n"
                "class NewCart:\n    pass\n"
            ),
        }
        result = analyze_processed_files(
            [file_info],
            base_commit="base",
            head_commit="head",
            fetch_source=lambda path, sha: sources[(path, sha)],
        )[0]
        changes = {(item["type"], item["name"]): item["change_type"] for item in result["symbols"]}
        self.assertEqual(changes[("class", "Cart")], "modified")
        self.assertEqual(changes[("class", "OldCart")], "deleted")
        self.assertEqual(changes[("class", "NewCart")], "added")
        self.assertEqual(changes[("method", "change")], "modified")
        self.assertEqual(changes[("method", "remove")], "deleted")
        self.assertEqual(changes[("method", "add")], "added")

    def test_import_changes_include_unchanged_and_modified_imports(self):
        file_info = process_changed_file(
            {"filename": "src/imports.py", "status": "modified"}
        )
        sources = {
            ("src/imports.py", "base"): "import os\nfrom typing import Any\n",
            ("src/imports.py", "head"): "import os\nfrom typing import Optional\n",
        }
        result = analyze_processed_files(
            [file_info],
            base_commit="base",
            head_commit="head",
            fetch_source=lambda path, sha: sources[(path, sha)],
        )[0]
        self.assertEqual(
            {(item["module"], item["change_type"]) for item in result["imports"]},
            {("os", "unchanged"), ("typing", "modified")},
        )

    def test_added_deleted_and_renamed_files_use_the_correct_commit_paths(self):
        added = process_changed_file({"filename": "src/new.py", "status": "added"})
        deleted = process_changed_file({"filename": "src/old.py", "status": "removed"})
        renamed = process_changed_file(
            {
                "filename": "src/new_name.py",
                "previous_filename": "src/old_name.py",
                "status": "renamed",
            }
        )
        calls = []

        def fetch(path, sha):
            calls.append((path, sha))
            return "def present():\n    return True\n"

        results = analyze_processed_files(
            [added, deleted, renamed],
            base_commit="base",
            head_commit="head",
            fetch_source=fetch,
        )
        self.assertEqual(
            calls,
            [
                ("src/new.py", "head"),
                ("src/old.py", "base"),
                ("src/old_name.py", "base"),
                ("src/new_name.py", "head"),
            ],
        )
        self.assertEqual(
            [item["change_type"] for item in results[0]["symbols"]],
            ["added"],
        )
        self.assertEqual(
            [item["change_type"] for item in results[1]["symbols"]],
            ["deleted"],
        )
        self.assertEqual(results[2]["parse_status"], "success")
        self.assertEqual(results[2]["symbols"], [])

    def test_cross_language_rename_uses_the_previous_file_parser_for_base(self):
        renamed = process_changed_file(
            {
                "filename": "src/calculate.ts",
                "previous_filename": "src/calculate.py",
                "status": "renamed",
            }
        )
        sources = {
            ("src/calculate.py", "base"): "def calculate(value):\n    return value\n",
            ("src/calculate.ts", "head"): (
                "export function calculate(value: number) { return value; }\n"
            ),
        }
        result = analyze_processed_files(
            [renamed],
            base_commit="base",
            head_commit="head",
            fetch_source=lambda path, sha: sources[(path, sha)],
        )[0]
        self.assertEqual(result["parse_status"], "success")
        self.assertEqual(result["symbols"][0]["name"], "calculate")
        self.assertEqual(result["symbols"][0]["change_type"], "modified")

    def test_empty_files_parse_successfully_and_preserve_line_information(self):
        file_info = process_changed_file({"filename": "src/empty.js", "status": "modified"})
        result = analyze_processed_files(
            [file_info],
            base_commit="base",
            head_commit="head",
            fetch_source=lambda _path, _sha: "",
        )[0]
        self.assertEqual(result["parse_status"], "success")
        self.assertEqual(result["symbols"], [])

    def test_syntax_errors_are_reported_without_failing_the_batch(self):
        file_info = process_changed_file({"filename": "src/broken.py", "status": "modified"})
        result = analyze_processed_files(
            [file_info],
            base_commit="base",
            head_commit="head",
            fetch_source=lambda _path, sha: (
                "def valid():\n    return True\n"
                if sha == "base"
                else "def broken(:\n    return False\n"
            ),
        )[0]
        self.assertEqual(result["parse_status"], "syntax_error")
        self.assertIn("syntax errors", result["error"])

    def test_unsupported_and_excluded_files_are_not_fetched(self):
        files = [
            process_changed_file({"filename": "docs/readme.md", "status": "modified"}),
            process_changed_file({"filename": "dist/generated.py", "status": "modified"}),
            process_changed_file({"filename": "src/data.unknown", "status": "modified"}),
        ]

        def fail_if_called(_path, _sha):
            self.fail("Skipped files must not be fetched or parsed")

        results = analyze_processed_files(
            files,
            base_commit="base",
            head_commit="head",
            fetch_source=fail_if_called,
        )
        self.assertEqual([item["parse_status"] for item in results], ["skipped"] * 3)

    def test_missing_source_and_missing_commit_are_reported(self):
        file_info = process_changed_file({"filename": "src/missing.py", "status": "modified"})
        missing_content = analyze_processed_files(
            [file_info],
            base_commit="base",
            head_commit="head",
            fetch_source=lambda _path, _sha: None,
        )[0]
        missing_sha = analyze_processed_files(
            [file_info],
            base_commit=None,
            head_commit="head",
            fetch_source=lambda _path, _sha: "",
        )[0]
        self.assertEqual(missing_content["parse_status"], "source_missing")
        self.assertEqual(missing_sha["parse_status"], "source_missing")

    def test_dependency_graph_resolves_same_file_and_cross_file_calls(self):
        files = [
            process_changed_file({"filename": "src/helper.py", "status": "modified"}),
            process_changed_file({"filename": "src/main.py", "status": "modified"}),
        ]
        sources = {
            ("src/helper.py", "base"): (
                "def helper():\n"
                "    return 0\n"
            ),
            ("src/helper.py", "head"): (
                "def helper():\n"
                "    return 1\n"
            ),
            ("src/main.py", "base"): (
                "from helper import helper\n"
                "def run():\n"
                "    helper()\n"
                "    local()\n"
                "def local():\n"
                "    return 1\n"
            ),
            ("src/main.py", "head"): (
                "from helper import helper\n"
                "def run():\n"
                "    helper()\n"
                "    local()\n"
                "def local():\n"
                "    return 2\n"
            ),
        }
        fetch_calls = []

        def fetch_source(path, sha):
            fetch_calls.append((path, sha))
            return sources[(path, sha)]

        with patch(
            "app.services.ast_analysis.parse_source",
            wraps=parse_source,
        ) as parse_spy:
            ast_files, parsed_sources = analyze_processed_files_with_artifacts(
                files,
                base_commit="base",
                head_commit="head",
                fetch_source=fetch_source,
            )
            result = analyze_dependencies(
                files,
                ast_files,
                parsed_sources=parsed_sources,
                head_commit="head",
            )

        self.assertEqual(parse_spy.call_count, 4)
        self.assertCountEqual(
            fetch_calls,
            [
                ("src/helper.py", "base"),
                ("src/helper.py", "head"),
                ("src/main.py", "base"),
                ("src/main.py", "head"),
            ],
        )
        main_artifact = next(
            artifact for artifact in parsed_sources
            if artifact.file_path == "src/main.py"
        )
        self.assertTrue(main_artifact.parsed_source.calls)
        node_names = {(node["file_path"], node["name"]) for node in result["dependency_nodes"]}
        self.assertIn(("src/helper.py", "helper"), node_names)
        self.assertIn(("src/main.py", "run"), node_names)
        self.assertEqual(len(result["dependency_edges"]), 2)
        run_id = next(
            node["id"]
            for node in result["dependency_nodes"]
            if node["file_path"] == "src/main.py" and node["name"] == "run"
        )
        helper_id = next(
            node["id"]
            for node in result["dependency_nodes"]
            if node["file_path"] == "src/helper.py" and node["name"] == "helper"
        )
        local_id = next(
            node["id"]
            for node in result["dependency_nodes"]
            if node["file_path"] == "src/main.py" and node["name"] == "local"
        )
        self.assertIn(helper_id, result["direct_callees"][run_id])
        self.assertIn(local_id, result["direct_callees"][run_id])
        self.assertIn(run_id, result["direct_callers"][helper_id])
        self.assertEqual(result["status"], "COMPLETED")

    def test_repository_index_resolves_unchanged_caller_of_changed_symbol(self):
        changed_file = process_changed_file(
            {"filename": "src/service.py", "status": "modified"}
        )
        ast_files, changed_sources = analyze_processed_files_with_artifacts(
            [changed_file],
            base_commit="base",
            head_commit="head",
            fetch_source=lambda _path, sha: (
                "def refresh(value):\n    return value\n"
                if sha == "base"
                else "def refresh(value):\n    return value + 1\n"
            ),
        )
        fetch_calls = []

        def fetch_source(path, sha):
            fetch_calls.append((path, sha))
            return (
                "from service import refresh\n"
                "def handle():\n"
                "    refresh(1)\n"
            )

        repository_sources, index_warnings = build_repository_symbol_index(
            [changed_file],
            head_commit="head",
            fetch_tree=lambda: (
                [
                    {"path": "src/service.py", "type": "blob", "size": 50},
                    {"path": "src/api.py", "type": "blob", "size": 100},
                    {"path": "src/api.py", "type": "blob", "size": 100},
                ],
                False,
            ),
            fetch_source=fetch_source,
        )
        result = analyze_dependencies(
            [changed_file],
            ast_files,
            parsed_sources=changed_sources,
            repository_sources=repository_sources,
            index_warnings=index_warnings,
            head_commit="head",
        )

        service_id = next(
            node["id"]
            for node in result["dependency_nodes"]
            if node["file_path"] == "src/service.py" and node["name"] == "refresh"
        )
        caller_id = next(
            node["id"]
            for node in result["dependency_nodes"]
            if node["file_path"] == "src/api.py" and node["name"] == "handle"
        )
        self.assertEqual(fetch_calls, [("src/api.py", "head")])
        self.assertIn(service_id, result["direct_callees"][caller_id])
        self.assertIn(caller_id, result["direct_callers"][service_id])
        self.assertIn(caller_id, result["transitive_callers"][service_id])
        self.assertEqual(
            result["impact_by_symbol"][service_id]["impacted_files"],
            ["src/api.py"],
        )

    def test_dependency_result_includes_evidence_confidence_modules_and_components(self):
        changed_file = process_changed_file(
            {"filename": "src/auth/auth_service.py", "status": "modified"}
        )
        auth_source = (
            "from users.user_service import find_user\n"
            "def authenticate(user_id):\n"
            "    return find_user(user_id)\n"
        )
        user_source = "def find_user(user_id):\n    return user_id\n"
        ast_files, changed_artifacts = analyze_processed_files_with_artifacts(
            [changed_file],
            base_commit="base",
            head_commit="head",
            fetch_source=lambda _path, sha: (
                auth_source if sha == "head" else "def authenticate(user_id): return user_id\n"
            ),
        )
        repository_artifact = ParsedSourceArtifact(
            file_path="src/users/user_service.py",
            language="Python",
            commit_sha="head",
            parsed_source=parse_source("Python", user_source, ".py"),
            parse_status="success",
        )
        result = analyze_dependencies(
            [changed_file],
            ast_files,
            parsed_sources=changed_artifacts,
            repository_sources=[repository_artifact],
            head_commit="head",
            component_manifest={
                "components": [
                    {"id": "auth", "name": "Authentication", "paths": ["src/auth/**"]},
                    {"id": "users", "name": "Users", "paths": ["src/users/**"]},
                ]
            },
        )

        edge = result["dependency_edges"][0]
        self.assertEqual(edge["confidence"], "MEDIUM")
        self.assertEqual(edge["resolution_method"], "import_module_match")
        self.assertEqual(edge["evidence"]["target_file_path"], "src/users/user_service.py")
        self.assertEqual(edge["evidence"]["import_statement"], "users.user_service")
        self.assertEqual(result["module_relationships"][0]["source"], "module:src/auth")
        self.assertEqual(result["module_relationships"][0]["target"], "module:src/users")
        self.assertEqual(result["component_relationships"][0]["source"], "auth")
        self.assertEqual(result["component_relationships"][0]["target"], "users")

    def test_repository_index_excludes_tests_docs_generated_and_configuration(self):
        changed_file = process_changed_file(
            {"filename": "src/changed.py", "status": "modified"}
        )
        tree_entries = [
            {"path": "src/helper.py", "type": "blob", "size": 50},
            {"path": "src/changed.py", "type": "blob", "size": 50},
            {"path": "tests/test_helper.py", "type": "blob", "size": 50},
            {"path": "docs/guide.md", "type": "blob", "size": 50},
            {"path": "dist/generated.py", "type": "blob", "size": 50},
            {"path": "node_modules/pkg/index.js", "type": "blob", "size": 50},
            {"path": "package.json", "type": "blob", "size": 50},
        ]
        fetched = []

        repository_sources, _warnings = build_repository_symbol_index(
            [changed_file],
            head_commit="head",
            fetch_tree=lambda: (tree_entries, False),
            fetch_source=lambda path, _sha: fetched.append(path) or "def helper(): pass\n",
        )

        self.assertEqual(fetched, ["src/helper.py"])
        self.assertEqual([item.file_path for item in repository_sources], ["src/helper.py"])

    def test_repository_index_prioritizes_changed_directories_and_applies_limits(self):
        changed_file = process_changed_file(
            {"filename": "src/changed.py", "status": "modified"}
        )
        tree_entries = [
            {"path": "lib/other.py", "type": "blob", "size": 5},
            {"path": "src/near.py", "type": "blob", "size": 5},
            {"path": "src/oversized.py", "type": "blob", "size": 11},
            {"path": "src/unknown_size.py", "type": "blob", "size": None},
        ]
        fetched = []

        with (
            patch("app.services.dependency_analysis.MAX_REPOSITORY_INDEX_FILES", 1),
            patch(
                "app.services.dependency_analysis.MAX_REPOSITORY_INDEX_FILE_BYTES",
                10,
            ),
        ):
            repository_sources, warnings = build_repository_symbol_index(
                [changed_file],
                head_commit="head",
                fetch_tree=lambda: (tree_entries, False),
                fetch_source=lambda path, _sha: fetched.append(path)
                or "def helper(): return True\n",
            )

        self.assertEqual(fetched, ["src/near.py"])
        self.assertEqual([item.file_path for item in repository_sources], ["src/near.py"])
        self.assertTrue(any("limited to 1" in warning for warning in warnings))
        self.assertTrue(any("larger than 10 bytes" in warning for warning in warnings))

    def test_repository_index_parses_all_supported_languages_once_per_path(self):
        tree_entries = [
            {"path": "src/helper.py", "type": "blob", "size": 50},
            {"path": "src/helper.ts", "type": "blob", "size": 50},
            {"path": "src/helper.js", "type": "blob", "size": 50},
            {"path": "src/Helper.cs", "type": "blob", "size": 50},
            {"path": "src/helper.py", "type": "blob", "size": 50},
        ]
        source_by_path = {
            "src/helper.py": "def helper():\n    return True\n",
            "src/helper.ts": "export function helper() { return true; }\n",
            "src/helper.js": "export function helper() { return true; }\n",
            "src/Helper.cs": "public class Helper { public void Run() {} }\n",
        }
        fetched = []

        repository_sources, warnings = build_repository_symbol_index(
            [],
            head_commit="head",
            fetch_tree=lambda: (tree_entries, False),
            fetch_source=lambda path, _sha: fetched.append(path) or source_by_path[path],
        )

        self.assertEqual(len(repository_sources), 4)
        self.assertEqual(len(fetched), 4)
        self.assertEqual(
            {artifact.language for artifact in repository_sources},
            {"Python", "TypeScript", "JavaScript", "C#"},
        )
        self.assertTrue(all(artifact.parse_status == "success" for artifact in repository_sources))
        self.assertEqual(warnings, [])

    def test_repository_index_keeps_partial_results_on_source_failures(self):
        tree_entries = [
            {"path": "src/missing.py", "type": "blob", "size": 50},
            {"path": "src/network.py", "type": "blob", "size": 50},
            {"path": "src/broken.py", "type": "blob", "size": 50},
            {"path": "src/valid.py", "type": "blob", "size": 50},
        ]

        def fetch_source(path, _sha):
            if path.endswith("missing.py"):
                return None
            if path.endswith("network.py"):
                raise GitHubServiceError(503, "GitHub API request timed out")
            return "broken" if path.endswith("broken.py") else "def valid(): return True\n"

        original_parse = parse_source

        def parse_with_failure(language, source, extension):
            if source == "broken":
                raise ValueError("parser failure")
            return original_parse(language, source, extension)

        with patch(
            "app.services.dependency_analysis.parse_source",
            side_effect=parse_with_failure,
        ):
            repository_sources, warnings = build_repository_symbol_index(
                [],
                head_commit="head",
                fetch_tree=lambda: (tree_entries, False),
                fetch_source=fetch_source,
            )

        self.assertEqual(
            {artifact.file_path: artifact.parse_status for artifact in repository_sources},
            {
                "src/missing.py": "source_missing",
                "src/network.py": "error",
                "src/broken.py": "error",
                "src/valid.py": "success",
            },
        )
        self.assertTrue(any("GitHub API request timed out" in warning for warning in warnings))
        self.assertTrue(any("parser failure" in warning for warning in warnings))
        result = analyze_dependencies(
            [],
            [],
            parsed_sources=[],
            repository_sources=repository_sources,
            index_warnings=warnings,
            head_commit="head",
        )
        self.assertEqual(result["status"], "PARTIALLY_COMPLETED")
        self.assertEqual(result["dependency_edges"], [])

    def test_repository_tree_failure_returns_explicit_partial_warning(self):
        sources, warnings = build_repository_symbol_index(
            [],
            head_commit="head",
            fetch_tree=lambda: (_ for _ in ()).throw(
                GitHubServiceError(503, "GitHub API request timed out")
            ),
            fetch_source=lambda _path, _sha: self.fail("No source should be fetched"),
        )

        self.assertEqual(sources, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn("GitHub API request timed out", warnings[0])

    def test_dependency_reuses_artifact_after_source_retrieval_failure(self):
        file_info = process_changed_file(
            {"filename": "src/unavailable.py", "status": "modified"}
        )

        def fail_fetch(_path, _sha):
            raise GitHubServiceError(503, "GitHub API request timed out")

        with self.assertLogs("app.services.ast_analysis", level="ERROR"):
            ast_files, parsed_sources = analyze_processed_files_with_artifacts(
                [file_info],
                base_commit="base",
                head_commit="head",
                fetch_source=fail_fetch,
            )
        result = analyze_dependencies(
            [file_info],
            ast_files,
            parsed_sources=parsed_sources,
            head_commit="head",
        )

        self.assertEqual(result["status"], "PARTIALLY_COMPLETED")
        self.assertEqual(result["dependency_nodes"], [])
        self.assertTrue(
            any(
                "src/unavailable.py" in warning
                for warning in result["warnings"]
            )
        )

    def test_identical_method_names_are_not_guessed_across_classes(self):
        file_info = process_changed_file(
            {"filename": "src/cart.py", "status": "modified"}
        )
        source = (
            "class CartA:\n"
            "    def save(self):\n"
            "        return 1\n"
            "class CartB:\n"
            "    def save(self):\n"
            "        return 2\n"
            "def caller():\n"
            "    CartA.save(None)\n"
        )
        ast_files, parsed_sources = analyze_processed_files_with_artifacts(
            [file_info],
            base_commit="base",
            head_commit="head",
            fetch_source=lambda _path, sha: "" if sha == "base" else source,
        )
        result = analyze_dependencies(
            [file_info],
            ast_files,
            parsed_sources=parsed_sources,
            head_commit="head",
        )
        self.assertFalse(result["dependency_edges"])
        ambiguous = next(
            item
            for item in result["unresolved_relationships"]
            if item["reason"] == "ambiguous_callee"
        )
        self.assertEqual(len(ambiguous["candidate_ids"]), 2)

    def test_global_ambiguous_candidates_remain_explicitly_unresolved(self):
        caller_file = process_changed_file(
            {"filename": "src/caller.py", "status": "modified"}
        )
        caller_source = "def caller():\n    target()\n"
        ast_files, changed_sources = analyze_processed_files_with_artifacts(
            [caller_file],
            base_commit="base",
            head_commit="head",
            fetch_source=lambda _path, _sha: caller_source,
        )
        repository_sources, warnings = build_repository_symbol_index(
            [caller_file],
            head_commit="head",
            fetch_tree=lambda: (
                [
                    {"path": "lib/first.py", "type": "blob", "size": 40},
                    {"path": "lib/second.py", "type": "blob", "size": 40},
                ],
                False,
            ),
            fetch_source=lambda _path, _sha: "def target(): return True\n",
        )

        result = analyze_dependencies(
            [caller_file],
            ast_files,
            parsed_sources=changed_sources,
            repository_sources=repository_sources,
            index_warnings=warnings,
            head_commit="head",
        )

        unresolved = next(
            item
            for item in result["unresolved_relationships"]
            if item["target"] == "target"
        )
        expected_candidate_ids = {
            node["id"]
            for node in result["dependency_nodes"]
            if node["name"] == "target"
        }
        self.assertEqual(unresolved["reason"], "ambiguous_callee")
        self.assertEqual(set(unresolved["candidate_ids"]), expected_candidate_ids)
        self.assertFalse(result["dependency_edges"])
        self.assertEqual(result["status"], "PARTIALLY_COMPLETED")

    def test_retrieval_error_for_one_file_does_not_stop_later_files(self):
        files = [
            process_changed_file({"filename": "src/fails.py", "status": "modified"}),
            process_changed_file({"filename": "src/works.py", "status": "added"}),
        ]

        def fetch(path, sha):
            if path.endswith("fails.py"):
                raise RuntimeError("temporary source error")
            return "def works():\n    return True\n"

        with self.assertLogs("app.services.ast_analysis", level="ERROR"):
            results = analyze_processed_files(
                files,
                base_commit="base",
                head_commit="head",
                fetch_source=fetch,
            )
        self.assertEqual(results[0]["parse_status"], "error")
        self.assertEqual(results[1]["parse_status"], "success")
        self.assertEqual(results[1]["symbols"][0]["change_type"], "added")

    @patch("app.services.github_service.requests.get")
    def test_github_service_fetches_recursive_repository_tree(self, mock_get):
        response = MagicMock()
        response.status_code = 200
        response.ok = True
        response.headers = {}
        response.json.return_value = {
            "tree": [{"path": "src/main.py", "type": "blob", "size": 20}],
            "truncated": False,
        }
        mock_get.return_value = response
        service = GitHubService(
            "https://github.com/octocat/ast-demo",
            "github_cloud",
            token="test-token",
        )

        entries, truncated = service.fetch_repository_tree(
            "octocat", "ast-demo", "head-sha"
        )

        self.assertEqual(entries, [{"path": "src/main.py", "type": "blob", "size": 20}])
        self.assertFalse(truncated)
        request = mock_get.call_args
        self.assertEqual(
            request.args[0],
            "https://api.github.com/repos/octocat/ast-demo/git/trees/head-sha",
        )
        self.assertEqual(request.kwargs["params"], {"recursive": "1"})

    @patch("app.services.github_service.requests.get")
    def test_github_service_fetches_raw_file_content_at_a_commit(self, mock_get):
        response = MagicMock()
        response.status_code = 200
        response.ok = True
        response.headers = {}
        response.content = b"def value():\n    return 1\n"
        mock_get.return_value = response
        service = GitHubService(
            "https://github.com/octocat/ast-demo",
            "github_cloud",
            token="test-token",
        )

        content = service.fetch_file_content(
            "octocat",
            "ast-demo",
            "src/name #1.py",
            "commit-sha",
        )

        self.assertIn("return 1", content)
        request = mock_get.call_args
        self.assertEqual(
            request.args[0],
            "https://api.github.com/repos/octocat/ast-demo/contents/src/name%20%231.py",
        )
        self.assertEqual(request.kwargs["params"], {"ref": "commit-sha"})
        self.assertEqual(
            request.kwargs["headers"]["Accept"],
            "application/vnd.github.raw+json",
        )

    @patch("app.services.github_service.requests.get")
    def test_github_service_treats_missing_commit_file_as_missing_source(self, mock_get):
        response = MagicMock()
        response.status_code = 404
        response.ok = False
        response.headers = {}
        mock_get.return_value = response
        service = GitHubService(
            "https://github.com/octocat/ast-demo",
            "github_cloud",
            token="test-token",
        )

        self.assertIsNone(
            service.fetch_file_content(
                "octocat", "ast-demo", "src/missing.py", "commit-sha"
            )
        )

    @patch("app.services.github_analysis_worker.GitHubService")
    def test_pr_import_serializes_dependency_result_and_truncated_index_warning(
        self, github_service_class
    ):
        repository = Repository(
            owner="octocat",
            name="ast-demo",
            url="https://github.com/octocat/ast-demo",
            default_branch="main",
            provider="github_cloud",
        )
        self.db.add(repository)
        self.db.commit()
        self.db.refresh(repository)

        github_service = github_service_class.return_value
        github_service.fetch_pull_request.return_value = {
            "number": 12,
            "base": {"ref": "main", "sha": "base-sha"},
            "head": {"ref": "feature", "sha": "head-sha"},
            "user": {"login": "developer"},
            "merged_at": None,
            "state": "open",
            "title": "Update total",
            "body": "Change total function",
            "created_at": "2026-01-01T00:00:00Z",
        }
        github_service.fetch_commits.return_value = []
        github_service.fetch_changed_files.return_value = [
            {
                "filename": "src/total.py",
                "status": "modified",
                "additions": 1,
                "deletions": 1,
                "patch": "@@",
            }
        ]
        github_service.fetch_diff.return_value = "PR-wide diff"
        github_service.fetch_repository_tree.return_value = (
            [
                {"path": "src/helper_a.py", "type": "blob", "size": 50},
                {"path": "src/helper_b.py", "type": "blob", "size": 50},
            ],
            True,
        )

        def fetch_file_content(_owner, _repo, file_path, sha):
            if file_path in {"src/helper_a.py", "src/helper_b.py"}:
                return "def helper(value):\n    return value\n"
            if sha == "base-sha":
                return "def total(value):\n    return value + 1\n"
            return "def total(value):\n    return helper(value) + 2\n"

        github_service.fetch_file_content.side_effect = fetch_file_content

        response = self.client.post(
            "/analyze-pr",
            json={"repository": "octocat/ast-demo", "pr_number": 12},
        )
        self.assertEqual(response.status_code, 202, response.text)
        github_service_class.assert_not_called()
        accepted = response.json()
        self.assertEqual(accepted["status"], "QUEUED")
        self.assertEqual(accepted["repository"], "octocat/ast-demo")

        worker = GitHubAnalysisWorker(session_factory=self.TestingSessionLocal)
        self.assertEqual(worker._claim_task(), accepted["job_id"])
        worker._process_task(accepted["job_id"])

        status_response = self.client.get(accepted["status_url"])
        self.assertEqual(status_response.status_code, 200, status_response.text)
        self.assertEqual(status_response.json()["status"], "PARTIALLY_COMPLETED")
        self.assertEqual(status_response.json()["progress"], 100)
        self.assertEqual(
            [stage["stage_key"] for stage in status_response.json()["stages"]],
            [
                "pr_import",
                "file_classification",
                "ast_analysis",
                "repository_indexing",
                "dependency_analysis",
                "finalization",
            ],
        )

        results_response = self.client.get(accepted["results_url"])
        self.assertEqual(results_response.status_code, 200, results_response.text)
        data = results_response.json()["analysis"]
        dependency_result = data["dependency_analysis"]
        ast_result = data["ast_analysis"]
        self.assertEqual(data["status"], "PARTIALLY_COMPLETED")
        self.assertEqual(dependency_result["status"], "PARTIALLY_COMPLETED")
        self.assertTrue(dependency_result["symbol_registry"])
        self.assertTrue(
            any(
                "truncated repository tree" in warning
                for warning in dependency_result["warnings"]
            )
        )
        ambiguous = next(
            item
            for item in dependency_result["unresolved_relationships"]
            if item["target"] == "helper"
        )
        self.assertEqual(ambiguous["reason"], "ambiguous_callee")
        self.assertEqual(len(ambiguous["candidate_ids"]), 2)
        self.assertEqual(ast_result["analysis_job_id"], data["analysis_job_id"])
        self.assertEqual(ast_result["base_commit"], "base-sha")
        self.assertEqual(ast_result["head_commit"], "head-sha")
        self.assertEqual(ast_result["files"][0]["parse_status"], "success")
        self.assertEqual(
            ast_result["files"][0]["symbols"][0]["change_type"],
            "modified",
        )
        self.assertTrue(
            results_response.json()["stages"]["repository_indexing"]["files"]
        )

        symbol_id = dependency_result["changed_symbols"][0]["node_id"]
        graph_response = self.client.get(f"/analysis-jobs/{accepted['job_id']}/dependencies")
        self.assertEqual(graph_response.status_code, 200, graph_response.text)
        self.assertTrue(graph_response.json()["dependency_nodes"])
        persisted_nodes = self.db.query(GitHubDependencyGraphNode).filter(
            GitHubDependencyGraphNode.task_id == accepted["job_id"]
        ).count()
        persisted_edges = self.db.query(GitHubDependencyGraphEdge).filter(
            GitHubDependencyGraphEdge.task_id == accepted["job_id"]
        ).count()
        persisted_impacts = self.db.query(GitHubDependencyImpactMetric).filter(
            GitHubDependencyImpactMetric.task_id == accepted["job_id"]
        ).count()
        self.assertGreater(persisted_nodes, 0)
        self.assertGreater(persisted_edges, 0)
        self.assertGreater(persisted_impacts, 0)
        impact_response = self.client.get(
            f"/analysis-jobs/{accepted['job_id']}/dependencies/impact",
            params={"symbol_id": symbol_id},
        )
        self.assertEqual(impact_response.status_code, 200, impact_response.text)
        traversal_response = self.client.get(
            f"/analysis-jobs/{accepted['job_id']}/dependencies/traverse",
            params={"symbol_id": symbol_id, "direction": "callees", "max_depth": 3},
        )
        self.assertEqual(traversal_response.status_code, 200, traversal_response.text)
        self.assertLessEqual(
            max(traversal_response.json()["depth_by_symbol"].values()),
            3,
        )
        ambiguity_response = self.client.get(
            f"/analysis-jobs/{accepted['job_id']}/dependencies/ambiguities"
        )
        self.assertEqual(ambiguity_response.status_code, 200, ambiguity_response.text)
        self.assertTrue(ambiguity_response.json()["ambiguous"])
        modules_response = self.client.get(
            f"/analysis-jobs/{accepted['job_id']}/dependencies/modules"
        )
        self.assertEqual(modules_response.status_code, 200, modules_response.text)
        metrics_response = self.client.get(
            f"/analysis-jobs/{accepted['job_id']}/dependencies/metrics",
            params={"symbol_id": symbol_id},
        )
        self.assertEqual(metrics_response.status_code, 200, metrics_response.text)

    @patch("app.services.github_analysis_worker.GitHubService")
    def test_deleted_symbol_impact_uses_base_commit_callers(self, github_service_class):
        repository = Repository(
            owner="octocat",
            name="delete-demo",
            url="https://github.com/octocat/delete-demo",
            default_branch="main",
            provider="github_cloud",
        )
        self.db.add(repository)
        self.db.commit()
        self.db.refresh(repository)

        service = github_service_class.return_value
        service.fetch_pull_request.return_value = {
            "number": 22,
            "base": {"ref": "main", "sha": "base-sha"},
            "head": {"ref": "feature", "sha": "head-sha"},
            "user": {"login": "developer"},
            "merged_at": None,
            "state": "open",
            "title": "Remove old API",
            "body": "Delete obsolete function",
            "created_at": "2026-01-01T00:00:00Z",
        }
        service.fetch_commits.return_value = []
        service.fetch_changed_files.return_value = [
            {
                "filename": "src/service.py",
                "status": "modified",
                "additions": 1,
                "deletions": 2,
                "patch": "@@",
            }
        ]
        service.fetch_diff.return_value = "PR-wide diff"
        service.fetch_repository_tree.return_value = (
            [
                {"path": "src/service.py", "type": "blob", "size": 80},
                {"path": "src/api.py", "type": "blob", "size": 80},
            ],
            False,
        )

        def fetch_source(_owner, _repo, file_path, sha):
            if file_path == "src/service.py":
                return (
                    "def removed():\n    return True\n"
                    if sha == "base-sha"
                    else "def kept():\n    return True\n"
                )
            return (
                "from service import removed\n"
                "def handle():\n    return removed()\n"
            )

        service.fetch_file_content.side_effect = fetch_source
        response = self.client.post(
            "/analyze-pr",
            json={"repository": "octocat/delete-demo", "pr_number": 22},
        )
        self.assertEqual(response.status_code, 202, response.text)
        job_id = response.json()["job_id"]
        worker = GitHubAnalysisWorker(session_factory=self.TestingSessionLocal)
        self.assertEqual(worker._claim_task(), job_id)
        worker._process_task(job_id)

        results = self.client.get(f"/analysis-jobs/{job_id}/results").json()
        dependency = results["analysis"]["dependency_analysis"]
        deleted_impact = dependency["deleted_symbol_impacts"][0]
        self.assertEqual(deleted_impact["symbol"]["name"], "removed")
        self.assertEqual(deleted_impact["impact"]["impacted_symbol_count"], 1)
        self.assertEqual(deleted_impact["caller_nodes"][0]["name"], "handle")
        self.assertGreater(
            self.db.query(GitHubDependencyGraphNode).filter(
                GitHubDependencyGraphNode.task_id == job_id,
                GitHubDependencyGraphNode.snapshot == "base",
            ).count(),
            0,
        )
        self.assertTrue(
            self.db.query(GitHubDependencyImpactMetric).filter(
                GitHubDependencyImpactMetric.task_id == job_id,
                GitHubDependencyImpactMetric.snapshot == "base",
            ).first()
        )
        evidence = deleted_impact["relationships"][0]
        evidence_response = self.client.get(
            f"/analysis-jobs/{job_id}/dependencies/evidence",
            params={"edge_id": evidence["id"]},
        )
        self.assertEqual(evidence_response.status_code, 200, evidence_response.text)
        self.assertEqual(evidence_response.json()["evidence"]["statement"], "removed()")
        impact_response = self.client.get(
            f"/analysis-jobs/{job_id}/dependencies/impact",
            params={"symbol_id": deleted_impact["symbol"]["node_id"]},
        )
        self.assertEqual(impact_response.status_code, 200, impact_response.text)
        traversal = self.client.get(
            f"/analysis-jobs/{job_id}/dependencies/traverse",
            params={
                "symbol_id": deleted_impact["symbol"]["node_id"],
                "direction": "callers",
                "max_depth": 2,
            },
        )
        self.assertEqual(traversal.status_code, 200, traversal.text)
        self.assertIn(
            "src/api.py",
            [node["file_path"] for node in traversal.json()["nodes"]],
        )

    @patch("app.services.github_analysis_worker.GitHubService")
    def test_queued_job_records_github_import_failure(self, github_service_class):
        repository = Repository(
            owner="octocat",
            name="ast-demo",
            url="https://github.com/octocat/ast-demo",
            default_branch="main",
            provider="github_cloud",
        )
        self.db.add(repository)
        self.db.commit()

        response = self.client.post(
            "/analyze-pr",
            json={"repository": "octocat/ast-demo", "pr_number": 19},
        )
        self.assertEqual(response.status_code, 202, response.text)
        accepted = response.json()
        github_service_class.return_value.fetch_pull_request.side_effect = (
            GitHubServiceError(503, "GitHub API request timed out")
        )

        worker = GitHubAnalysisWorker(session_factory=self.TestingSessionLocal)
        self.assertEqual(worker._claim_task(), accepted["job_id"])
        with self.assertLogs("app.services.github_analysis_worker", level="ERROR"):
            worker._process_task(accepted["job_id"])

        status_response = self.client.get(accepted["status_url"])
        self.assertEqual(status_response.status_code, 200, status_response.text)
        status_data = status_response.json()
        self.assertEqual(status_data["status"], "FAILED")
        self.assertIn("GitHub API request timed out", status_data["errors"])
        self.assertEqual(status_data["stages"][0]["stage_key"], "pr_import")
        self.assertEqual(status_data["stages"][0]["status"], "FAILED")

    def test_worker_reclaims_expired_task_lease(self):
        repository = Repository(
            owner="octocat",
            name="ast-demo",
            url="https://github.com/octocat/ast-demo",
            default_branch="main",
            provider="github_cloud",
        )
        self.db.add(repository)
        self.db.flush()
        task = GitHubAnalysisTask(
            id="expired-lease-job",
            repository_id=repository.id,
            pr_number=20,
            status="RUNNING",
            worker_id="previous-worker",
            attempt_count=1,
            lease_expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
        )
        self.db.add(task)
        self.db.commit()

        worker = GitHubAnalysisWorker(session_factory=self.TestingSessionLocal)
        self.assertEqual(worker._claim_task(), task.id)
        self.db.refresh(task)
        self.assertEqual(task.worker_id, worker.worker_id)
        self.assertEqual(task.attempt_count, 2)

    def test_pipeline_preserves_partial_result_when_ast_parsing_fails(self):
        repository = Repository(
            owner="octocat",
            name="ast-demo",
            url="https://github.com/octocat/ast-demo",
            default_branch="main",
            provider="github_cloud",
        )
        self.db.add(repository)
        self.db.commit()
        self.db.refresh(repository)

        service = MagicMock()
        service.fetch_pull_request.return_value = {
            "number": 13,
            "base": {"ref": "main", "sha": "base-sha"},
            "head": {"ref": "feature", "sha": "head-sha"},
            "user": {"login": "developer"},
            "merged_at": None,
            "state": "open",
            "title": "Update total",
            "body": "Change total function",
            "created_at": "2026-01-01T00:00:00Z",
        }
        service.fetch_commits.return_value = []
        service.fetch_changed_files.return_value = [
            {
                "filename": "src/total.py",
                "status": "modified",
                "additions": 1,
                "deletions": 1,
                "patch": "@@",
            }
        ]
        service.fetch_diff.return_value = "PR-wide diff"
        service.fetch_repository_tree.return_value = ([], False)
        def fetch_file_content(_owner, _repo, _path, sha):
            if sha == "base-sha":
                return "def total(value):\n    return value + 1\n"
            return "def total(value):\n    return value + 2\n"

        service.fetch_file_content.side_effect = fetch_file_content
        with patch(
            "app.services.ast_analysis.parse_source",
            side_effect=ValueError("test parser failure"),
        ):
            result = run_github_pr_pipeline(self.db, repository, 13, service)

        self.assertEqual(result["status"], "PARTIALLY_COMPLETED")
        self.assertEqual(
            result["dependency_analysis"]["status"],
            "PARTIALLY_COMPLETED",
        )
        self.assertTrue(
            any(
                "src/total.py" in warning
                for warning in result["warnings"]
            )
        )

    def test_pipeline_reports_repository_tree_failure_as_partial_result(self):
        repository = Repository(
            owner="octocat",
            name="ast-demo",
            url="https://github.com/octocat/ast-demo",
            default_branch="main",
            provider="github_cloud",
        )
        self.db.add(repository)
        self.db.commit()
        self.db.refresh(repository)

        service = MagicMock()
        service.fetch_pull_request.return_value = {
            "number": 14,
            "base": {"ref": "main", "sha": "base-sha"},
            "head": {"ref": "feature", "sha": "head-sha"},
            "user": {"login": "developer"},
            "merged_at": None,
            "state": "open",
            "title": "Add execute",
            "body": "Add execute function",
            "created_at": "2026-01-01T00:00:00Z",
        }
        service.fetch_commits.return_value = []
        service.fetch_changed_files.return_value = [
            {
                "filename": "src/execute.py",
                "status": "added",
                "additions": 1,
                "deletions": 0,
                "patch": "@@",
            }
        ]
        service.fetch_diff.return_value = "PR-wide diff"
        service.fetch_repository_tree.side_effect = GitHubServiceError(
            503, "GitHub API request timed out"
        )
        service.fetch_file_content.return_value = "def execute(): return True\n"

        result = run_github_pr_pipeline(self.db, repository, 14, service)

        self.assertEqual(result["status"], "PARTIALLY_COMPLETED")
        self.assertEqual(
            result["dependency_analysis"]["status"],
            "PARTIALLY_COMPLETED",
        )
        self.assertTrue(
            any("GitHub API request timed out" in warning for warning in result["warnings"])
        )

    @patch("app.services.github_service.requests.get")
    def test_changed_files_normal_and_multi_page_retrieval(self, mock_get):
        normal = MagicMock()
        normal.status_code = 200
        normal.ok = True
        normal.headers = {}
        normal.json.return_value = [{"filename": "src/a.py", "status": "modified"}]
        mock_get.return_value = normal
        service = GitHubService(
            "https://github.com/octocat/ast-demo",
            "github_cloud",
            token="test-token",
        )
        self.assertEqual(
            len(service.fetch_changed_files("octocat", "ast-demo", 1)),
            1,
        )

        page_one = MagicMock()
        page_one.status_code = 200
        page_one.ok = True
        page_one.headers = {}
        page_one.json.return_value = [
            {"filename": f"src/file_{index}.py", "status": "modified"}
            for index in range(100)
        ]
        page_two = MagicMock()
        page_two.status_code = 200
        page_two.ok = True
        page_two.headers = {}
        page_two.json.return_value = []
        mock_get.side_effect = [page_one, page_two]
        files = service.fetch_changed_files("octocat", "ast-demo", 2)
        status = service.get_changed_file_retrieval_status()
        self.assertEqual(len(files), 100)
        self.assertTrue(status["complete"])
        self.assertFalse(status["capped"])

    @patch("app.services.github_service.requests.get")
    def test_changed_files_retrieval_cap_is_detected(self, mock_get):
        pages = []
        for _page in range(3):
            response = MagicMock()
            response.status_code = 200
            response.ok = True
            response.headers = {}
            response.json.return_value = [
                {"filename": f"src/file_{index}.py", "status": "modified"}
                for index in range(100)
            ]
            pages.append(response)
        mock_get.side_effect = pages
        service = GitHubService(
            "https://github.com/octocat/ast-demo",
            "github_cloud",
            token="test-token",
        )
        files = service.fetch_changed_files("octocat", "ast-demo", 15)
        status = service.get_changed_file_retrieval_status()
        self.assertEqual(len(files), 300)
        self.assertTrue(status["capped"])

    def test_duplicate_changed_files_are_normalized_and_deduplicated(self):
        from app.services.pipeline_orchestrator import validate_pull_request_data

        validated = validate_pull_request_data(
            {
                "number": 20,
                "base": {"ref": "main", "sha": "base-sha"},
                "head": {"ref": "feature", "sha": "head-sha"},
                "user": {"login": "developer"},
                "merged_at": None,
                "state": "open",
                "title": "Duplicate files",
                "created_at": "2026-01-01T00:00:00Z",
                "changed_files": 1,
            },
            [],
            [
                {
                    "filename": "./src\\\\service.py",
                    "previous_filename": "src/old.py",
                    "status": "modified",
                    "additions": 2,
                    "deletions": 1,
                    "patch": "@@ first",
                },
                {
                    "filename": "src/service.py",
                    "previous_filename": None,
                    "status": "renamed",
                    "additions": 3,
                    "deletions": 1,
                    "patch": "@@ second",
                },
            ],
            20,
            "diff",
        )
        self.assertEqual(len(validated["file_changes"]), 1)
        file_change = validated["file_changes"][0]
        self.assertEqual(file_change["file_path"], "src/service.py")
        self.assertEqual(file_change["previous_filename"], "src/old.py")
        self.assertEqual(file_change["change_type"], "renamed")
        self.assertEqual(file_change["lines_added"], 3)

    def test_reimport_is_idempotent_and_preserves_existing_relationships(self):
        repository = Repository(
            owner="octocat",
            name="ast-demo",
            url="https://github.com/octocat/ast-demo",
            default_branch="main",
            provider="github_cloud",
        )
        self.db.add(repository)
        self.db.flush()
        commit = GitHubCommit(
            repository_id=repository.id,
            commit_sha="old-sha",
            author="developer",
            message="existing commit",
            timestamp=datetime.now(timezone.utc),
        )
        pull_request = PullRequest(
            repository_id=repository.id,
            pr_number=21,
            title="Existing title",
            description="Existing description",
            author="developer",
            status="open",
            base_branch="main",
            head_branch="feature",
            created_at=datetime.now(timezone.utc),
            diff="old diff",
        )
        pull_request.commits.append(commit)
        pull_request.file_changes.append(
            FileChange(
                file_path="src/old.py",
                change_type="modified",
                lines_added=1,
                lines_deleted=1,
            )
        )
        self.db.add(pull_request)
        self.db.commit()

        service = MagicMock()
        service.fetch_pull_request.return_value = {
            "number": 21,
            "base": {"ref": "main", "sha": "base-sha"},
            "head": {"ref": "feature", "sha": "head-sha"},
            "user": {"login": "developer"},
            "merged_at": None,
            "state": "open",
            "title": "Updated title",
            "body": "Updated description",
            "created_at": "2026-01-01T00:00:00Z",
            "changed_files": 2,
        }
        service.fetch_commits.return_value = []
        service.fetch_changed_files.return_value = [
            {"filename": "src/service.py", "status": "modified", "additions": 2, "deletions": 1},
            {"filename": "./src/service.py", "status": "modified", "additions": 2, "deletions": 1},
        ]
        service.fetch_diff.return_value = "new diff"
        service.fetch_repository_tree.return_value = ([], False)
        service.fetch_file_content.return_value = "def service():\n    return True\n"
        service.get_changed_file_retrieval_status.return_value = {
            "retrieved": 2,
            "complete": True,
            "capped": False,
        }

        first = run_github_pr_pipeline(self.db, repository, 21, service)
        second = run_github_pr_pipeline(self.db, repository, 21, service)

        self.assertEqual(first["status"], "COMPLETED")
        self.assertEqual(second["status"], "COMPLETED")
        refreshed = self.db.query(PullRequest).filter(
            PullRequest.repository_id == repository.id,
            PullRequest.pr_number == 21,
        ).first()
        self.assertEqual(refreshed.title, "Updated title")
        self.assertEqual(refreshed.description, "Updated description")
        self.assertEqual(len(refreshed.file_changes), 1)
        self.assertEqual(refreshed.file_changes[0].file_path, "src/service.py")

    def test_exactly_300_with_metadata_300_reports_cap_warning(self):
        from app.services.pipeline_orchestrator import _get_changed_file_completeness_warnings

        files = [
            {"filename": f"src/file_{index}.py", "status": "modified"}
            for index in range(300)
        ]
        warnings = _get_changed_file_completeness_warnings(
            {"changed_files": 300},
            files,
            lambda: {"retrieved": 300, "complete": True, "capped": True},
        )

        self.assertTrue(any("300-file limit" in warning for warning in warnings))
        self.assertTrue(any("completeness cannot be guaranteed" in warning for warning in warnings))

    def test_exactly_300_with_metadata_over_300_reports_cap_warning(self):
        from app.services.pipeline_orchestrator import _get_changed_file_completeness_warnings

        files = [
            {"filename": f"src/file_{index}.py", "status": "modified"}
            for index in range(300)
        ]
        warnings = _get_changed_file_completeness_warnings(
            {"changed_files": 301},
            files,
            lambda: {"retrieved": 300, "complete": True, "capped": True},
        )

        self.assertTrue(any("300-file limit" in warning for warning in warnings))
        self.assertTrue(any("301" in warning and "300" in warning for warning in warnings))

    def test_fewer_than_300_complete_pagination_has_no_completeness_warning(self):
        from app.services.pipeline_orchestrator import _get_changed_file_completeness_warnings

        files = [
            {"filename": f"src/file_{index}.py", "status": "modified"}
            for index in range(250)
        ]
        warnings = _get_changed_file_completeness_warnings(
            {"changed_files": 250},
            files,
            lambda: {"retrieved": 250, "complete": True, "capped": False},
        )

        self.assertEqual(warnings, [])

    def test_incomplete_pagination_reports_explicit_warning(self):
        from app.services.pipeline_orchestrator import _get_changed_file_completeness_warnings

        files = [
            {"filename": f"src/file_{index}.py", "status": "modified"}
            for index in range(100)
        ]
        warnings = _get_changed_file_completeness_warnings(
            {"changed_files": 250},
            files,
            lambda: {"retrieved": 100, "complete": False, "capped": False},
        )

        self.assertTrue(any("250" in warning and "100" in warning for warning in warnings))
        self.assertTrue(any("stopped before" in warning for warning in warnings))

    def test_completeness_mismatch_and_cap_produce_partial_status(self):
        repository = Repository(
            owner="octocat",
            name="ast-demo",
            url="https://github.com/octocat/ast-demo",
            default_branch="main",
            provider="github_cloud",
        )
        self.db.add(repository)
        self.db.commit()
        self.db.refresh(repository)
        service = MagicMock()
        service.fetch_pull_request.return_value = {
            "number": 22,
            "base": {"ref": "main", "sha": "base-sha"},
            "head": {"ref": "feature", "sha": "head-sha"},
            "user": {"login": "developer"},
            "merged_at": None,
            "state": "open",
            "title": "Incomplete",
            "created_at": "2026-01-01T00:00:00Z",
            "changed_files": 301,
        }
        service.fetch_commits.return_value = []
        service.fetch_changed_files.return_value = [
            {"filename": f"src/file_{index}.py", "status": "modified"}
            for index in range(300)
        ]
        service.fetch_diff.return_value = "partial diff"
        service.fetch_repository_tree.return_value = ([], False)
        service.fetch_file_content.return_value = "def value():\n    return True\n"
        service.get_changed_file_retrieval_status.return_value = {
            "retrieved": 300,
            "complete": True,
            "capped": True,
        }
        result = run_github_pr_pipeline(self.db, repository, 22, service)
        self.assertEqual(result["status"], "PARTIALLY_COMPLETED")
        self.assertTrue(any("301" in warning and "300" in warning for warning in result["warnings"]))
        self.assertTrue(any("300-file limit" in warning for warning in result["warnings"]))

    def test_persistence_failure_rolls_back_existing_pr_and_file_changes(self):
        repository = Repository(
            owner="octocat",
            name="ast-demo",
            url="https://github.com/octocat/ast-demo",
            default_branch="main",
            provider="github_cloud",
        )
        self.db.add(repository)
        self.db.flush()
        pull_request = PullRequest(
            repository_id=repository.id,
            pr_number=23,
            title="Preserved title",
            description="Preserved",
            author="developer",
            status="open",
            base_branch="main",
            head_branch="feature",
            created_at=datetime.now(timezone.utc),
            diff="preserved diff",
        )
        pull_request.file_changes.append(
            FileChange(
                file_path="src/preserved.py",
                change_type="modified",
                lines_added=4,
                lines_deleted=2,
            )
        )
        self.db.add(pull_request)
        self.db.commit()
        service = MagicMock()
        service.fetch_pull_request.return_value = {
            "number": 23,
            "base": {"ref": "main", "sha": "base-sha"},
            "head": {"ref": "feature", "sha": "head-sha"},
            "user": {"login": "developer"},
            "merged_at": None,
            "state": "open",
            "title": "Should roll back",
            "created_at": "2026-01-01T00:00:00Z",
            "changed_files": 1,
        }
        service.fetch_commits.return_value = []
        service.fetch_changed_files.return_value = [
            {"filename": "src/new.py", "status": "added", "additions": 1, "deletions": 0}
        ]
        service.fetch_diff.return_value = "new diff"
        service.fetch_repository_tree.return_value = ([], False)
        service.fetch_file_content.return_value = "def new():\n    return True\n"
        original_commit = self.db.commit
        commit_count = 0

        def fail_import_commit():
            nonlocal commit_count
            commit_count += 1
            if commit_count == 2:
                raise IntegrityError("insert", {}, Exception("duplicate"))
            original_commit()

        with patch.object(self.db, "commit", side_effect=fail_import_commit):
            with self.assertRaises(GitHubServiceError) as raised:
                run_github_pr_pipeline(self.db, repository, 23, service)
        self.assertEqual(raised.exception.status_code, 409)
        preserved = self.db.query(PullRequest).filter(
            PullRequest.repository_id == repository.id,
            PullRequest.pr_number == 23,
        ).first()
        self.assertEqual(preserved.title, "Preserved title")
        self.assertEqual(preserved.diff, "preserved diff")
        self.assertEqual([item.file_path for item in preserved.file_changes], ["src/preserved.py"])


if __name__ == "__main__":
    unittest.main()
