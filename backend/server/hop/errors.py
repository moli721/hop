"""The error every part of the service raises to answer a request with a message."""
from __future__ import annotations



class Problem(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message
