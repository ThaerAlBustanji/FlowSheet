"""The fixed, application-defined template that uploaded data is standardized into.

Field `key`s are stable identifiers used by mappings and must never be renamed
once released; `label`s are for display only. Bump `version` whenever fields or
their meaning change, so stored mappings can detect that they are out of date.
"""

import re
from dataclasses import dataclass

# Every type here must have a converter in imports/transform.py.
SUPPORTED_FIELD_TYPES = frozenset({"text", "date"})

# How each type is described to users; must cover every supported type.
FIELD_TYPE_LABELS = {"text": "Text", "date": "Date"}
FIELD_TYPE_HINTS = {
    "text": "Any value. Numbers and true/false values are kept as they are displayed.",
    "date": "Excel date cells or YYYY-MM-DD text. Other formats are flagged, never guessed.",
}

if set(FIELD_TYPE_LABELS) != SUPPORTED_FIELD_TYPES or set(FIELD_TYPE_HINTS) != SUPPORTED_FIELD_TYPES:
    raise ValueError("Every supported field type needs a label and a hint")

# Output keys for preserved, unmapped source columns use this prefix.
RESERVED_KEY_PREFIX = "source_"

_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")


@dataclass(frozen=True)
class TemplateField:
    key: str
    label: str
    type: str
    description: str
    required: bool = False
    aliases: tuple = ()  # lower-case header names for future rule-based matching

    def __post_init__(self):
        if not isinstance(self.key, str) or not _KEY_PATTERN.match(self.key):
            raise ValueError(f"Invalid template field key: {self.key!r}")
        if self.key.startswith(RESERVED_KEY_PREFIX):
            raise ValueError(f"Template field key {self.key!r} uses the reserved prefix")
        if self.type not in SUPPORTED_FIELD_TYPES:
            raise ValueError(f"Unsupported type {self.type!r} for field {self.key!r}")
        if not self.label.strip():
            raise ValueError(f"Template field {self.key!r} needs a label")
        if not isinstance(self.aliases, tuple):
            raise ValueError(f"Aliases for field {self.key!r} must be a tuple")

    @property
    def type_label(self):
        return FIELD_TYPE_LABELS[self.type]

    @property
    def type_hint(self):
        return FIELD_TYPE_HINTS[self.type]


@dataclass(frozen=True)
class Template:
    key: str
    version: int
    fields: tuple

    def __post_init__(self):
        if not isinstance(self.key, str) or not _KEY_PATTERN.match(self.key):
            raise ValueError(f"Invalid template key: {self.key!r}")
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version < 1:
            raise ValueError("Template version must be a positive integer")
        if not isinstance(self.fields, tuple) or not self.fields:
            raise ValueError("A template needs a non-empty tuple of fields")
        keys = [field.key for field in self.fields]
        duplicates = sorted({key for key in keys if keys.count(key) > 1})
        if duplicates:
            raise ValueError(f"Duplicate template field keys: {', '.join(duplicates)}")

    @property
    def keys(self):
        return tuple(field.key for field in self.fields)

    def get_field(self, key):
        for field in self.fields:
            if field.key == key:
                return field
        return None


STANDARD_TEMPLATE = Template(
    key="standard",
    version=1,
    fields=(
        TemplateField(
            key="record_id",
            label="Identifier",
            type="text",
            description="A value that identifies the record, such as an ID, code or reference number.",
            aliases=("id", "identifier", "record id", "reference", "ref", "code", "key"),
        ),
        TemplateField(
            key="name_or_title",
            label="Name or Title",
            type="text",
            description="The main human-readable name or title of the record.",
            aliases=("name", "title", "full name", "item name", "product name", "subject"),
        ),
        TemplateField(
            key="date",
            label="Date",
            type="date",
            description="The main calendar date associated with the record.",
            aliases=("date", "created", "created at", "created on", "day"),
        ),
        TemplateField(
            key="category",
            label="Category",
            type="text",
            description="A grouping or classification the record belongs to.",
            aliases=("category", "type", "group", "class", "kind", "classification", "segment"),
        ),
        TemplateField(
            key="description",
            label="Description",
            type="text",
            description="Free-text details, notes or comments about the record.",
            aliases=("description", "details", "notes", "note", "comments", "remarks", "summary"),
        ),
    ),
)
