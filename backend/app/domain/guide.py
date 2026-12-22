"""Grounded travel advice: where each piece of text came from."""

from pydantic import BaseModel


class Source(BaseModel):
    n: int
    label: str      # e.g. "Manali › Stay safe"
    url: str


class GuideTip(BaseModel):
    text: str
    source: Source
