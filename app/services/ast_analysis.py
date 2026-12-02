"""Compare Tree-sitter structures for files changed by a pull request."""

import logging
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Callable, Dict, Iterable, Optional

from app.services.ast_parsers import ParsedSource, parse_source
from app.services.file_classifier import classify_file


logger = logging.getLogger(__name__)
SourceFetcher = Callable[[str, str], Optional[str]]


@dataclass
class ParsedSourceArtifact:
    file_path: str
    language: Optional[str]
    commit_sha: Optional[str]
    parsed_source: Optional[ParsedSource]
    parse_status: str
    error: Optional[str] = None
    base_commit_sha: Optional[str] = None
    base_parsed_source: Optional[ParsedSource] = None


class MissingSourceError(Exception):
    """Raised when a required file version is absent at its PR commit."""


def analyze_processed_files(
    processed_files: Iterable[Dict[str, Any]],
    *,
    base_commit: Optional[str],
    head_commit: Optional[str],
    fetch_source: SourceFetcher,
) -> list[Dict[str, Any]]:
    """Analyze changed files independently so one retrieval or parse error is isolated."""
    results, _ = analyze_processed_files_with_artifacts(
        processed_files,
        base_commit=base_commit,
        head_commit=head_commit,
        fetch_source=fetch_source,
    )
    return results


def analyze_processed_files_with_artifacts(
    processed_files: Iterable[Dict[str, Any]],
    *,
    base_commit: Optional[str],
    head_commit: Optional[str],
    fetch_source: SourceFetcher,
    progress_callback: Optional[Callable[[int, int], None]] = None,
) -> tuple[list[Dict[str, Any]], list[ParsedSourceArtifact]]:
    """Return AST results and the head-version parser outputs used to produce them."""
    files = list(processed_files)
    analyzed = []
    for index, file_info in enumerate(files, start=1):
        analyzed.append(
            _analyze_file(
                file_info,
                base_commit=base_commit,
                head_commit=head_commit,
                fetch_source=fetch_source,
            )
        )
        if progress_callback is not None:
            progress_callback(index, len(files))
    return (
        [result for result, _artifact in analyzed],
        [artifact for _result, artifact in analyzed],
    )


def _analyze_file(
    file_info: Dict[str, Any],
    *,
    base_commit: Optional[str],
    head_commit: Optional[str],
    fetch_source: SourceFetcher,
) -> tuple[Dict[str, Any], ParsedSourceArtifact]:
    result = {
        "file_path": file_info["file_path"],
        "previous_filename": file_info.get("previous_filename"),
        "language": file_info.get("language"),
        "change_type": file_info.get("change_type", "unknown"),
        "parse_status": "skipped",
        "symbols": [],
        "imports": [],
        "error": None,
    }
    artifact = ParsedSourceArtifact(
        file_path=file_info["file_path"],
        language=file_info.get("language"),
        commit_sha=head_commit,
        parsed_source=None,
        parse_status="skipped",
        base_commit_sha=base_commit,
    )

    if not file_info.get("is_ast_eligible") or file_info.get("is_excluded"):
        result["error"] = (
            file_info.get("exclusion_reason")
            or "File is not eligible for AST analysis"
        )
        artifact.error = result["error"]
        return result, artifact

    file_path = file_info["file_path"]
    change_type = str(file_info.get("change_type", "unknown")).lower()
    base_path = file_info.get("previous_filename") or file_path
    base_language = file_info.get("language")
    base_extension = file_info.get("file_extension", "")
    if base_path != file_path:
        previous_file = classify_file(base_path)
        base_language = previous_file.get("language") or base_language
        base_extension = PurePosixPath(base_path.replace("\\", "/")).suffix.lower()
    base_required = change_type not in {"added"}
    head_required = change_type not in {"deleted", "removed"}

    try:
        base_source = None
        if base_required:
            if not base_commit:
                raise MissingSourceError("Base commit SHA is unavailable")
            base_source = fetch_source(base_path, base_commit)
            if base_source is None:
                raise MissingSourceError(f"Base source was not found at '{base_path}'")

        head_source = None
        if head_required:
            if not head_commit:
                raise MissingSourceError("Head commit SHA is unavailable")
            head_source = fetch_source(file_path, head_commit)
            if head_source is None:
                raise MissingSourceError(f"Head source was not found at '{file_path}'")

        base_structure = (
            parse_source(
                base_language,
                base_source,
                base_extension,
            )
            if base_source is not None
            else None
        )
        head_structure = (
            parse_source(
                file_info["language"],
                head_source,
                file_info.get("file_extension", ""),
            )
            if head_source is not None
            else None
        )
        artifact.parsed_source = head_structure
        artifact.base_parsed_source = base_structure

        base_symbols = base_structure.symbols if base_structure else []
        head_symbols = head_structure.symbols if head_structure else []
        base_imports = base_structure.imports if base_structure else []
        head_imports = head_structure.imports if head_structure else []
        result["symbols"] = _compare_symbols(base_symbols, head_symbols)
        result["imports"] = _compare_imports(base_imports, head_imports)

        has_syntax_errors = any(
            structure is not None and structure.has_syntax_errors
            for structure in (base_structure, head_structure)
        )
        result["parse_status"] = "syntax_error" if has_syntax_errors else "success"
        artifact.parse_status = result["parse_status"]
        if has_syntax_errors:
            result["error"] = "Tree-sitter reported syntax errors in a source version"
            artifact.error = result["error"]
    except MissingSourceError as exc:
        result["parse_status"] = "source_missing"
        result["error"] = str(exc)
        artifact.parse_status = result["parse_status"]
        artifact.error = result["error"]
    except Exception as exc:
        logger.exception("AST analysis failed for changed file %s", file_path)
        result["parse_status"] = "error"
        result["error"] = str(exc) or exc.__class__.__name__
        artifact.parse_status = result["parse_status"]
        artifact.error = result["error"]

    return result, artifact


def _compare_symbols(
    base_symbols: list[Dict[str, Any]],
    head_symbols: list[Dict[str, Any]],
) -> list[Dict[str, Any]]:
    base_by_id = {symbol["stable_id"]: symbol for symbol in base_symbols}
    head_by_id = {symbol["stable_id"]: symbol for symbol in head_symbols}
    changes = []

    for stable_id in sorted(base_by_id.keys() | head_by_id.keys()):
        before = base_by_id.get(stable_id)
        after = head_by_id.get(stable_id)
        if before is None:
            changes.append(_public_symbol(after, "added"))
        elif after is None:
            changes.append(_public_symbol(before, "deleted"))
        elif before["_fingerprint"] != after["_fingerprint"]:
            changes.append(_public_symbol(after, "modified"))

    return sorted(changes, key=lambda item: (item["start_line"], item["name"], item["type"]))


def _public_symbol(symbol: Dict[str, Any], change_type: str) -> Dict[str, Any]:
    return {
        "name": symbol["name"],
        "type": symbol["type"],
        "stable_id": symbol["stable_id"],
        "change_type": change_type,
        "start_line": symbol["start_line"],
        "end_line": symbol["end_line"],
        "parameters": symbol["parameters"],
    }


def _compare_imports(
    base_imports: list[Dict[str, Any]],
    head_imports: list[Dict[str, Any]],
) -> list[Dict[str, Any]]:
    base_counts = Counter((item["module"], item["statement"]) for item in base_imports)
    head_counts = Counter((item["module"], item["statement"]) for item in head_imports)
    unchanged_counts = base_counts & head_counts

    unchanged_imports = _unchanged_imports(head_imports, unchanged_counts)
    old_remaining = _remove_imports(base_imports, unchanged_counts)
    new_remaining = _remove_imports(head_imports, unchanged_counts)
    old_by_module: Dict[str, list[Dict[str, Any]]] = defaultdict(list)
    new_by_module: Dict[str, list[Dict[str, Any]]] = defaultdict(list)
    for item in old_remaining:
        old_by_module[item["module"]].append(item)
    for item in new_remaining:
        new_by_module[item["module"]].append(item)

    changes = [_public_import(item, "unchanged") for item in unchanged_imports]
    for module in old_by_module.keys() | new_by_module.keys():
        old_items = old_by_module[module]
        new_items = new_by_module[module]
        paired_count = min(len(old_items), len(new_items))
        changes.extend(_public_import(item, "modified") for item in new_items[:paired_count])
        changes.extend(_public_import(item, "deleted") for item in old_items[paired_count:])
        changes.extend(_public_import(item, "added") for item in new_items[paired_count:])

    return sorted(changes, key=lambda item: (item["start_line"], item["module"]))


def _unchanged_imports(
    imports: list[Dict[str, Any]],
    unchanged_counts: Counter,
) -> list[Dict[str, Any]]:
    remaining = unchanged_counts.copy()
    output = []
    for item in imports:
        key = (item["module"], item["statement"])
        if remaining[key]:
            output.append(item)
            remaining[key] -= 1
    return output


def _remove_imports(
    imports: list[Dict[str, Any]],
    unchanged_counts: Counter,
) -> list[Dict[str, Any]]:
    remaining = unchanged_counts.copy()
    output = []
    for item in imports:
        key = (item["module"], item["statement"])
        if remaining[key]:
            remaining[key] -= 1
        else:
            output.append(item)
    return output


def _public_import(item: Dict[str, Any], change_type: str) -> Dict[str, Any]:
    return {
        "module": item["module"],
        "statement": item["statement"],
        "change_type": change_type,
        "start_line": item["start_line"],
    }
