"""Base classes for the API request models."""

from typing import ClassVar

from pydantic import BaseModel, ConfigDict, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")  # unknown fields are rejected


class Patch(Strict):
    """Partial update: omitted = unchanged; fields in NON_NULL can't be set to null."""
    NON_NULL: ClassVar[tuple[str, ...]] = ()
    expected_version: int | None = None

    @model_validator(mode="after")
    def _reject_null(self) -> "Patch":
        for name in self.NON_NULL:
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self
