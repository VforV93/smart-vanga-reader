"""Minimal protobuf wire-format reader for the MangaPlus API.

MangaPlus answers ``application/x-protobuf`` and nothing else — the
``?format=json`` escape hatch that older write-ups mention now returns
403. So something has to decode protobuf.

**Why a hand-rolled decoder instead of the ``protobuf`` runtime.** The
published ``.proto`` for this API is ~1300 lines covering the whole
Android app: comments, subscriptions, ad networks, push tokens. We call
four endpoints and read about twenty fields. Generating and vendoring
that schema would add a codegen step plus a runtime dependency in both
the API and the worker images, to decode messages we then throw away.
The wire format itself is four wire types and a varint (see
``developers.google.com/protocol-buffers/docs/encoding``); reading the
handful of fields we care about is the smaller, more honest artifact.

The trade-off is real and worth stating: unknown fields are skipped
rather than round-tripped, and **packed repeated scalars are not
supported** — no field we read is one (every repeated field below holds
messages). If a future field breaks that assumption,
:func:`decode` raises rather than silently dropping it.

Field numbers are interface facts about a third-party service, obtained
by inspecting the app's schema. Only the ones we actually read are
transcribed here.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

_WIRE_VARINT = 0
_WIRE_64BIT = 1
_WIRE_LEN = 2
_WIRE_32BIT = 5


class ProtoError(Exception):
    """Malformed or unsupported protobuf payload."""


@dataclass(frozen=True)
class F:
    """One field we care about: what to call it and how to read it."""

    name: str
    kind: str  # "int" | "bool" | "str" | "msg"
    schema: Mapping[int, F] | None = None
    repeated: bool = False

    def __post_init__(self) -> None:
        if self.kind == "msg" and self.schema is None:
            raise ValueError(f"{self.name}: message field needs a schema")


Schema = Mapping[int, F]


def _read_varint(buf: bytes, i: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while True:
        if i >= len(buf):
            raise ProtoError("truncated varint")
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, i
        shift += 7
        if shift > 63:
            raise ProtoError("varint exceeds 64 bits")


def decode(data: bytes, schema: Schema) -> dict[str, Any]:
    """Decode ``data`` into a dict, keeping only fields named in ``schema``.

    Repeated fields always come back as lists (empty when absent).
    Scalar fields are absent from the result when the encoder omitted
    them — which protobuf does for every default value, so an English
    title simply has no ``language`` field at all. Callers must supply
    their own defaults; see :func:`svr.download.mangaplus.client._language_of`.
    """
    out: dict[str, Any] = {
        f.name: [] for f in schema.values() if f.repeated
    }
    i = 0
    n = len(data)
    while i < n:
        tag, i = _read_varint(data, i)
        field_no, wire = tag >> 3, tag & 0x07
        if field_no == 0:
            raise ProtoError("field number 0 is not valid")

        if wire == _WIRE_VARINT:
            raw, i = _read_varint(data, i)
        elif wire == _WIRE_LEN:
            length, i = _read_varint(data, i)
            if i + length > n:
                raise ProtoError("length-delimited field overruns buffer")
            raw = data[i : i + length]
            i += length
        elif wire == _WIRE_64BIT:
            raw, i = int.from_bytes(data[i : i + 8], "little"), i + 8
        elif wire == _WIRE_32BIT:
            raw, i = int.from_bytes(data[i : i + 4], "little"), i + 4
        else:
            raise ProtoError(f"unsupported wire type {wire}")

        spec = schema.get(field_no)
        if spec is None:
            continue  # not a field we read

        value = _coerce(spec, raw, wire)
        if spec.repeated:
            out[spec.name].append(value)
        else:
            out[spec.name] = value
    return out


def _coerce(spec: F, raw: Any, wire: int) -> Any:
    if spec.kind == "msg":
        if wire != _WIRE_LEN:
            raise ProtoError(f"{spec.name}: expected a message, got wire type {wire}")
        assert spec.schema is not None
        return decode(raw, spec.schema)
    if spec.kind == "str":
        if wire != _WIRE_LEN:
            raise ProtoError(f"{spec.name}: expected a string, got wire type {wire}")
        return raw.decode("utf-8", errors="replace")
    if wire == _WIRE_LEN:
        # Only packed repeated scalars arrive this way, and we read none.
        raise ProtoError(f"{spec.name}: packed repeated scalars are not supported")
    if spec.kind == "bool":
        return bool(raw)
    if spec.kind == "int":
        return raw
    raise ProtoError(f"{spec.name}: unknown kind {spec.kind!r}")


# ── Schemas (only the fields we read) ────────────────────────────────────

POPUP_OS_DEFAULT: Schema = {
    1: F("subject", "str"),
    2: F("body", "str"),
}

ERROR_RESULT: Schema = {
    1: F("action", "int"),
    2: F("english_popup", "msg", POPUP_OS_DEFAULT),
    4: F("debug_info", "str"),
}

REGISTRATION_DATA: Schema = {
    1: F("device_secret", "str"),
}

TITLE: Schema = {
    1: F("title_id", "int"),
    2: F("name", "str"),
    3: F("author", "str"),
    4: F("portrait_image_url", "str"),
    7: F("language", "int"),
}

ALL_TITLES_GROUP: Schema = {
    1: F("the_title", "str"),
    2: F("titles", "msg", TITLE, repeated=True),
}

SEARCH_VIEW: Schema = {
    3: F("all_titles_group", "msg", ALL_TITLES_GROUP, repeated=True),
}

CHAPTER: Schema = {
    1: F("title_id", "int"),
    2: F("chapter_id", "int"),
    3: F("name", "str"),
    4: F("sub_title", "str"),
    5: F("thumbnail_url", "str"),
    6: F("start_timestamp", "int"),
    7: F("end_timestamp", "int"),
    8: F("already_viewed", "bool"),
    # Access tier. Observed values: 0 and 1 are readable, 3 is
    # subscription-only. See CHAPTER_TYPE_SUBSCRIPTION.
    16: F("chapter_type", "int"),
}

TITLE_LANGUAGES: Schema = {
    1: F("title_id", "int"),
    2: F("language", "int"),
}

# TitleLabels.releaseSchedule — the series' publishing cadence, which is
# also how MangaPlus signals completed / one-shot / hiatus. See
# RELEASE_SCHEDULE_STATUS in client.py for the value mapping.
TITLE_LABELS: Schema = {
    1: F("release_schedule", "int"),
}

TITLE_DETAIL_VIEW: Schema = {
    1: F("title", "msg", TITLE),
    3: F("overview", "str"),
    7: F("viewing_period_description", "str"),
    27: F("title_languages", "msg", TITLE_LANGUAGES, repeated=True),
    30: F("region_code", "str"),
    32: F("title_labels", "msg", TITLE_LABELS),
    35: F("is_first_time_free", "bool"),
    38: F("chapters", "msg", CHAPTER, repeated=True),
}

MANGA_PAGE: Schema = {
    1: F("image_url", "str"),
    2: F("width", "int"),
    3: F("height", "int"),
    4: F("type", "int"),
    5: F("encryption_key", "str"),
}

LAST_PAGE: Schema = {
    1: F("current_chapter", "msg", CHAPTER),
}

PAGE: Schema = {
    1: F("manga_page", "msg", MANGA_PAGE),
    # The end-of-chapter card. Read only because it is the one place the
    # viewer response carries the chapter's prose subtitle.
    3: F("last_page", "msg", LAST_PAGE),
}

MANGA_VIEWER: Schema = {
    1: F("pages", "msg", PAGE, repeated=True),
    2: F("chapter_id", "int"),
    5: F("title_name", "str"),
    6: F("chapter_name", "str"),
    9: F("title_id", "int"),
    11: F("region_code", "str"),
    15: F("title_language", "str"),
}

SUCCESS_RESULT: Schema = {
    2: F("registration_data", "msg", REGISTRATION_DATA),
    8: F("title_detail_view", "msg", TITLE_DETAIL_VIEW),
    10: F("manga_viewer", "msg", MANGA_VIEWER),
    35: F("search_view", "msg", SEARCH_VIEW),
}

RESPONSE: Schema = {
    1: F("success", "msg", SUCCESS_RESULT),
    2: F("error", "msg", ERROR_RESULT),
}

# Language enum -> the code MangaPlus uses in query strings. ENGLISH is 0,
# which protobuf omits entirely, so an absent field means English.
LANGUAGE_CODES: dict[int, str] = {
    0: "eng",
    1: "esp",
    2: "fra",
    3: "ind",
    4: "ptb",
    5: "rus",
    6: "tha",
    7: "deu",
    8: "ita",
    9: "vie",
}
