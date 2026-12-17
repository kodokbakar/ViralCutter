"""Declarative MCP Tool, Resource, ResourceTemplate, and Prompt registry (pure stdlib)."""

import math
import re
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Pattern, Tuple


@dataclass
class ToolDef:
    name: str
    description: str
    input_schema: Dict[str, Any]
    handler: Callable[..., Any]
    annotations: Optional[Dict[str, Any]] = None

    def to_mcp_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
        }
        if self.annotations:
            out["annotations"] = self.annotations
        return out


@dataclass
class ResourceDef:
    uri: str
    name: str
    description: str
    mime_type: str
    handler: Callable[..., Any]

    def to_mcp_dict(self) -> Dict[str, Any]:
        return {
            "uri": self.uri,
            "name": self.name,
            "description": self.description,
            "mimeType": self.mime_type,
        }


@dataclass
class ResourceTemplateDef:
    uri_template: str
    name: str
    description: str
    mime_type: str
    handler: Callable[..., Any]
    _pattern: Pattern[str] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        parts = re.split(r"(\{[a-zA-Z_][a-zA-Z0-9_]*\})", self.uri_template)
        regex_parts: List[str] = ["^"]
        for part in parts:
            if part.startswith("{") and part.endswith("}"):
                param = part[1:-1]
                regex_parts.append(f"(?P<{param}>[^/]+)")
            else:
                regex_parts.append(re.escape(part))
        regex_parts.append("$")
        self._pattern = re.compile("".join(regex_parts))

    def match(self, uri: str) -> Optional[Dict[str, str]]:
        m = self._pattern.match(uri)
        if not m:
            return None
        return {k: urllib.parse.unquote(v) for k, v in m.groupdict().items()}

    def to_mcp_dict(self) -> Dict[str, Any]:
        return {
            "uriTemplate": self.uri_template,
            "name": self.name,
            "description": self.description,
            "mimeType": self.mime_type,
        }


@dataclass
class PromptDef:
    name: str
    description: str
    arguments: List[Dict[str, Any]]
    handler: Callable[..., Any]

    def to_mcp_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "arguments": self.arguments,
        }


def _check_type(value: Any, expected_type: str) -> bool:
    if expected_type == "string":
        return isinstance(value, str)
    if expected_type == "boolean":
        return isinstance(value, bool)
    if expected_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected_type == "array":
        return isinstance(value, list)
    if expected_type == "object":
        return isinstance(value, dict)
    if expected_type == "null":
        return value is None
    return True


def _validate_value(value: Any, prop_schema: Dict[str, Any], path: str) -> Optional[str]:
    if not isinstance(prop_schema, dict):
        return None

    if value is None:
        return None

    expected = prop_schema.get("type")
    if expected is not None:
        types = expected if isinstance(expected, list) else [expected]
        if not any(_check_type(value, t) for t in types):
            return f"Field '{path}' expected type {expected}, got {type(value).__name__}"

    enum_vals = prop_schema.get("enum")
    if enum_vals is not None and value not in enum_vals:
        return f"Field '{path}' must be one of {enum_vals}"

    if isinstance(value, str):
        min_len = prop_schema.get("minLength")
        if min_len is not None and len(value) < int(min_len):
            return f"Field '{path}' must have length >= {min_len}"

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if not math.isfinite(value):
            return f"Field '{path}' must be a finite number"
        minimum = prop_schema.get("minimum")
        maximum = prop_schema.get("maximum")
        if minimum is not None and value < minimum:
            return f"Field '{path}' must be >= {minimum}"
        if maximum is not None and value > maximum:
            return f"Field '{path}' must be <= {maximum}"

    if isinstance(value, list):
        min_items = prop_schema.get("minItems")
        if min_items is not None and len(value) < int(min_items):
            return f"Field '{path}' must contain at least {min_items} item(s)"
        items_schema = prop_schema.get("items")
        if isinstance(items_schema, dict):
            for idx, item in enumerate(value):
                err = _validate_value(item, items_schema, f"{path}[{idx}]")
                if err:
                    return err

    if isinstance(value, dict):
        ok, err = validate_schema(prop_schema, value, prefix=path)
        if not ok:
            return err

    return None


def validate_schema(schema: Dict[str, Any], args: Any, prefix: str = "") -> Tuple[bool, str]:
    """Validate arguments dictionary against a JSON-Schema subset (pure stdlib)."""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return False, "Arguments must be a JSON object"

    required = schema.get("required", [])
    for req_key in required:
        if req_key not in args or args[req_key] is None:
            full = f"{prefix}.{req_key}" if prefix else req_key
            return False, f"Missing required parameter: '{full}'"

    properties = schema.get("properties", {})
    if schema.get("additionalProperties") is False:
        unknown = [k for k in args.keys() if k not in properties]
        if unknown:
            return False, f"Unknown parameter(s): {', '.join(unknown)}"

    for key, val in args.items():
        if key in properties:
            full = f"{prefix}.{key}" if prefix else key
            err = _validate_value(val, properties[key], full)
            if err:
                return False, err

    return True, ""


class Registry:
    """In-memory registry for MCP tools, resources, templates, and prompts."""

    def __init__(self) -> None:
        self.tools: Dict[str, ToolDef] = {}
        self.resources: Dict[str, ResourceDef] = {}
        self.resource_templates: Dict[str, ResourceTemplateDef] = {}
        self.prompts: Dict[str, PromptDef] = {}

    def register_tool(self, tool: ToolDef) -> None:
        self.tools[tool.name] = tool

    def register_resource(self, resource: ResourceDef) -> None:
        self.resources[resource.uri] = resource

    def register_resource_template(self, template: ResourceTemplateDef) -> None:
        self.resource_templates[template.uri_template] = template

    def register_prompt(self, prompt: PromptDef) -> None:
        self.prompts[prompt.name] = prompt

    def list_tools(self) -> List[Dict[str, Any]]:
        return [t.to_mcp_dict() for t in self.tools.values()]

    def list_resources(self) -> List[Dict[str, Any]]:
        return [r.to_mcp_dict() for r in self.resources.values()]

    def list_resource_templates(self) -> List[Dict[str, Any]]:
        return [rt.to_mcp_dict() for rt in self.resource_templates.values()]

    def list_prompts(self) -> List[Dict[str, Any]]:
        return [p.to_mcp_dict() for p in self.prompts.values()]

    def match_resource_template(self, uri: str) -> Optional[Tuple[ResourceTemplateDef, Dict[str, str]]]:
        for tmpl in self.resource_templates.values():
            params = tmpl.match(uri)
            if params is not None:
                return tmpl, params
        return None
