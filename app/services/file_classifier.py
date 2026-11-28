"""Classify and normalize changed-file metadata for later analysis stages."""

from pathlib import PurePosixPath
from typing import Any, Dict, Iterable, Mapping, Optional


_LANGUAGES = {
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".cs": "C#",
    ".py": "Python",
}

_DEPENDENCY_FILENAMES = {
    "package.json",
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "requirements.txt",
    "pyproject.toml",
    "pipfile",
    "pipfile.lock",
    "poetry.lock",
    "uv.lock",
}

_CONFIG_EXTENSIONS = {
    ".cfg",
    ".conf",
    ".ini",
    ".json",
    ".properties",
    ".toml",
    ".xml",
    ".yaml",
    ".yml",
}
_DOCUMENTATION_EXTENSIONS = {".md", ".rst", ".txt"}
_BINARY_EXTENSIONS = {
    ".7z",
    ".a",
    ".apk",
    ".bmp",
    ".bz2",
    ".class",
    ".dmg",
    ".doc",
    ".docx",
    ".dylib",
    ".eot",
    ".exe",
    ".gif",
    ".gz",
    ".ico",
    ".jar",
    ".jpeg",
    ".jpg",
    ".mp3",
    ".mp4",
    ".pdf",
    ".png",
    ".ppt",
    ".pptx",
    ".rar",
    ".so",
    ".svg",
    ".tar",
    ".wasm",
    ".webp",
    ".woff",
    ".woff2",
    ".xls",
    ".xlsx",
    ".zip",
}
_GENERATED_DIRECTORIES = {
    ".git",
    ".next",
    ".nuxt",
    "__pycache__",
    "bin",
    "build",
    "coverage",
    "dist",
    "node_modules",
    "obj",
    "target",
}
_GENERATED_SUFFIXES = (
    ".bundle.js",
    ".bundle.css",
    ".designer.cs",
    ".generated.cs",
    ".generated.js",
    ".generated.jsx",
    ".generated.ts",
    ".generated.tsx",
    ".g.cs",
    ".min.js",
    ".min.css",
    ".min.ts",
    ".min.jsx",
    ".min.tsx",
)
_GENERATED_EXTENSIONS = {".dll", ".ilk", ".map", ".obj", ".o", ".pdb", ".pyc", ".pyo"}
_TEST_DIRECTORIES = {"test", "tests", "__tests__"}
_CONFIG_FILENAMES = {
    ".editorconfig",
    ".dockerignore",
    ".gitignore",
    ".npmrc",
    ".nvmrc",
    "dockerfile",
}
_CONFIG_PREFIXES = (
    ".babelrc",
    ".env",
    ".eslintrc",
    "appsettings.",
    "babel.config.",
    "docker-compose.",
    "eslint.config.",
    "jest.config.",
    "next.config.",
    "nuxt.config.",
    "postcss.config.",
    "prettier.config.",
    ".prettierrc",
    "tsconfig.",
    "vite.config.",
    "webpack.config.",
)


def classify_file(path: str) -> Dict[str, Any]:
    """Return file category, language, AST eligibility, and exclusion metadata."""
    normalized_path = path.replace("\\", "/")
    path_parts = PurePosixPath(normalized_path).parts
    file_name = PurePosixPath(normalized_path).name
    lower_name = file_name.lower()
    extension = PurePosixPath(normalized_path).suffix.lower()
    lower_parts = {part.lower() for part in path_parts[:-1]}
    language = _LANGUAGES.get(extension)

    generated_directory = bool(lower_parts & _GENERATED_DIRECTORIES)
    generated_file = (
        lower_name.endswith(_GENERATED_SUFFIXES)
        or extension in _GENERATED_EXTENSIONS
    )
    if generated_directory or generated_file:
        classification = "generated"
        exclusion_reason = "generated_directory" if generated_directory else "generated_file"
    elif extension in _BINARY_EXTENSIONS:
        classification = "binary"
        exclusion_reason = "binary_file"
    else:
        exclusion_reason = None
        if (
            lower_name in _DEPENDENCY_FILENAMES
            or extension in {".csproj", ".sln"}
            or (lower_name.startswith("requirements-") and extension == ".txt")
        ):
            classification = "dependency"
        elif lower_name.startswith("readme") or extension in _DOCUMENTATION_EXTENSIONS:
            classification = "documentation"
        elif (
            lower_name in _CONFIG_FILENAMES
            or lower_name.startswith(_CONFIG_PREFIXES)
            or lower_name == ".env"
            or extension in _CONFIG_EXTENSIONS
            or lower_name.endswith(
                (".config.js", ".config.ts", ".config.cjs", ".config.mjs", ".config.jsx", ".config.tsx")
            )
        ):
            classification = "configuration"
        elif language is not None and _is_test_file(lower_name, extension, lower_parts):
            classification = "test"
        elif language is not None:
            classification = "source_code"
        else:
            classification = "unsupported"

    excluded = exclusion_reason is not None
    return {
        "language": language,
        "classification": classification,
        "is_ast_eligible": language is not None
        and classification in {"source_code", "test"}
        and not excluded,
        "is_excluded": excluded,
        "exclusion_reason": exclusion_reason,
    }


def process_changed_file(changed_file: Any) -> Dict[str, Any]:
    """Normalize one GitHub changed-file mapping or persisted FileChange object."""
    file_path = _as_string(_get_value(changed_file, "file_path", "filename"))
    classification = classify_file(file_path)
    patch = _get_value(changed_file, "patch", "diff")
    if not isinstance(patch, str):
        patch = None

    change_type = _as_string(_get_value(changed_file, "change_type", "status"))
    status_aliases = {"removed": "deleted"}
    change_type = status_aliases.get(change_type.lower(), change_type.lower()) or "unknown"

    previous_filename = _get_value(changed_file, "previous_filename")
    if not isinstance(previous_filename, str):
        previous_filename = None

    normalized_path = file_path.replace("\\", "/")
    path = PurePosixPath(normalized_path)
    return {
        "file_path": file_path,
        "file_name": path.name,
        "file_extension": path.suffix.lower(),
        "previous_filename": previous_filename,
        "change_type": change_type,
        "additions": _non_negative_int(_get_value(changed_file, "additions", "lines_added")),
        "deletions": _non_negative_int(_get_value(changed_file, "deletions", "lines_deleted")),
        "patch": patch,
        **classification,
    }


def process_changed_files(changed_files: Iterable[Any]) -> list[Dict[str, Any]]:
    """Normalize and classify each changed-file record without parsing source code."""
    return [process_changed_file(changed_file) for changed_file in changed_files]


def _is_test_file(file_name: str, extension: str, parent_directories: set[str]) -> bool:
    if parent_directories & _TEST_DIRECTORIES:
        return True
    if extension == ".py":
        return file_name.startswith("test_") or file_name.endswith("_test.py")
    if extension in {".ts", ".tsx", ".js", ".jsx"}:
        return file_name.endswith((".test" + extension, ".spec" + extension))
    if extension == ".cs":
        return file_name.endswith(("tests.cs", "test.cs"))
    return False


def _get_value(source: Any, *names: str) -> Any:
    for name in names:
        if isinstance(source, Mapping):
            value = source.get(name)
        else:
            value = getattr(source, name, None)
        if value is not None:
            return value
    return None


def _as_string(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _non_negative_int(value: Any) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return 0
