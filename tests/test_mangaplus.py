"""Tests for the MangaPlus connector.

Two kinds of coverage here:

* **Frozen real responses.** ``tests/fixtures/mangaplus_*.bin`` are raw
  protobuf bodies captured from the live API — metadata only, no page
  artwork. They pin the decoder against the wire format as it actually
  is, which is the part most likely to drift.
* **Synthetic messages.** Error handling, device rotation and the
  catalogue are driven with hand-built protobuf so a test can produce a
  ``GEOIP_BLOCKING`` or ``UNAUTHORIZED`` response on demand — neither is
  reproducible against the live service.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from svr.download.base import (
    ChapterNotFoundError,
    ChapterUnavailableError,
    InvalidUrlError,
    SourceUnreachableError,
)
from svr.download.mangaplus import client as client_mod
from svr.download.mangaplus import proto
from svr.download.mangaplus.catalogue import TitleCatalogue
from svr.download.mangaplus.client import (
    MangaPlusApiError,
    MangaPlusClient,
    RegionBlockedError,
    TitleRef,
)
from svr.download.mangaplus.download import (
    decrypt_image,
    normalize_chapter_name,
    parse_viewer_url,
    viewer_url,
)

_FIXTURES = Path(__file__).parent / "fixtures"


def _fixture(name: str) -> bytes:
    return (_FIXTURES / f"mangaplus_{name}.bin").read_bytes()


# ── a minimal protobuf encoder, for building synthetic responses ─────────


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _tag(field: int, wire: int) -> bytes:
    return _varint(field << 3 | wire)


def enc_msg(field: int, payload: bytes) -> bytes:
    return _tag(field, 2) + _varint(len(payload)) + payload


def enc_str(field: int, value: str) -> bytes:
    return enc_msg(field, value.encode())


def enc_int(field: int, value: int) -> bytes:
    return _tag(field, 0) + _varint(value)


def error_response(action: int, subject: str = "Nope", body: str = "no") -> bytes:
    popup = enc_str(1, subject) + enc_str(2, body)
    err = enc_int(1, action) + enc_msg(2, popup)
    return enc_msg(2, err)


def register_response(secret: str) -> bytes:
    return enc_msg(1, enc_msg(2, enc_str(1, secret)))


# ── decoder ──────────────────────────────────────────────────────────────


class TestProtoDecode:
    def test_reads_scalars_and_nesting(self):
        schema = {
            1: proto.F("n", "int"),
            2: proto.F("s", "str"),
            3: proto.F("flag", "bool"),
            4: proto.F("inner", "msg", {1: proto.F("x", "int")}),
        }
        data = enc_int(1, 300) + enc_str(2, "hi") + enc_int(3, 1) + enc_msg(
            4, enc_int(1, 7)
        )
        assert proto.decode(data, schema) == {
            "n": 300,
            "s": "hi",
            "flag": True,
            "inner": {"x": 7},
        }

    def test_repeated_fields_collect_in_order(self):
        schema = {1: proto.F("items", "msg", {1: proto.F("v", "int")}, repeated=True)}
        data = b"".join(enc_msg(1, enc_int(1, v)) for v in (1, 2, 3))
        assert proto.decode(data, schema) == {"items": [{"v": 1}, {"v": 2}, {"v": 3}]}

    def test_repeated_field_is_empty_list_when_absent(self):
        schema = {1: proto.F("items", "msg", {1: proto.F("v", "int")}, repeated=True)}
        assert proto.decode(b"", schema) == {"items": []}

    def test_unknown_fields_are_skipped(self):
        schema = {1: proto.F("keep", "int")}
        data = enc_int(1, 5) + enc_str(9, "ignored") + enc_int(7, 99)
        assert proto.decode(data, schema) == {"keep": 5}

    def test_absent_scalar_is_absent_not_defaulted(self):
        # protobuf omits default values; callers must supply their own.
        schema = {1: proto.F("n", "int"), 2: proto.F("s", "str")}
        assert proto.decode(enc_int(1, 4), schema) == {"n": 4}

    def test_truncated_payload_raises(self):
        with pytest.raises(proto.ProtoError):
            proto.decode(_tag(1, 2) + _varint(50) + b"short", {1: proto.F("s", "str")})

    def test_packed_repeated_scalar_is_rejected_loudly(self):
        # We read no packed field; silently dropping one would be worse.
        schema = {1: proto.F("nums", "int", repeated=True)}
        with pytest.raises(proto.ProtoError, match="packed"):
            proto.decode(enc_msg(1, _varint(1) + _varint(2)), schema)

    def test_message_field_needs_a_schema(self):
        with pytest.raises(ValueError):
            proto.F("bad", "msg")


class TestFrozenResponses:
    """Decode real captured API bodies."""

    def test_register(self):
        msg = proto.decode(_fixture("register"), proto.RESPONSE)
        secret = msg["success"]["registration_data"]["device_secret"]
        assert len(secret) == 32 and secret.isalnum()

    def test_title_detail(self):
        msg = proto.decode(_fixture("title_detail"), proto.RESPONSE)
        view = msg["success"]["title_detail_view"]
        assert view["title"]["name"] == "Apple to Orange"
        # A one-shot: exactly one chapter.
        assert len(view["chapters"]) == 1
        chapter = view["chapters"][0]
        assert chapter["chapter_id"] > 0
        assert chapter["title_id"] == view["title"]["title_id"]

    def test_title_detail_english_has_no_language_field(self):
        # ENGLISH is enum 0, which protobuf omits. This is the single
        # easiest thing to get wrong when filtering by language.
        view = proto.decode(_fixture("title_detail"), proto.RESPONSE)["success"][
            "title_detail_view"
        ]
        assert "language" not in view["title"]
        assert client_mod._language_of(view["title"]) == "eng"

    def test_manga_viewer_pages(self):
        msg = proto.decode(_fixture("manga_viewer"), proto.RESPONSE)
        viewer = msg["success"]["manga_viewer"]
        pages = [p["manga_page"] for p in viewer["pages"] if "manga_page" in p]
        assert len(pages) > 10
        assert all(p["image_url"].startswith("https://") for p in pages)
        assert all(p["width"] > 0 and p["height"] > 0 for p in pages)

    def test_manga_viewer_pages_are_not_encrypted(self):
        # Documented as always-encrypted by older write-ups; measured as
        # never-encrypted. If this ever fails, the XOR path goes live.
        viewer = proto.decode(_fixture("manga_viewer"), proto.RESPONSE)["success"][
            "manga_viewer"
        ]
        keys = [
            p["manga_page"].get("encryption_key")
            for p in viewer["pages"]
            if "manga_page" in p
        ]
        assert not any(keys)

    def test_error_response_decodes_popup(self):
        msg = proto.decode(_fixture("error"), proto.RESPONSE)
        assert "success" not in msg
        popup = msg["error"]["english_popup"]
        # The unregistered-client response. Alarming text, mundane cause.
        assert popup["subject"]
        assert popup["body"]


# ── URL handling ─────────────────────────────────────────────────────────


class TestViewerUrl:
    def test_parses_chapter_id(self):
        assert parse_viewer_url("https://mangaplus.shueisha.co.jp/viewer/1011210") == 1011210

    def test_trailing_slash_and_www(self):
        assert parse_viewer_url("https://www.mangaplus.shueisha.co.jp/viewer/12/") == 12

    def test_round_trips(self):
        assert parse_viewer_url(viewer_url(99)) == 99

    @pytest.mark.parametrize(
        "url",
        [
            "not a url",
            "ftp://mangaplus.shueisha.co.jp/viewer/1",
            "https://example.com/viewer/1",
            "https://mangaplus.shueisha.co.jp/titles/100020",
            "https://mangaplus.shueisha.co.jp/viewer/",
            "https://mangaplus.shueisha.co.jp/viewer/abc",
        ],
    )
    def test_rejects(self, url: str):
        with pytest.raises(InvalidUrlError):
            parse_viewer_url(url)


class TestNormalizeChapterName:
    @pytest.mark.parametrize(
        "raw,expected",
        [("#001", "1"), ("#600", "600"), ("#1190", "1190"), ("  #7 ", "7")],
    )
    def test_strips_hash_and_padding(self, raw: str, expected: str):
        assert normalize_chapter_name(raw) == expected

    @pytest.mark.parametrize("raw", ["One-Shot", "Ex", "#Special"])
    def test_passes_through_non_numeric(self, raw: str):
        assert normalize_chapter_name(raw) == raw.strip()


class TestDecryptImage:
    def test_xor_round_trips(self):
        data = bytes(range(256))
        key = "0badc0de"
        assert decrypt_image(decrypt_image(data, key), key) == data

    def test_known_vector(self):
        assert decrypt_image(b"\x00\x01\x02", "ff") == b"\xff\xfe\xfd"

    def test_empty_key_is_a_no_op(self):
        assert decrypt_image(b"abc", "") == b"abc"


# ── client transport ─────────────────────────────────────────────────────


class _FakeResponse:
    def __init__(self, content: bytes) -> None:
        self.content = content

    def raise_for_status(self) -> None:
        pass


class _FakeSession:
    """Replays queued protobuf bodies and records the requests made."""

    def __init__(self, bodies: list[bytes]) -> None:
        self._bodies = list(bodies)
        self.calls: list[tuple[str, str, dict]] = []
        self.closed = False

    def request(self, method: str, url: str, params=None, timeout=None):
        self.calls.append((method, url, dict(params or {})))
        if not self._bodies:
            raise AssertionError(f"unexpected extra request to {url}")
        return _FakeResponse(self._bodies.pop(0))

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def fake_transport(monkeypatch):
    """Install a fake session; returns a setter for the queued bodies.

    Clears any ambient ``SVR_MANGAPLUS_SECRET`` so the developer's own
    entitled secret never leaks into a test that assumes a fresh
    registration.
    """
    monkeypatch.delenv("SVR_MANGAPLUS_SECRET", raising=False)
    holder: dict[str, _FakeSession] = {}

    def install(bodies: list[bytes]) -> _FakeSession:
        session = _FakeSession(bodies)
        holder["session"] = session
        monkeypatch.setattr(client_mod, "new_session", lambda *a, **k: session)
        return session

    return install


class TestConfiguredSecret:
    """A pre-entitled secret, supplied by arg or environment.

    This is how a paid subscription is reused: the secret is used as-is,
    never registered, and never rotated away — rotation would replace it
    with a fresh, unentitled one and silently drop the subscription.
    """

    def test_explicit_secret_skips_registration(self, fake_transport):
        session = fake_transport([_fixture("title_detail")])
        client = MangaPlusClient(secret="entitled-x")
        client.title_detail(100237)

        # No register call — first request is the title lookup, and it
        # carries the configured secret.
        assert session.calls[0][0] == "GET"
        assert session.calls[0][2]["secret"] == "entitled-x"

    def test_environment_supplies_the_secret(self, fake_transport, monkeypatch):
        monkeypatch.setenv("SVR_MANGAPLUS_SECRET", "from-env")
        session = fake_transport([_fixture("title_detail")])
        MangaPlusClient().title_detail(100237)
        assert session.calls[0][2]["secret"] == "from-env"

    def test_explicit_argument_beats_the_environment(self, fake_transport, monkeypatch):
        monkeypatch.setenv("SVR_MANGAPLUS_SECRET", "from-env")
        session = fake_transport([_fixture("title_detail")])
        MangaPlusClient(secret="from-arg").title_detail(100237)
        assert session.calls[0][2]["secret"] == "from-arg"

    def test_a_configured_secret_is_never_rotated_away(self, fake_transport):
        # An unauthorized response must surface, not trigger a rotation to
        # a fresh unentitled secret.
        session = fake_transport(
            [error_response(client_mod._ACTION_UNAUTHORIZED)]
        )
        with pytest.raises(MangaPlusApiError):
            MangaPlusClient(secret="entitled-x").title_detail(100237)
        # Exactly one call: no re-register, no retry.
        assert len(session.calls) == 1


class TestClientAuth:
    def test_registers_once_and_reuses_the_secret(self, fake_transport):
        session = fake_transport(
            [register_response("secret-a"), _fixture("title_detail"),
             _fixture("title_detail")]
        )
        client = MangaPlusClient()
        client.title_detail(100237)
        client.title_detail(100237)

        methods = [c[0] for c in session.calls]
        assert methods == ["PUT", "GET", "GET"]  # one registration only
        assert all(c[2]["secret"] == "secret-a" for c in session.calls[1:])

    def test_rotates_device_on_unauthorized_and_retries(self, fake_transport):
        session = fake_transport(
            [
                register_response("stale"),
                error_response(client_mod._ACTION_UNAUTHORIZED),
                register_response("fresh"),
                _fixture("title_detail"),
            ]
        )
        client = MangaPlusClient()
        detail = client.title_detail(100237)

        assert detail.title.name == "Apple to Orange"
        # Last call carried the new secret, not the rejected one.
        assert session.calls[-1][2]["secret"] == "fresh"

    def test_gives_up_after_one_rotation(self, fake_transport):
        fake_transport(
            [
                register_response("a"),
                error_response(client_mod._ACTION_UNAUTHORIZED),
                register_response("b"),
                error_response(client_mod._ACTION_UNAUTHORIZED),
            ]
        )
        client = MangaPlusClient()
        with pytest.raises(MangaPlusApiError):
            client.title_detail(100237)

    def test_manual_rotation_mints_a_new_identity(self, fake_transport):
        session = fake_transport([register_response("one"), register_response("two")])
        client = MangaPlusClient()
        first = client.ensure_secret()
        second = client.rotate_device()
        assert (first, second) == ("one", "two")
        assert len(session.calls) == 2

    def test_geoip_block_is_a_missing_chapter(self, fake_transport):
        fake_transport(
            [register_response("a"), error_response(client_mod._ACTION_GEOIP_BLOCKING)]
        )
        client = MangaPlusClient()
        with pytest.raises(RegionBlockedError):
            client.chapter_pages(1)

    def test_maintenance_is_unreachable_not_missing(self, fake_transport):
        fake_transport(
            [register_response("a"), error_response(client_mod._ACTION_MAINTENANCE)]
        )
        client = MangaPlusClient()
        with pytest.raises(SourceUnreachableError):
            client.chapter_pages(1)


class TestLockedChapters:
    """``chapterType`` marks chapters the source will not serve us.

    Values are measured, not documented: 0 and 1 fetch fine (One Piece
    marks 1184 chapters as 1), 3 is refused with "Invalid user access".
    """

    @pytest.mark.parametrize("chapter_type,locked", [(0, False), (1, False), (3, True)])
    def test_only_type_three_is_locked(self, chapter_type: int, locked: bool):
        ref = client_mod._chapter_ref({"chapter_id": 1, "chapter_type": chapter_type})
        assert ref.locked is locked

    def test_absent_type_is_readable(self):
        # protobuf omits 0, so the free opening chapters carry no field.
        assert client_mod._chapter_ref({"chapter_id": 1}).locked is False

    def test_unknown_type_is_assumed_readable(self):
        # A new tier should fall through to the runtime error rather than
        # silently hiding chapters that would have worked.
        assert client_mod._chapter_ref({"chapter_id": 1, "chapter_type": 7}).locked is False

    def test_refused_chapter_raises_a_typed_unavailable_error(self, fake_transport):
        fake_transport(
            [
                register_response("a"),
                error_response(0, "Invalid user", "Invalid user access(11301)"),
            ]
        )
        # Must be a SourceError subclass, or the worker reports it as an
        # internal crash instead of an explainable failure.
        with pytest.raises(ChapterUnavailableError) as excinfo:
            MangaPlusClient().chapter_pages(1)
        assert isinstance(excinfo.value, ChapterNotFoundError)
        assert self_clean(str(excinfo.value))


def self_clean(text: str) -> bool:
    lowered = text.lower().replace(" ", "")
    return "mangaplus" not in lowered and "shueisha" not in lowered


class TestErrorMessagesStaySourceNeutral:
    """No error a user can see may name the upstream service.

    The worker copies ``str(e)`` straight into ``JobError.message`` and
    the search route into a 404 detail, both of which the reader
    renders. Naming the source there would put it on the site.
    """

    @staticmethod
    def _clean(text: str) -> bool:
        lowered = text.lower().replace(" ", "")
        return "mangaplus" not in lowered and "shueisha" not in lowered

    @pytest.mark.parametrize(
        "url",
        [
            "https://example.com/viewer/1",
            "https://mangaplus.shueisha.co.jp/titles/100020",
            "ftp://mangaplus.shueisha.co.jp/viewer/1",
        ],
    )
    def test_invalid_url_errors_do_not_name_the_source(self, url: str):
        with pytest.raises(InvalidUrlError) as excinfo:
            parse_viewer_url(url)
        # The submitted URL is echoed back, which is the user's own text;
        # the *prose* around it must stay neutral.
        prose = str(excinfo.value).replace(url, "")
        assert self._clean(prose), prose

    def test_api_error_hides_the_upstream_popup(self, fake_transport):
        branded = "You have been banned from MANGA Plus by SHUEISHA."
        fake_transport(
            [register_response("a"), error_response(0, "Account Banned", branded)]
        )
        with pytest.raises(MangaPlusApiError) as excinfo:
            MangaPlusClient().title_detail(1)

        assert self._clean(str(excinfo.value)), str(excinfo.value)
        # ...but the real text is still available for the log.
        assert branded in excinfo.value.detail()

    def test_region_and_maintenance_messages_are_neutral(self, fake_transport):
        fake_transport(
            [register_response("a"), error_response(client_mod._ACTION_GEOIP_BLOCKING)]
        )
        with pytest.raises(RegionBlockedError) as excinfo:
            MangaPlusClient().chapter_pages(1)
        assert self._clean(str(excinfo.value)), str(excinfo.value)

        fake_transport(
            [register_response("b"), error_response(client_mod._ACTION_MAINTENANCE)]
        )
        with pytest.raises(SourceUnreachableError) as excinfo2:
            MangaPlusClient().chapter_pages(1)
        assert self._clean(str(excinfo2.value)), str(excinfo2.value)

    def test_missing_title_and_chapter_messages_are_neutral(self, fake_transport):
        fake_transport([register_response("a"), enc_msg(1, b"")])
        with pytest.raises(ChapterNotFoundError) as excinfo:
            MangaPlusClient().title_detail(777)
        assert self._clean(str(excinfo.value)), str(excinfo.value)


class TestAttachSubscription:
    """Binding a Play Billing purchase to the secret we registered.

    The source has no login, so this is the only route to entitlement.
    Which endpoint is called matters: ``subscription_restore`` is the one
    the app uses after a reinstall, i.e. the one designed to entitle a
    freshly registered device.
    """

    def test_restores_by_default(self, fake_transport):
        session = fake_transport([register_response("a"), enc_msg(1, b"")])
        MangaPlusClient().attach_subscription("{order}", "sig")

        method, url, params = session.calls[-1]
        assert method == "PUT"
        assert url.endswith("/subscription_restore")
        assert params["purchase_data"] == "{order}"
        assert params["signature"] == "sig"
        # Entitlement attaches to *this* secret, so it must be sent.
        assert params["secret"] == "a"

    def test_first_purchase_uses_the_other_endpoint(self, fake_transport):
        session = fake_transport([register_response("a"), enc_msg(1, b"")])
        MangaPlusClient().attach_subscription("{order}", "sig", restore=False)
        assert session.calls[-1][1].endswith("/subscription")

    def test_a_rejected_purchase_raises_with_the_reason(self, fake_transport):
        fake_transport(
            [
                register_response("a"),
                error_response(0, "Validation error", "Verification failed.(11202)"),
            ]
        )
        with pytest.raises(MangaPlusApiError) as excinfo:
            MangaPlusClient().attach_subscription("{order}", "bad-sig")
        # Generic for the user, specific for whoever is debugging it.
        assert self_clean(str(excinfo.value))
        assert "11202" in excinfo.value.detail()


class TestClientEndpoints:
    def test_chapter_pages_drops_banners_and_ads(self, fake_transport):
        fake_transport([register_response("a"), _fixture("manga_viewer")])
        chapter = MangaPlusClient().chapter_pages(1)

        assert chapter.pages
        assert [p.index for p in chapter.pages] == list(
            range(1, len(chapter.pages) + 1)
        )
        assert all(p.url.startswith("https://") for p in chapter.pages)

    def test_title_detail_exposes_chapters(self, fake_transport):
        fake_transport([register_response("a"), _fixture("title_detail")])
        detail = MangaPlusClient().title_detail(100237)
        assert len(detail.chapters) == 1
        assert detail.title.language == "eng"

    @pytest.mark.parametrize(
        "release_schedule,expected",
        [(2, "ongoing"), (8, "completed"), (9, "one-shot"), (10, "hiatus"),
         (0, "unknown"), (99, "unknown")],
    )
    def test_title_detail_maps_release_schedule_to_status(
        self, fake_transport, release_schedule, expected
    ):
        # title_detail_view (field 8) with titleLabels (field 32) →
        # releaseSchedule (field 1). No title needed for a status check.
        view = enc_msg(32, enc_int(1, release_schedule))
        body = enc_msg(1, enc_msg(8, view))
        fake_transport([register_response("a"), body])
        assert MangaPlusClient().title_detail(1).status == expected

    def test_status_defaults_to_unknown_without_labels(self, fake_transport):
        body = enc_msg(1, enc_msg(8, enc_msg(1, enc_int(1, 5))))  # title only
        fake_transport([register_response("a"), body])
        assert MangaPlusClient().title_detail(5).status == "unknown"

    def test_title_detail_surfaces_language_siblings(self, fake_transport):
        # A title_detail_view (field 8) carrying titleLanguages (field 27):
        # each is {title_id=1, language=2}. English omits the language.
        def _lang(title_id: int, language: int | None) -> bytes:
            body = enc_int(1, title_id)
            if language is not None:
                body += enc_int(2, language)
            return enc_msg(27, body)

        view = _lang(100017, None) + _lang(200019, 1) + _lang(100080, 6)  # eng, esp, tha
        body = enc_msg(1, enc_msg(8, view))
        fake_transport([register_response("a"), body])

        detail = MangaPlusClient().title_detail(100017)
        assert [(lt.language, lt.title_id) for lt in detail.language_titles] == [
            ("eng", 100017),
            ("esp", 200019),
            ("tha", 100080),
        ]


# ── catalogue ────────────────────────────────────────────────────────────


def _title(title_id: int, name: str, author: str = "A", language: str = "eng"):
    return TitleRef(title_id, name, author, language, None)


class _StubClient:
    def __init__(self, titles, fail: bool = False) -> None:
        self._titles = titles
        self._fail = fail
        self.fetches = 0
        self.closed = False

    def fetch_catalogue(self):
        self.fetches += 1
        if self._fail:
            raise SourceUnreachableError("boom")
        return self._titles

    def close(self) -> None:
        self.closed = True


class TestCatalogue:
    def _catalogue(self, titles, ttl=3600.0):
        stub = _StubClient(titles)
        return TitleCatalogue(lambda: stub, ttl_seconds=ttl), stub

    def test_fetches_once_while_fresh(self):
        cat, stub = self._catalogue([_title(1, "One Piece")])
        cat.search("one")
        cat.search("piece")
        assert stub.fetches == 1

    def test_refreshes_after_ttl_on_access(self):
        cat, stub = self._catalogue([_title(1, "One Piece")], ttl=0.0)
        cat.search("one")
        time.sleep(0.01)
        cat.search("one")
        assert stub.fetches == 2

    def test_idle_deployment_does_no_work(self):
        # Staleness is only ever evaluated on access — nothing wakes up.
        cat, stub = self._catalogue([_title(1, "One Piece")], ttl=0.0)
        cat.warm()
        time.sleep(0.01)
        assert stub.fetches == 1

    def test_closes_the_client_it_opened(self):
        cat, stub = self._catalogue([_title(1, "One Piece")])
        cat.search("one")
        assert stub.closed

    def test_serves_stale_copy_when_refresh_fails(self):
        stub = _StubClient([_title(1, "One Piece")])
        cat = TitleCatalogue(lambda: stub, ttl_seconds=0.0)
        cat.search("one")

        stub._fail = True
        time.sleep(0.01)
        # Still answers from the previous copy rather than erroring.
        assert [t.name for t in cat.search("one")] == ["One Piece"]
        assert cat.stats().last_error is not None

    def test_first_load_failure_propagates(self):
        cat = TitleCatalogue(lambda: _StubClient([], fail=True))
        with pytest.raises(SourceUnreachableError):
            cat.search("anything")

    def test_ranks_exact_then_prefix_then_substring(self):
        cat, _ = self._catalogue(
            [
                _title(1, "The One Piece Companion"),
                _title(2, "One Piece Party"),
                _title(3, "One Piece"),
            ]
        )
        assert [t.title_id for t in cat.search("one piece")] == [3, 2, 1]

    def test_matches_author(self):
        cat, _ = self._catalogue([_title(1, "One Piece", author="Eiichiro Oda")])
        assert len(cat.search("oda")) == 1

    def test_folds_accents_and_case(self):
        cat, _ = self._catalogue([_title(1, "Jūjutsu Kaisen")])
        assert len(cat.search("jujutsu")) == 1
        assert len(cat.search("JUJUTSU")) == 1

    def test_filters_by_language(self):
        cat, _ = self._catalogue(
            [_title(1, "One Piece"), _title(2, "One Piece", language="esp")]
        )
        assert [t.title_id for t in cat.search("one piece")] == [1]
        assert [t.title_id for t in cat.search("one piece", language="esp")] == [2]

    def test_blank_query_matches_nothing(self):
        cat, _ = self._catalogue([_title(1, "One Piece")])
        assert cat.search("   ") == []

    def test_honours_limit(self):
        cat, _ = self._catalogue([_title(i, f"Title {i}") for i in range(20)])
        assert len(cat.search("title", limit=5)) == 5

    def test_stats_report_age_and_count(self):
        cat, _ = self._catalogue([_title(1, "One Piece")])
        assert cat.stats().age_seconds is None
        cat.search("one")
        stats = cat.stats()
        assert stats.title_count == 1
        assert stats.age_seconds is not None
