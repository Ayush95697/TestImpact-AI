"""Build a conservative dependency graph from parsed source symbols and calls."""

from collections import defaultdict, deque
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import Any, Callable, Dict, Iterable, Optional

from app.services.ast_analysis import ParsedSourceArtifact
from app.services.file_classifier import classify_file
from app.services.github_service import GitHubServiceError
from app.services.ast_parsers import parse_source


MAX_REPOSITORY_INDEX_FILES = 200
MAX_REPOSITORY_INDEX_FILE_BYTES = 1_000_000
SourceFetcher = Callable[[str, str], Optional[str]]
TreeFetcher = Callable[[], tuple[list[Dict[str, Any]], bool]]


def build_repository_symbol_index(
    processed_files: Iterable[Dict[str, Any]],
    *,
    head_commit: Optional[str],
    fetch_tree: TreeFetcher,
    fetch_source: SourceFetcher,
    progress_callback: Optional[Callable[[int, int], None]] = None,
) -> tuple[list[ParsedSourceArtifact], list[str]]:
    """Parse a bounded set of unchanged production source files at the PR head."""
    warnings: list[str] = []
    if not head_commit:
        return [], ["Repository symbol index unavailable: head commit SHA is missing"]

    try:
        tree_entries, tree_truncated = fetch_tree()
    except GitHubServiceError as exc:
        return [], [f"Repository symbol index could not retrieve the file tree: {exc.detail}"]

    if tree_truncated:
        warnings.append("GitHub returned a truncated repository tree; the symbol index is partial")

    processed = list(processed_files)
    changed_paths = {
        _normalize_path(file_info["file_path"])
        for file_info in processed
    }
    changed_directories = {
        PurePosixPath(path).parent.as_posix()
        for path in changed_paths
    }

    candidates: list[tuple[str, Optional[str]]] = []
    seen_paths: set[str] = set()
    unsupported_count = 0
    oversized_count = 0
    for entry in tree_entries:
        path_value = entry.get("path")
        if entry.get("type") != "blob" or not isinstance(path_value, str):
            continue
        path = _normalize_path(path_value)
        if path in seen_paths:
            continue
        seen_paths.add(path)

        classification = classify_file(path)
        if classification["classification"] == "unsupported":
            unsupported_count += 1
            continue
        if (
            classification["classification"] != "source_code"
            or not classification["is_ast_eligible"]
            or classification["is_excluded"]
        ):
            continue
        if path in changed_paths:
            continue

        size = entry.get("size")
        if isinstance(size, int) and size > MAX_REPOSITORY_INDEX_FILE_BYTES:
            oversized_count += 1
            continue
        language = classification.get("language")
        if not isinstance(language, str):
            warnings.append(
                f"Repository symbol index skipped {path}: parser language is unavailable"
            )
            continue
        candidates.append((path, language))

    if unsupported_count:
        warnings.append(
            f"Repository symbol index skipped {unsupported_count} files with unsupported extensions"
        )
    if oversized_count:
        warnings.append(
            f"Repository symbol index skipped {oversized_count} source files larger than "
            f"{MAX_REPOSITORY_INDEX_FILE_BYTES} bytes"
        )

    candidates.sort(
        key=lambda item: (
            PurePosixPath(item[0]).parent.as_posix() not in changed_directories,
            item[0].casefold(),
            item[0],
        )
    )
    if len(candidates) > MAX_REPOSITORY_INDEX_FILES:
        warnings.append(
            f"Repository symbol index limited to {MAX_REPOSITORY_INDEX_FILES} of "
            f"{len(candidates)} eligible unchanged source files"
        )
        candidates = candidates[:MAX_REPOSITORY_INDEX_FILES]

    artifacts: list[ParsedSourceArtifact] = []
    for index, (file_path, language) in enumerate(candidates, start=1):
        if progress_callback is not None:
            progress_callback(index - 1, len(candidates))
        try:
            source = fetch_source(file_path, head_commit)
        except GitHubServiceError as exc:
            error = exc.detail
            artifacts.append(
                ParsedSourceArtifact(
                    file_path=file_path,
                    language=language,
                    commit_sha=head_commit,
                    parsed_source=None,
                    parse_status="error",
                    error=error,
                )
            )
            warnings.append(
                f"Repository source retrieval failed for {file_path}: {error}"
            )
            continue
        if source is None:
            error = "Source file was not found at the repository head"
            artifacts.append(
                ParsedSourceArtifact(
                    file_path=file_path,
                    language=language,
                    commit_sha=head_commit,
                    parsed_source=None,
                    parse_status="source_missing",
                    error=error,
                )
            )
            warnings.append(f"Repository source unavailable for {file_path}: {error}")
            continue

        source_size = len(source.encode("utf-8"))
        if source_size > MAX_REPOSITORY_INDEX_FILE_BYTES:
            error = (
                f"Source exceeds the {MAX_REPOSITORY_INDEX_FILE_BYTES}-byte index limit"
            )
            artifacts.append(
                ParsedSourceArtifact(
                    file_path=file_path,
                    language=language,
                    commit_sha=head_commit,
                    parsed_source=None,
                    parse_status="skipped",
                    error=error,
                )
            )
            warnings.append(f"Repository symbol index skipped {file_path}: {error}")
            continue

        try:
            parsed = parse_source(
                language,
                source,
                PurePosixPath(file_path).suffix.lower(),
            )
        except Exception as exc:
            error = str(exc) or exc.__class__.__name__
            artifacts.append(
                ParsedSourceArtifact(
                    file_path=file_path,
                    language=language,
                    commit_sha=head_commit,
                    parsed_source=None,
                    parse_status="error",
                    error=error,
                )
            )
            warnings.append(f"Repository source parsing failed for {file_path}: {error}")
            continue

        parse_status = "syntax_error" if parsed.has_syntax_errors else "success"
        error = (
            "Tree-sitter reported syntax errors in the repository source"
            if parsed.has_syntax_errors
            else None
        )
        artifacts.append(
            ParsedSourceArtifact(
                file_path=file_path,
                language=language,
                commit_sha=head_commit,
                parsed_source=parsed,
                parse_status=parse_status,
                error=error,
            )
        )
        if error:
            warnings.append(f"Repository source parsing reported errors for {file_path}")

    if progress_callback is not None:
        progress_callback(len(candidates), len(candidates))

    return artifacts, warnings


def _normalize_path(path: str) -> str:
    return PurePosixPath(path.replace("\\", "/")).as_posix()


def analyze_dependencies(
    processed_files: Iterable[Dict[str, Any]],
    ast_files: Iterable[Dict[str, Any]],
    *,
    parsed_sources: Iterable[ParsedSourceArtifact],
    repository_sources: Iterable[ParsedSourceArtifact] = (),
    index_warnings: Iterable[str] = (),
    head_commit: Optional[str],
    component_manifest: Optional[Dict[str, Any]] = None,
    include_deleted_files: bool = False,
) -> Dict[str, Any]:
    """Create a dependency result from parser artifacts produced by AST analysis."""
    processed = list(processed_files)
    ast_results = list(ast_files)
    changed_sources = list(parsed_sources)
    unchanged_sources = list(repository_sources)
    parsed_by_path = {
        artifact.file_path: artifact
        for artifact in (*changed_sources, *unchanged_sources)
    }
    nodes: list[Dict[str, Any]] = []
    symbol_lookup: Dict[tuple[str, str], Dict[str, Any]] = {}
    name_lookup: Dict[str, list[str]] = defaultdict(list)
    imports_by_file: Dict[str, list[str]] = {}
    call_evidence: list[Dict[str, Any]] = []
    warnings: list[str] = list(index_warnings)
    if component_manifest is not None and not isinstance(component_manifest.get("components"), list):
        warnings.append("Component manifest ignored: 'components' must be a list")
    elif component_manifest is not None:
        for index, component in enumerate(component_manifest["components"]):
            if (
                not isinstance(component, dict)
                or not isinstance(component.get("id"), str)
                or not isinstance(component.get("name"), str)
                or not isinstance(component.get("paths"), list)
                or not component["paths"]
                or any(not isinstance(path, str) or not path for path in component["paths"])
            ):
                warnings.append(
                    f"Component manifest entry {index} ignored: expected id, name, and non-empty string paths"
                )
    index_inputs: list[tuple[str, Optional[str], ParsedSourceArtifact]] = []

    for file_info in processed:
        file_path = file_info["file_path"]
        if not file_info.get("is_ast_eligible") or file_info.get("is_excluded"):
            continue
        change_type = str(file_info.get("change_type", "")).lower()
        if (change_type in {"deleted", "removed"} and not include_deleted_files) or not head_commit:
            continue

        artifact = parsed_by_path.get(file_path)
        if artifact is None:
            warnings.append(
                f"Parsed source artifact unavailable for dependency analysis: {file_path}"
            )
            continue
        if artifact.commit_sha != head_commit:
            warnings.append(
                f"Parsed source artifact for {file_path} does not match the head commit"
            )
            continue
        index_inputs.append((file_path, file_info.get("language"), artifact))

    changed_paths = {file_info["file_path"] for file_info in processed}
    for artifact in unchanged_sources:
        if artifact.file_path in changed_paths:
            continue
        if artifact.commit_sha != head_commit:
            warnings.append(
                f"Repository source artifact for {artifact.file_path} does not match the head commit"
            )
            continue
        index_inputs.append((artifact.file_path, artifact.language, artifact))

    for file_path, language, artifact in index_inputs:
        parsed = artifact.parsed_source
        if parsed is None:
            if artifact.parse_status != "skipped":
                warnings.append(
                    f"Dependency analysis unavailable for {file_path}: "
                    f"{artifact.error or artifact.parse_status}"
                )
            continue

        imports_by_file[file_path] = [
            item["module"].strip("\"'")
            for item in parsed.imports
        ]
        for symbol in parsed.symbols:
            node_id = f"{file_path}::{symbol['stable_id']}"
            module_path = _module_path(file_path)
            component = _component_for_path(file_path, component_manifest, warnings)
            node = {
                "id": node_id,
                "file_path": file_path,
                "name": symbol["name"],
                "type": symbol["type"],
                "stable_id": symbol["stable_id"],
                "start_line": symbol["start_line"],
                "end_line": symbol["end_line"],
                "parameters": list(symbol["parameters"]),
                "language": language,
                "module_id": f"module:{module_path}",
                "module_path": module_path,
                "component_id": component["id"] if component else None,
                "component_name": component["name"] if component else None,
            }
            nodes.append(node)
            symbol_lookup[(file_path, symbol["stable_id"])] = node
            name_lookup[symbol["name"]].append(node_id)

        for call in parsed.calls:
            call_evidence.append(
                {
                    "file_path": file_path,
                    "caller_id": call["caller_id"],
                    "caller_name": call["caller_name"],
                    "target": call["target"],
                    "start_line": call["start_line"],
                    "statement": call["statement"],
                    "imports": imports_by_file[file_path],
                }
            )

    edges: list[Dict[str, Any]] = []
    unresolved: list[Dict[str, Any]] = []
    seen_edges: set[tuple[str, str, str]] = set()
    nodes_by_id = {node["id"]: node for node in nodes}

    for call in call_evidence:
        caller_node_id = _resolve_caller(call, symbol_lookup, nodes_by_id)
        if caller_node_id is None:
            unresolved.append(
                {
                    "file_path": call["file_path"],
                    "from": None,
                    "target": call["target"],
                    "reason": "caller_symbol_not_resolved",
                    "statement": call["statement"],
                    "start_line": call["start_line"],
                    "candidate_ids": [],
                    "resolution_attempts": ["caller_symbol_id", "caller_name_in_file"],
                    "confidence": "UNRESOLVED",
                }
            )
            continue

        callee_id, candidate_ids, resolution_method = _resolve_callee(
            call,
            nodes_by_id,
            name_lookup,
            imports_by_file,
        )
        if callee_id is None:
            unresolved.append(
                {
                    "file_path": call["file_path"],
                    "from": caller_node_id,
                    "target": call["target"],
                    "reason": "ambiguous_callee" if candidate_ids else "callee_not_resolved",
                    "statement": call["statement"],
                    "start_line": call["start_line"],
                    "candidate_ids": candidate_ids,
                    "resolution_attempts": [
                        "same_file_exact_name",
                        "import_module_match",
                        "unique_global_name",
                    ],
                    "confidence": "AMBIGUOUS" if candidate_ids else "UNRESOLVED",
                }
            )
            continue

        key = (caller_node_id, callee_id, call["statement"])
        if key in seen_edges:
            continue
        seen_edges.add(key)
        edges.append(
            {
                "id": f"{caller_node_id}->{callee_id}@{call['file_path']}:{call['start_line']}",
                "caller": caller_node_id,
                "callee": callee_id,
                "kind": "call",
                "confidence": {
                    "same_file_exact_name": "HIGH",
                    "import_module_match": "MEDIUM",
                    "unique_global_name": "LOW",
                }[resolution_method],
                "resolution_method": resolution_method,
                "evidence": {
                    "source_symbol": caller_node_id,
                    "target_symbol": callee_id,
                    "file_path": call["file_path"],
                    "target_file_path": nodes_by_id[callee_id]["file_path"],
                    "start_line": call["start_line"],
                    "statement": call["statement"],
                    "import_statement": _matching_import_statement(
                        call["imports"],
                        nodes_by_id[callee_id]["file_path"],
                    ),
                },
            }
        )

    direct_callers: Dict[str, list[str]] = {node["id"]: [] for node in nodes}
    direct_callees: Dict[str, list[str]] = {node["id"]: [] for node in nodes}
    outgoing: Dict[str, list[str]] = defaultdict(list)
    incoming: Dict[str, list[str]] = defaultdict(list)
    for edge in edges:
        caller = edge["caller"]
        callee = edge["callee"]
        if callee not in direct_callees[caller]:
            direct_callees[caller].append(callee)
        if caller not in direct_callers[callee]:
            direct_callers[callee].append(caller)
        outgoing[caller].append(callee)
        incoming[callee].append(caller)

    changed_symbols = []
    for ast_file in ast_results:
        file_path = ast_file["file_path"]
        for symbol in ast_file.get("symbols", []):
            node_id = f"{file_path}::{symbol['stable_id']}"
            if node_id in nodes_by_id:
                changed_symbols.append(
                    {
                        "file_path": file_path,
                        "name": symbol["name"],
                        "type": symbol["type"],
                        "stable_id": symbol["stable_id"],
                        "change_type": symbol["change_type"],
                        "node_id": node_id,
                    }
                )

    transitive: Dict[str, list[str]] = {}
    transitive_callers: Dict[str, list[str]] = {}
    paths: list[Dict[str, Any]] = []
    impact_by_symbol: Dict[str, Dict[str, Any]] = {}
    node_by_id = {node["id"]: node for node in nodes}
    for changed in changed_symbols:
        start = changed["node_id"]
        reachable = _reachable(start, outgoing)
        transitive[start] = sorted(reachable)
        impacted = _reachable(start, incoming)
        transitive_callers[start] = sorted(impacted)
        impacted_nodes = [node_by_id[node_id] for node_id in impacted if node_id in node_by_id]
        impacted_files = sorted({node["file_path"] for node in impacted_nodes})
        impacted_classes = _impacted_class_ids(impacted_nodes, node_by_id)
        impacted_module_ids = sorted({node["module_id"] for node in impacted_nodes})
        impacted_component_ids = sorted({
            node["component_id"]
            for node in impacted_nodes
            if node["component_id"] is not None
        })
        impact_depths = _depths(start, incoming)
        breadth_by_depth: Dict[str, int] = {}
        for node_id in impacted:
            depth = impact_depths.get(node_id)
            if depth is not None:
                depth_key = str(depth)
                breadth_by_depth[depth_key] = breadth_by_depth.get(depth_key, 0) + 1
        impact_by_symbol[start] = {
            "direct_caller_count": len(direct_callers.get(start, [])),
            "direct_callee_count": len(direct_callees.get(start, [])),
            "impacted_symbol_ids": sorted(impacted),
            "impacted_symbol_count": len(impacted),
            "impacted_files": impacted_files,
            "impacted_file_count": len(impacted_files),
            "impacted_class_ids": impacted_classes,
            "impacted_class_count": len(impacted_classes),
            "impacted_module_ids": impacted_module_ids,
            "impacted_module_count": len(impacted_module_ids),
            "impacted_component_ids": impacted_component_ids,
            "impacted_component_count": len(impacted_component_ids),
            "impact_depth": max(impact_depths.values(), default=0),
            "depth_by_symbol": impact_depths,
            "breadth_by_depth": breadth_by_depth,
            "forward_dependency_count": len(reachable),
            "impact_radius": len(impacted),
        }
        for target in sorted(reachable):
            dependency_path = _find_path(start, target, outgoing)
            if dependency_path:
                paths.append(
                    {
                        "from": start,
                        "to": target,
                        "path": dependency_path,
                    }
                )

    parse_failures = [
        item["file_path"]
        for item in ast_results
        if item["parse_status"] not in {"success", "skipped"}
    ]
    if parse_failures:
        warnings.append(
            "Dependency analysis excluded files with AST status: "
            + ", ".join(sorted(set(parse_failures)))
        )

    if unresolved or warnings:
        status = "PARTIALLY_COMPLETED"
    else:
        status = "COMPLETED"

    modules_by_id: Dict[str, Dict[str, Any]] = {}
    components_by_id: Dict[str, Dict[str, Any]] = {}
    containment_relationships: list[Dict[str, str]] = []
    seen_containment: set[tuple[str, str]] = set()
    for node in nodes:
        module = modules_by_id.setdefault(
            node["module_id"],
            {
                "id": node["module_id"],
                "path": node["module_path"],
                "name": PurePosixPath(node["module_path"]).name
                if node["module_path"] != "."
                else "root",
                "symbol_ids": [],
            },
        )
        module["symbol_ids"].append(node["id"])
        if node["component_id"] is not None:
            component = components_by_id.setdefault(
                node["component_id"],
                {"id": node["component_id"], "name": node["component_name"], "symbol_ids": []},
            )
            component["symbol_ids"].append(node["id"])
            key = (node["component_id"], node["module_id"])
            if key not in seen_containment:
                seen_containment.add(key)
                containment_relationships.append(
                    {
                        "source": node["component_id"],
                        "source_type": "component",
                        "target": node["module_id"],
                        "target_type": "module",
                        "relationship_type": "CONTAINS",
                    }
                )

        stable_name = node["stable_id"].split(":", 1)[-1]
        owner = stable_name.rsplit(".", 1)[0] if "." in stable_name else None
        parent_class_id = None
        if node["type"] == "method" and owner:
            for class_type in ("class", "interface"):
                candidate_id = f"{node['file_path']}::{class_type}:{owner}"
                if candidate_id in nodes_by_id:
                    parent_class_id = candidate_id
                    break
        parent_id = parent_class_id or node["module_id"]
        parent_type = nodes_by_id[parent_id]["type"] if parent_class_id else "module"
        relation_key = (parent_id, node["id"])
        if relation_key not in seen_containment:
            seen_containment.add(relation_key)
            containment_relationships.append(
                {
                    "source": parent_id,
                    "source_type": parent_type,
                    "target": node["id"],
                    "target_type": node["type"],
                    "relationship_type": "CONTAINS",
                }
            )

    module_relationships = _aggregate_relationships(edges, nodes_by_id, "module_id")
    component_relationships = _aggregate_relationships(edges, nodes_by_id, "component_id")

    return {
        "status": status,
        "changed_symbols": changed_symbols,
        "symbol_registry": nodes,
        "dependency_nodes": nodes,
        "dependency_edges": edges,
        "direct_callers": direct_callers,
        "direct_callees": direct_callees,
        "transitive_relationships": transitive,
        "transitive_callers": transitive_callers,
        "dependency_paths": paths,
        "unresolved_relationships": unresolved,
        "impact_by_symbol": impact_by_symbol,
        "modules": list(modules_by_id.values()),
        "module_relationships": module_relationships,
        "components": list(components_by_id.values()),
        "component_relationships": component_relationships,
        "containment_relationships": containment_relationships,
        "graph_metrics": {
            "node_count": len(nodes),
            "edge_count": len(edges),
            "resolved_relationship_count": len(edges),
            "ambiguous_relationship_count": sum(
                item["confidence"] == "AMBIGUOUS" for item in unresolved
            ),
            "unresolved_relationship_count": sum(
                item["confidence"] == "UNRESOLVED" for item in unresolved
            ),
            "module_count": len(modules_by_id),
            "component_count": len(components_by_id),
        },
        "warnings": warnings,
        "limitations": [
            "Dynamic dispatch, reflection, runtime behavior, and unresolved references are not inferred."
        ],
    }


def _resolve_caller(
    call: Dict[str, Any],
    symbol_lookup: Dict[tuple[str, str], Dict[str, Any]],
    nodes_by_id: Dict[str, Dict[str, Any]],
) -> Optional[str]:
    caller_id = call["caller_id"]
    if caller_id:
        node = symbol_lookup.get((call["file_path"], caller_id))
        if node:
            return node["id"]

    caller_name = call["caller_name"]
    if caller_name:
        candidates = [
            node["id"]
            for node in nodes_by_id.values()
            if node["file_path"] == call["file_path"] and node["name"] == caller_name
        ]
        if len(candidates) == 1:
            return candidates[0]
    return None


def _resolve_callee(
    call: Dict[str, Any],
    nodes_by_id: Dict[str, Dict[str, Any]],
    name_lookup: Dict[str, list[str]],
    imports_by_file: Dict[str, list[str]],
) -> tuple[Optional[str], list[str], Optional[str]]:
    target = call["target"].strip()
    target = target.split("::")[-1].strip()
    target = target.rsplit(".", 1)[-1].strip()
    if target.endswith(")"):
        target = target[:-1].strip()
    if not target:
        return None, [], None

    same_file = [
        node_id
        for node_id in name_lookup.get(target, [])
        if nodes_by_id[node_id]["file_path"] == call["file_path"]
    ]
    if len(same_file) == 1:
        return same_file[0], [], "same_file_exact_name"
    if len(same_file) > 1:
        return None, same_file, None

    imported_modules = imports_by_file.get(call["file_path"], [])
    candidate_ids: list[str] = []
    for node_id in name_lookup.get(target, []):
        node = nodes_by_id[node_id]
        file_path = node["file_path"]
        stem = PurePosixPath(file_path).stem
        module_hint = stem.replace("-", "_")
        if any(
            module == module_hint
            or module.endswith("." + module_hint)
            or module.endswith("/" + module_hint)
            or module.endswith(module_hint)
            for module in imported_modules
        ):
            candidate_ids.append(node_id)
    if len(candidate_ids) == 1:
        return candidate_ids[0], [], "import_module_match"
    if len(candidate_ids) > 1:
        return None, candidate_ids, None

    global_candidates = name_lookup.get(target, [])
    if len(global_candidates) == 1:
        return global_candidates[0], [], "unique_global_name"
    if len(global_candidates) > 1:
        return None, global_candidates, None
    return None, [], None


def _module_path(file_path: str) -> str:
    parent = PurePosixPath(file_path).parent.as_posix()
    return parent if parent != "." else "."


def _component_for_path(
    file_path: str,
    manifest: Optional[Dict[str, Any]],
    warnings: Optional[list[str]] = None,
) -> Optional[Dict[str, str]]:
    if manifest is None or not isinstance(manifest.get("components"), list):
        return None

    matches: list[tuple[int, Dict[str, str]]] = []
    for component in manifest["components"]:
        if not isinstance(component, dict):
            continue
        component_id = component.get("id")
        name = component.get("name")
        paths = component.get("paths")
        if not isinstance(component_id, str) or not isinstance(name, str) or not isinstance(paths, list):
            continue
        for pattern in paths:
            if isinstance(pattern, str) and fnmatchcase(file_path, pattern):
                matches.append((len(pattern.replace("*", "")), {"id": component_id, "name": name}))

    if not matches:
        return None
    max_specificity = max(specificity for specificity, _component in matches)
    winners = {
        (component["id"], component["name"])
        for specificity, component in matches
        if specificity == max_specificity
    }
    if len(winners) != 1:
        warning = f"Component assignment is ambiguous for {file_path}; no component was assigned"
        if warnings is not None and warning not in warnings:
            warnings.append(warning)
        return None
    component_id, name = next(iter(winners))
    return {"id": component_id, "name": name}


def _matching_import_statement(imports: list[str], target_file_path: str) -> Optional[str]:
    module_hint = PurePosixPath(target_file_path).stem.replace("-", "_")
    return next(
        (
            statement
            for statement in imports
            if statement == module_hint
            or statement.endswith("." + module_hint)
            or statement.endswith("/" + module_hint)
            or statement.endswith(module_hint)
        ),
        None,
    )


def _impacted_class_ids(
    impacted_nodes: list[Dict[str, Any]],
    nodes_by_id: Dict[str, Dict[str, Any]],
) -> list[str]:
    class_ids = {
        node["id"]
        for node in impacted_nodes
        if node["type"] in {"class", "interface"}
    }
    for node in impacted_nodes:
        if node["type"] != "method":
            continue
        stable_id = node["stable_id"].split(":", 1)[-1]
        owner = stable_id.rsplit(".", 1)[0] if "." in stable_id else None
        if owner:
            for class_type in ("class", "interface"):
                candidate = f"{node['file_path']}::{class_type}:{owner}"
                if candidate in nodes_by_id:
                    class_ids.add(candidate)
    return sorted(class_ids)


def _aggregate_relationships(
    edges: list[Dict[str, Any]],
    nodes_by_id: Dict[str, Dict[str, Any]],
    dimension: str,
) -> list[Dict[str, Any]]:
    relationships: Dict[tuple[str, str], list[str]] = defaultdict(list)
    for edge in edges:
        source = nodes_by_id[edge["caller"]].get(dimension)
        target = nodes_by_id[edge["callee"]].get(dimension)
        if source and target and source != target:
            relationships[(source, target)].append(edge["id"])
    return [
        {
            "source": source,
            "target": target,
            "relationship_type": "DEPENDS_ON",
            "edge_count": len(edge_ids),
            "evidence_edge_ids": edge_ids,
        }
        for (source, target), edge_ids in sorted(relationships.items())
    ]


def _reachable(start: str, outgoing: Dict[str, list[str]]) -> set[str]:
    visited: set[str] = {start}
    queue = deque([start])
    while queue:
        node_id = queue.popleft()
        for callee in outgoing.get(node_id, []):
            if callee not in visited:
                visited.add(callee)
                queue.append(callee)
    return visited - {start}


def _depths(start: str, adjacency: Dict[str, list[str]]) -> Dict[str, int]:
    depths = {start: 0}
    queue = deque([start])
    while queue:
        node_id = queue.popleft()
        for neighbor in adjacency.get(node_id, []):
            if neighbor not in depths:
                depths[neighbor] = depths[node_id] + 1
                queue.append(neighbor)
    return depths


def _find_path(start: str, target: str, outgoing: Dict[str, list[str]]) -> Optional[list[str]]:
    if start == target:
        return [start]
    queue = deque([[start]])
    visited = {start}
    while queue:
        path = queue.popleft()
        current = path[-1]
        for callee in outgoing.get(current, []):
            if callee in path:
                continue
            next_path = path + [callee]
            if callee == target:
                return next_path
            if callee not in visited:
                visited.add(callee)
                queue.append(next_path)
    return None
