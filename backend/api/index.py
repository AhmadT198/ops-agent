"""Vercel serverless entrypoint: every path is rewritten here (see vercel.json)."""

from opsagent.api.app import app

__all__ = ["app"]
