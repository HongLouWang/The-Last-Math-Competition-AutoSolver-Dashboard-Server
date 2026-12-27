"""Zero-dependency JSON Schema builders and strict argument validator for MCP tools."""

from __future__ import annotations

from typing import Any


class InvalidParamsError(Exception):
    """Raised when tool name, resource URI, or tool arguments violate schema constraints."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


def _with_nullable(schema: dict[str, Any], nullable: bool) -> dict[str, Any]:
    if not nullable:
        return schema
    out = dict(schema)
    base_type = out.get("type")
    if isinstance(base_type, str):
        out["type"] = [base_type, "null"]
    if "enum" in out and None not in out["enum"]:
        out["enum"] = [*out["enum"], None]
    return out


def str_prop(
    *,
    description: str = "",
    min_length: int | None = None,
    max_length: int | None = None,
    enum: tuple[str, ...] | None = None,
    nullable: bool = False,
) -> dict[str, Any]:
    s: dict[str, Any] = {"type": "string"}
    if description:
        s["description"] = description
    if min_length is not None:
        s["minLength"] = min_length
    if max_length is not None:
        s["maxLength"] = max_length
    if enum is not None:
        s["enum"] = list(enum)
    return _with_nullable(s, nullable)


def int_prop(
    *,
    description: str = "",
    minimum: int | None = None,
    maximum: int | None = None,
    nullable: bool = False,
) -> dict[str, Any]:
    s: dict[str, Any] = {"type": "integer"}
    if description:
        s["description"] = description
    if minimum is not None:
        s["minimum"] = minimum
    if maximum is not None:
        s["maximum"] = maximum
    return _with_nullable(s, nullable)


def num_prop(
    *,
    description: str = "",
    minimum: float | None = None,
    maximum: float | None = None,
    nullable: bool = False,
) -> dict[str, Any]:
    s: dict[str, Any] = {"type": "number"}
    if description:
        s["description"] = description
    if minimum is not None:
        s["minimum"] = minimum
    if maximum is not None:
        s["maximum"] = maximum
    return _with_nullable(s, nullable)


def bool_prop(*, description: str = "", nullable: bool = False) -> dict[str, Any]:
    s: dict[str, Any] = {"type": "boolean"}
    if description:
        s["description"] = description
    return _with_nullable(s, nullable)


def arr_prop(
    items: dict[str, Any],
    *,
    description: str = "",
    nullable: bool = False,
) -> dict[str, Any]:
    s: dict[str, Any] = {"type": "array", "items": items}
    if description:
        s["description"] = description
    return _with_nullable(s, nullable)


def dict_prop(
    *,
    description: str = "",
    value_schema: dict[str, Any] | None = None,
    nullable: bool = False,
) -> dict[str, Any]:
    s: dict[str, Any] = {"type": "object"}
    if description:
        s["description"] = description
    if value_schema is not None:
        s["additionalProperties"] = value_schema
    return _with_nullable(s, nullable)


def obj_schema(
    properties: dict[str, dict[str, Any]] | None = None,
    *,
    required: tuple[str, ...] = (),
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "type": "object",
        "properties": dict(properties or {}),
        "additionalProperties": False,
    }
    if required:
        out["required"] = list(required)
    return out


def _validate_value(schema: dict[str, Any], val: Any, path: str) -> None:
    expected_type = schema.get("type")
    allowed_types = expected_type if isinstance(expected_type, list) else [expected_type]

    if val is None:
        if "null" in allowed_types:
            return
        raise InvalidParamsError(f"{path}: null is not allowed")

    if "enum" in schema and val not in schema["enum"]:
        raise InvalidParamsError(f"{path}: must be one of {schema['enum']!r}")

    non_null_types = [t for t in allowed_types if t != "null"]
    primary = non_null_types[0] if non_null_types else None

    if primary == "string":
        if not isinstance(val, str):
            raise InvalidParamsError(f"{path}: expected string")
        min_len = schema.get("minLength")
        max_len = schema.get("maxLength")
        if min_len is not None and len(val) < min_len:
            raise InvalidParamsError(f"{path}: length must be >= {min_len}")
        if max_len is not None and len(val) > max_len:
            raise InvalidParamsError(f"{path}: length must be <= {max_len}")
    elif primary == "integer":
        if isinstance(val, bool) or not isinstance(val, int):
            raise InvalidParamsError(f"{path}: expected integer")
        minimum = schema.get("minimum")
        maximum = schema.get("maximum")
        if minimum is not None and val < minimum:
            raise InvalidParamsError(f"{path}: must be >= {minimum}")
        if maximum is not None and val > maximum:
            raise InvalidParamsError(f"{path}: must be <= {maximum}")
    elif primary == "number":
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise InvalidParamsError(f"{path}: expected number")
        minimum = schema.get("minimum")
        maximum = schema.get("maximum")
        if minimum is not None and val < minimum:
            raise InvalidParamsError(f"{path}: must be >= {minimum}")
        if maximum is not None and val > maximum:
            raise InvalidParamsError(f"{path}: must be <= {maximum}")
    elif primary == "boolean":
        if not isinstance(val, bool):
            raise InvalidParamsError(f"{path}: expected boolean")
    elif primary == "array":
        if not isinstance(val, list):
            raise InvalidParamsError(f"{path}: expected array")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(val):
                _validate_value(item_schema, item, f"{path}[{idx}]")
    elif primary == "object":
        if not isinstance(val, dict):
            raise InvalidParamsError(f"{path}: expected object")
        props = schema.get("properties")
        req = schema.get("required") or []
        addl = schema.get("additionalProperties", True)
        if isinstance(props, dict):
            for r_key in req:
                if r_key not in val:
                    raise InvalidParamsError(f"{path}.{r_key}: field is required")
            for k, v in val.items():
                if not isinstance(k, str):
                    raise InvalidParamsError(f"{path}: object keys must be strings")
                if k in props:
                    _validate_value(props[k], v, f"{path}.{k}")
                elif addl is False:
                    raise InvalidParamsError(f"{path}.{k}: unknown field")
                elif isinstance(addl, dict):
                    _validate_value(addl, v, f"{path}.{k}")
        elif isinstance(addl, dict):
            for k, v in val.items():
                if not isinstance(k, str):
                    raise InvalidParamsError(f"{path}: object keys must be strings")
                _validate_value(addl, v, f"{path}.{k}")


def validate_arguments(schema: dict[str, Any], arguments: Any) -> dict[str, Any]:
    """Validate MCP tool `arguments` against `schema` and return a shallow copy."""
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise InvalidParamsError("arguments must be a JSON object")
    _validate_value(schema, arguments, "arguments")
    return dict(arguments)
