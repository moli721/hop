"""Checks the arguments a tool is called with."""
from __future__ import annotations

import math
from typing import Any


class ToolError(Exception):
    """Structured MCP tool execution error rendered with isError=True."""

    def __init__(self, message: str, *, code: str = 'tool_error', extra: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.extra = extra or {}


def _validate_schema_value(prop_name: str, val: Any, spec: dict[str, Any]) -> None:
    """Validate a single argument value against its JSON Schema property definition."""
    expected_type = spec.get('type')
    if expected_type == 'string':
        if not isinstance(val, str):
            raise ToolError(f'参数 {prop_name} 须为字符串', code='invalid_params')
        if 'enum' in spec and val not in spec['enum']:
            allowed = ' / '.join(str(x) for x in spec['enum'])
            raise ToolError(f'参数 {prop_name} 仅支持：{allowed}', code='invalid_params')
        max_len = spec.get('maxLength')
        if isinstance(max_len, int) and len(val) > max_len:
            raise ToolError(f'参数 {prop_name} 长度不能超过 {max_len} 字符', code='invalid_params')
    elif expected_type == 'integer':
        if type(val) is not int:
            raise ToolError(f'参数 {prop_name} 须为整数', code='invalid_params')
        if 'minimum' in spec and val < spec['minimum']:
            raise ToolError(f'参数 {prop_name} 不能小于 {spec["minimum"]}', code='invalid_params')
        if 'maximum' in spec and val > spec['maximum']:
            raise ToolError(f'参数 {prop_name} 不能大于 {spec["maximum"]}', code='invalid_params')
    elif expected_type == 'number':
        if type(val) not in (int, float) or not math.isfinite(float(val)):
            raise ToolError(f'参数 {prop_name} 须为有效数字', code='invalid_params')
        if 'minimum' in spec and float(val) < float(spec['minimum']):
            raise ToolError(f'参数 {prop_name} 不能小于 {spec["minimum"]}', code='invalid_params')
        if 'maximum' in spec and float(val) > float(spec['maximum']):
            raise ToolError(f'参数 {prop_name} 不能大于 {spec["maximum"]}', code='invalid_params')
    elif expected_type == 'boolean':
        if type(val) is not bool:
            raise ToolError(f'参数 {prop_name} 须为布尔值', code='invalid_params')
    elif expected_type == 'array':
        if not isinstance(val, list):
            raise ToolError(f'参数 {prop_name} 须为数组', code='invalid_params')
        max_items = spec.get('maxItems')
        if isinstance(max_items, int) and len(val) > max_items:
            raise ToolError(f'参数 {prop_name} 最多包含 {max_items} 项', code='invalid_params')
        item_spec = spec.get('items')
        if isinstance(item_spec, dict):
            for idx, elem in enumerate(val):
                _validate_schema_value(f'{prop_name}[{idx}]', elem, item_spec)
    elif expected_type == 'object':
        if not isinstance(val, dict):
            raise ToolError(f'参数 {prop_name} 须为对象', code='invalid_params')


def validate_tool_arguments(schema: dict[str, Any], args: dict[str, Any]) -> None:
    """Enforce required fields, property types, and additionalProperties=False."""
    props = schema.get('properties') or {}
    required = schema.get('required') or ()
    for req_key in required:
        if req_key not in args or args[req_key] is None:
            raise ToolError(f'缺少必填参数：{req_key}', code='invalid_params')
    if schema.get('additionalProperties') is False:
        unknown = [k for k in args if k not in props]
        if unknown:
            raise ToolError(f'不支持的未知参数：{unknown[0]}', code='invalid_params')
    for k, v in args.items():
        if v is None:
            continue
        spec = props.get(k)
        if isinstance(spec, dict):
            _validate_schema_value(k, v, spec)
