"""Which method answers which request."""
from __future__ import annotations

import re
from typing import Any, Callable, NamedTuple

ID = r'([1-9]\d{0,14})'


def route(method: str | tuple[str, ...], path: str, *, own_auth: bool = False):
    """Mark the method that answers `path`.

    `{id}` stands for a number; it and any other group become arguments. `*`
    takes every request method. Paths under /api/admin/ need a signed-in
    administrator before the method runs, unless it checks that itself (`own_auth`).
    """
    def mark(answer):
        answer.routes = getattr(answer, 'routes', ()) + ((method, path, own_auth),)
        return answer
    return mark


class Found(NamedTuple):
    answer: Callable[..., Any]
    args: tuple[str, ...]
    own_auth: bool


class RouteTable:
    def __init__(self, handler: type) -> None:
        self._exact: dict[str, list] = {}
        self._patterns: list = []
        for name in dir(handler):
            answer = getattr(handler, name)
            for method, path, own_auth in getattr(answer, 'routes', ()):
                methods = (method,) if isinstance(method, str) else method
                if '{' in path or '(' in path or '*' in path:
                    self._patterns.append((re.compile(path.replace('{id}', ID)), methods, answer, own_auth))
                else:
                    self._exact.setdefault(path, []).append((methods, answer, own_auth))

    def find(self, method: str, path: str) -> Found | None:
        for methods, answer, own_auth in self._exact.get(path, ()):
            if method in methods or '*' in methods:
                return Found(answer, (), own_auth)
        for pattern, methods, answer, own_auth in self._patterns:
            if method in methods or '*' in methods:
                match = pattern.fullmatch(path)
                if match:
                    return Found(answer, match.groups(), own_auth)
        return None
