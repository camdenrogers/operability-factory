"""Render Python values as HCL literals for generated locals."""
from __future__ import annotations

import json
import re

IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
RESERVED = {"for", "in", "if", "else", "endif", "endfor", "true", "false", "null"}


def string(value: str) -> str:
    # JSON string escaping matches HCL's; additionally escape template sequences.
    return json.dumps(value).replace("${", "$${").replace("%{", "%%{")


def to_hcl(value, indent: int = 0) -> str:
    pad, inner = "  " * indent, "  " * (indent + 1)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return f"{value:.10g}" if isinstance(value, float) else str(value)
    if isinstance(value, str):
        return string(value)
    if value is None:
        return "null"
    if isinstance(value, dict):
        if not value:
            return "{}"
        lines = [f"{inner}{k if IDENT.match(k) and k not in RESERVED else string(k)} = {to_hcl(v, indent + 1)}"
                 for k, v in value.items()]
        return "{\n" + "\n".join(lines) + f"\n{pad}}}"
    if isinstance(value, (list, tuple)):
        if not value:
            return "[]"
        return "[\n" + ",\n".join(f"{inner}{to_hcl(v, indent + 1)}" for v in value) + f",\n{pad}]"
    raise TypeError(f"Can't render {type(value).__name__} as HCL")
