"""Errors shared by the computer actions and the platform layers."""
from __future__ import annotations


class ActionError(Exception):
    """The action could not run; reported to Claude as an error result."""


class Interrupted(Exception):
    """The user stopped the agent or grabbed the mouse."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason  # "stopped" | "takeover"
