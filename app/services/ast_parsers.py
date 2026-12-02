"""Tree-sitter language adapters that emit a shared source-structure format."""

import re
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from tree_sitter import Language, Node, Parser
from tree_sitter_c_sharp import language as csharp_language
from tree_sitter_language_pack import get_parser


@dataclass
class ParsedSource:
    symbols: list[Dict[str, Any]]
    imports: list[Dict[str, Any]]
    calls: list[Dict[str, Any]]
    has_syntax_errors: bool


class TreeSitterAdapter:
    language: str
    class_node_types: set[str] = set()
    function_node_types: set[str] = set()
    method_node_types: set[str] = set()
    import_node_types: set[str] = set()
    scope_node_types: set[str] = set()

    def parse(self, source: str, file_extension: str = "") -> ParsedSource:
        source_bytes = source.encode("utf-8")
        tree = self._create_parser(file_extension).parse(source_bytes)
        symbols: list[Dict[str, Any]] = []
        imports: list[Dict[str, Any]] = []
        calls: list[Dict[str, Any]] = []
        self._visit(
            tree.root_node,
            source_bytes,
            scopes=(),
            class_scope=False,
            inside_function=False,
            symbols=symbols,
            imports=imports,
        )
        self._assign_unique_ids(symbols)
        calls = self._extract_calls(tree.root_node, source_bytes, symbols)
        return ParsedSource(
            symbols=symbols,
            imports=imports,
            calls=calls,
            has_syntax_errors=tree.root_node.has_error,
        )

    def _extract_calls(
        self,
        root: Node,
        source: bytes,
        symbols: list[Dict[str, Any]],
    ) -> list[Dict[str, Any]]:
        calls: list[Dict[str, Any]] = []
        call_types = {"call", "call_expression", "invocation_expression"}

        def visit(node: Node) -> None:
            if node.type in call_types:
                target_node = (
                    node.child_by_field_name("function")
                    or node.child_by_field_name("expression")
                )
                target = self._node_text(target_node or node, source).strip()
                target = re.sub(r"\([^)]*$", "", target).strip()
                if target:
                    ancestor = node.parent
                    caller_name = ""
                    caller_start_line = 0
                    while ancestor is not None:
                        if ancestor.type in self.function_node_types | self.method_node_types:
                            caller_name = self._node_text(
                                ancestor.child_by_field_name("name"),
                                source,
                            )
                            caller_start_line = (
                                self._definition_node(ancestor).start_point.row + 1
                            )
                            break
                        ancestor = ancestor.parent
                    caller_id = None
                    if caller_name:
                        matches = [
                            symbol["stable_id"]
                            for symbol in symbols
                            if symbol["name"] == caller_name
                            and (
                                not caller_start_line
                                or symbol["start_line"] == caller_start_line
                            )
                        ]
                        if len(matches) == 1:
                            caller_id = matches[0]
                    calls.append(
                        {
                            "caller_id": caller_id,
                            "caller_name": caller_name,
                            "target": target,
                            "start_line": node.start_point.row + 1,
                            "statement": self._node_text(node, source).strip(),
                        }
                    )
            for child in node.named_children:
                visit(child)

        visit(root)
        return calls

    def _create_parser(self, file_extension: str) -> Parser:
        if self.language == "C#":
            return Parser(Language(csharp_language()))
        if self.language == "TypeScript":
            grammar = "tsx" if file_extension.lower() == ".tsx" else "typescript"
            return get_parser(grammar)
        return get_parser(self.language.lower())

    def _visit(
        self,
        node: Node,
        source: bytes,
        *,
        scopes: Tuple[str, ...],
        class_scope: bool,
        inside_function: bool,
        symbols: list[Dict[str, Any]],
        imports: list[Dict[str, Any]],
    ) -> None:
        if node.type in self.import_node_types:
            imports.append(self._extract_import(node, source))

        if node.type in self.scope_node_types:
            scope_name = self._node_text(node.child_by_field_name("name"), source)
            next_scopes = scopes + ((scope_name,) if scope_name else ())
            for child in node.named_children:
                self._visit(
                    child,
                    source,
                    scopes=next_scopes,
                    class_scope=class_scope,
                    inside_function=inside_function,
                    symbols=symbols,
                    imports=imports,
                )
            return

        if node.type in self.class_node_types:
            name_node = node.child_by_field_name("name")
            name = self._node_text(name_node, source)
            if name:
                symbol_type = (
                    "interface"
                    if node.type in {"interface_declaration", "interface"}
                    else "class"
                )
                qualified_name = ".".join((*scopes, name))
                definition = self._definition_node(node)
                symbols.append(
                    {
                        "name": name,
                        "type": symbol_type,
                        "stable_id": f"{symbol_type}:{qualified_name}",
                        "start_line": definition.start_point.row + 1,
                        "end_line": definition.end_point.row + 1,
                        "parameters": [],
                        "_fingerprint": self._node_signature(definition, source),
                    }
                )
            else:
                qualified_name = ""
            next_scopes = scopes + ((name,) if name else ())
            for child in node.named_children:
                self._visit(
                    child,
                    source,
                    scopes=next_scopes,
                    class_scope=True,
                    inside_function=False,
                    symbols=symbols,
                    imports=imports,
                )
            return

        if node.type in self.function_node_types | self.method_node_types:
            name_node = node.child_by_field_name("name")
            if name_node is None and node.type in {"arrow_function", "function_expression"}:
                parent = node.parent
                if parent is not None and parent.type in {
                    "variable_declarator",
                    "public_field_definition",
                    "field_declaration",
                }:
                    name_node = parent.child_by_field_name("name")
            name = self._node_text(name_node, source)
            if name:
                is_method = node.type in self.method_node_types or (
                    class_scope and not inside_function
                )
                symbol_type = "method" if is_method else "function"
                qualified_name = ".".join((*scopes, name))
                definition = self._definition_node(node)
                symbols.append(
                    {
                        "name": name,
                        "type": symbol_type,
                        "stable_id": f"{symbol_type}:{qualified_name}",
                        "start_line": definition.start_point.row + 1,
                        "end_line": definition.end_point.row + 1,
                        "parameters": self._parameters(node, source),
                        "_fingerprint": self._node_signature(definition, source),
                    }
                )
                next_scopes = scopes + (name,)
                next_inside_function = True
            else:
                next_scopes = scopes
                next_inside_function = True
            for child in node.named_children:
                self._visit(
                    child,
                    source,
                    scopes=next_scopes,
                    class_scope=class_scope,
                    inside_function=next_inside_function,
                    symbols=symbols,
                    imports=imports,
                )
            return

        for child in node.named_children:
            self._visit(
                child,
                source,
                scopes=scopes,
                class_scope=class_scope,
                inside_function=inside_function,
                symbols=symbols,
                imports=imports,
            )

    def _parameters(self, node: Node, source: bytes) -> list[str]:
        parameters_node = (
            node.child_by_field_name("parameters")
            or node.child_by_field_name("parameter_list")
            or node.child_by_field_name("parameter")
        )
        if parameters_node is None:
            return []

        parameters = []
        for parameter in parameters_node.named_children:
            name_node = None
            for field in ("name", "pattern", "left"):
                name_node = parameter.child_by_field_name(field)
                if name_node is not None:
                    break
            if name_node is None:
                name_node = parameter
            name = self._first_identifier(name_node, source)
            if name:
                parameters.append(name)
        return parameters

    def _extract_import(self, node: Node, source: bytes) -> Dict[str, Any]:
        statement = self._node_text(node, source).strip()
        module_node = (
            node.child_by_field_name("module_name")
            or node.child_by_field_name("source")
            or node.child_by_field_name("name")
        )
        if module_node is not None:
            module = self._node_text(module_node, source).strip().strip("\"'")
        elif node.type in {"using_directive", "global_using_directive"}:
            module = re.sub(r"^global\s+using\s+|^using\s+|;$", "", statement).strip()
        else:
            module = statement
        return {
            "module": module,
            "statement": statement,
            "start_line": node.start_point.row + 1,
        }

    @staticmethod
    def _definition_node(node: Node) -> Node:
        parent = node.parent
        if parent is not None and parent.type == "decorated_definition":
            return parent
        return node

    def _first_identifier(self, node: Node, source: bytes) -> Optional[str]:
        identifier_types = {
            "identifier",
            "property_identifier",
            "private_property_identifier",
            "shorthand_property_identifier",
            "type_identifier",
        }
        if node.type in identifier_types:
            return self._node_text(node, source)
        for child in node.named_children:
            result = self._first_identifier(child, source)
            if result:
                return result
        return None

    @staticmethod
    def _node_text(node: Optional[Node], source: bytes) -> str:
        if node is None:
            return ""
        return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")

    def _node_signature(self, node: Node, source: bytes) -> Any:
        if node.type in {"comment", "line_comment", "block_comment"}:
            return None
        if not node.children:
            return (node.type, self._node_text(node, source))
        children = tuple(
            signature
            for child in node.children
            if (signature := self._node_signature(child, source)) is not None
        )
        return (node.type, children)

    @staticmethod
    def _assign_unique_ids(symbols: list[Dict[str, Any]]) -> None:
        counts: Dict[str, int] = {}
        for symbol in symbols:
            stable_id = symbol["stable_id"]
            counts[stable_id] = counts.get(stable_id, 0) + 1
            if counts[stable_id] > 1:
                symbol["stable_id"] = f"{stable_id}#{counts[stable_id]}"


class PythonAdapter(TreeSitterAdapter):
    language = "Python"
    class_node_types = {"class_definition"}
    function_node_types = {"function_definition"}
    import_node_types = {"import_statement", "import_from_statement"}


class JavaScriptAdapter(TreeSitterAdapter):
    language = "JavaScript"
    class_node_types = {"class_declaration", "class"}
    function_node_types = {
        "arrow_function",
        "function_declaration",
        "function_expression",
        "generator_function_declaration",
    }
    method_node_types = {"method_definition"}
    import_node_types = {"import_statement"}


class TypeScriptAdapter(TreeSitterAdapter):
    language = "TypeScript"
    class_node_types = {
        "abstract_class_declaration",
        "class_declaration",
        "enum_declaration",
        "interface_declaration",
    }
    function_node_types = {
        "abstract_method_signature",
        "arrow_function",
        "function_declaration",
        "function_expression",
        "generator_function_declaration",
        "method_signature",
    }
    method_node_types = {"method_definition"}
    import_node_types = {"import_statement"}


class CSharpAdapter(TreeSitterAdapter):
    language = "C#"
    class_node_types = {
        "class_declaration",
        "enum_declaration",
        "interface_declaration",
        "record_declaration",
        "struct_declaration",
    }
    method_node_types = {
        "constructor_declaration",
        "conversion_operator_declaration",
        "destructor_declaration",
        "method_declaration",
        "operator_declaration",
    }
    function_node_types = {"local_function_statement"}
    import_node_types = {"global_using_directive", "using_directive"}
    scope_node_types = {"file_scoped_namespace_declaration", "namespace_declaration"}


ADAPTERS = {
    "TypeScript": TypeScriptAdapter(),
    "JavaScript": JavaScriptAdapter(),
    "C#": CSharpAdapter(),
    "Python": PythonAdapter(),
}


def parse_source(language: str, source: str, file_extension: str = "") -> ParsedSource:
    """Parse source text with the adapter for its detected programming language."""
    adapter = ADAPTERS.get(language)
    if adapter is None:
        raise ValueError(f"Unsupported AST language: {language}")
    return adapter.parse(source, file_extension)
