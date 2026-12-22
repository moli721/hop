"""Checks the arguments a tool is called with."""
from __future__ import annotations

import math
from typing import Any

_KINDS: dict[str, tuple[tuple[type, ...], str]] = {
    'string': ((str,), '字符串'),
    'integer': ((int,), '整数'),
    'number': ((int, float), '有效数字'),
    'boolean': ((bool,), '布尔值'),
    'array': ((list,), '数组'),
    'object': ((dict,), '对象'),
}


class ToolError(Exception):
    """What went wrong in a tool, for the assistant to read; `code` is for programs."""

    def __init__(self, message: str, *, code: str = 'tool_error', extra: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.extra = extra or {}


def _invalid(message: str) -> ToolError:
    return ToolError(message, code='invalid_params')


def validate_tool_arguments(schema: dict[str, Any], args: dict[str, Any]) -> None:
    """Hold the arguments against the tool's own schema; null counts as left out."""
    for name in schema.get('required', ()):
        if args.get(name) is None:
            raise _invalid(f'缺少必填参数：{name}')
    known = schema['properties']
    for name in args:
        if name not in known:
            raise _invalid(f'不支持的未知参数：{name}')
    for name, value in args.items():
        if value is not None:
            _check_value(name, value, known[name])


def _check_value(name: str, value: Any, spec: dict[str, Any]) -> None:
    types, kind = _KINDS[spec['type']]
    if type(value) not in types or type(value) is float and not math.isfinite(value):
        raise _invalid(f'参数 {name} 须为{kind}')
    if 'enum' in spec and value not in spec['enum']:
        raise _invalid(f"参数 {name} 仅支持：{' / '.join(spec['enum'])}")
    if 'maxLength' in spec and len(value) > spec['maxLength']:
        raise _invalid(f"参数 {name} 长度不能超过 {spec['maxLength']} 字符")
    if 'minimum' in spec and value < spec['minimum']:
        raise _invalid(f"参数 {name} 不能小于 {spec['minimum']}")
    if 'maximum' in spec and value > spec['maximum']:
        raise _invalid(f"参数 {name} 不能大于 {spec['maximum']}")
    if 'maxItems' in spec and len(value) > spec['maxItems']:
        raise _invalid(f"参数 {name} 最多包含 {spec['maxItems']} 项")
    for index, item in enumerate(value if 'items' in spec else ()):
        _check_value(f'{name}[{index}]', item, spec['items'])
