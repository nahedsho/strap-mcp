"""Forgiving input models for tool arguments.

MCP clients (and the models driving them) rarely send exactly the field names
and shapes a schema expects. :class:`Lenient` normalises input before
validation:

* field names are matched case-insensitively, plus per-model ``ALIASES``
  (e.g. ``n`` / ``id`` / ``node`` for a joint number);
* a single value is accepted where a list is expected (``"163 TO 1304"`` or
  ``5`` → ``["163 TO 1304"]`` / ``[5]``); DOF/end-code strings such as
  ``"X1 X2 X3"`` are split into words;
* unknown fields are rejected with their name, so typos are reported instead
  of silently ignored.

:func:`describe_errors` turns a pydantic ``ValidationError`` into one readable
line that also lists the accepted fields.
"""

from __future__ import annotations

import typing
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

#: List fields whose single-string form is a space-separated list of codes.
_WORD_LISTS = frozenset({"codes", "ends"})


class Lenient(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: canonical field -> accepted alternative names
    ALIASES: ClassVar[dict[str, tuple[str, ...]]] = {}

    @model_validator(mode="before")
    @classmethod
    def _normalise(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        lookup = {name.lower(): name for name in cls.model_fields}
        for target, alternatives in cls.ALIASES.items():
            for alt in alternatives:
                lookup.setdefault(alt.lower(), target)
        out: dict[str, Any] = {}
        for key, value in data.items():
            out[lookup.get(str(key).lower(), key)] = value
        for name, info in cls.model_fields.items():
            value = out.get(name)
            if typing.get_origin(info.annotation) is list and isinstance(value, (str, int, float)):
                out[name] = str(value).split() if name in _WORD_LISTS else [value]
        return out

    @classmethod
    def accepted_fields(cls) -> str:
        parts = []
        for name in cls.model_fields:
            alts = cls.ALIASES.get(name)
            parts.append(f"{name} (or {'/'.join(alts)})" if alts else name)
        return ", ".join(parts)


def describe_errors(cls: type[BaseModel], exc: ValidationError, where: str = "") -> str:
    details = "; ".join(
        f"{'.'.join(str(p) for p in err['loc']) or 'item'}: {err['msg']}" for err in exc.errors())
    accepted = cls.accepted_fields() if issubclass(cls, Lenient) else ", ".join(cls.model_fields)
    prefix = f"{cls.__name__}{' ' + where if where else ''}"
    return f"{prefix}: {details}. Accepted fields: {accepted}"
