"""Data that moves through the pipeline."""

import hashlib
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .claude import Usage

Tier = Literal["hot", "warm", "cold"]

# Personal mailbox providers: their domain says nothing about the lead's company.
FREE_MAIL = frozenset(
    {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com",
     "icloud.com", "me.com", "aol.com", "proton.me", "protonmail.com"}
)


class Lead(BaseModel):
    """A website enquiry."""

    model_config = ConfigDict(str_strip_whitespace=True)

    email: str = Field(max_length=254)
    first_name: str = Field(default="", max_length=100)
    last_name: str = Field(default="", max_length=100)
    company: str = Field(default="", max_length=200)
    job_title: str = Field(default="", max_length=200)
    message: str = Field(min_length=1, max_length=5000)
    submission_id: str = Field(default="", max_length=100)

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        value = value.lower()
        if not re.fullmatch(r"[^@\s/?#]+@[^@\s/?#]+\.[^@\s/?#]+", value):
            raise ValueError("not a valid email address")
        return value

    @property
    def lead_id(self) -> str:
        """Same submission, same id. This is what makes a repeat safe."""
        source = self.submission_id or f"{self.email}\n{self.message}"
        return hashlib.sha256(source.encode()).hexdigest()[:32]

    @property
    def company_domain(self) -> str:
        domain = self.email.rsplit("@", 1)[1]
        return "" if domain in FREE_MAIL else domain


class Assessment(BaseModel):
    """What the model is allowed to say about a lead. It cannot choose an action."""

    fit: int = Field(description="0-10: how well the company and role suit a B2B AI services firm")
    intent: int = Field(description="0-10: how clearly they want to buy something")
    urgency: int = Field(description="0-10: how soon they need it; 0 when no timing is given")
    summary: str = Field(description="One or two plain sentences for the sales rep")
    next_step: str = Field(description="One concrete suggested next step for the sales rep")

    @field_validator("fit", "intent", "urgency")
    @classmethod
    def _in_range(cls, value: int) -> int:
        if not 0 <= value <= 10:
            raise ValueError("must be from 0 to 10")
        return value


class Qualification(BaseModel):
    score: int
    tier: Tier
    summary: str
    next_step: str
    fit: int
    intent: int
    urgency: int
    source: Literal["claude", "rules"]
    usage: Usage = Field(default_factory=Usage, exclude=True)


class SyncResult(BaseModel):
    lead_id: str
    contact_id: str
    contact_created: bool
    company_id: str | None = None
    deal_id: str | None = None
    deal_created: bool = False
    already_processed: bool = False
    kept_score: int | None = None  # the contact's higher score, kept while its deal is open
    reply_drafted: bool = False
    qualification: Qualification | None = None
