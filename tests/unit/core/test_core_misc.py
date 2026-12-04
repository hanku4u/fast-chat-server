import random
import string
from pathlib import Path
from typing import Any

import canonicaljson
import pytest
import signedjson.key
import signedjson.sign

from fast_chat_server.core.canonical_json import CanonicalJSONError, encode_canonical_json
from fast_chat_server.core.encoding import decode_base64, encode_base64
from fast_chat_server.core.hashing import (
    HashMismatchError,
    check_content_hash,
    compute_event_id,
    hash_and_sign_event,
)
from fast_chat_server.core.ids import (
    InvalidIdError,
    RoomID,
    UserID,
    normalize_localpart,
    parse_server_name,
)
from fast_chat_server.core.room_versions import (
    CREATABLE_ROOM_VERSIONS,
    UnsupportedRoomVersionError,
    get_room_version,
)
from fast_chat_server.core.signing import (
    SignatureError,
    SigningKey,
    VerifyKey,
    load_or_create_signing_key,
    sign_json,
    verify_signed_json,
)

# --- canonical JSON -----------------------------------------------------------


def test_strict_rejects_floats_and_large_ints() -> None:
    with pytest.raises(CanonicalJSONError):
        encode_canonical_json({"a": 1.5})
    with pytest.raises(CanonicalJSONError):
        encode_canonical_json({"a": 2**53})
    with pytest.raises(CanonicalJSONError):
        encode_canonical_json({"a": -(2**53)})
    assert encode_canonical_json({"a": 1.5}, strict=False) == b'{"a":1.5}'


def test_rejects_non_json_types() -> None:
    with pytest.raises(CanonicalJSONError):
        encode_canonical_json({"a": {1, 2}})
    with pytest.raises(CanonicalJSONError):
        encode_canonical_json({1: "a"})


def _random_json(rng: random.Random, depth: int = 0) -> Any:
    kind = rng.randrange(7 if depth < 4 else 5)
    if kind == 0:
        return rng.randint(-(2**53) + 1, 2**53 - 1)
    if kind == 1:
        alphabet = string.printable + "日本語\u2028\u0000\u001f\U0001f600é"
        return "".join(rng.choice(alphabet) for _ in range(rng.randrange(8)))
    if kind == 2:
        return rng.choice([True, False, None])
    if kind == 3:
        return rng.randint(-5, 5)
    if kind == 4:
        return ""
    if kind == 5:
        return [_random_json(rng, depth + 1) for _ in range(rng.randrange(4))]
    return {
        "".join(rng.choice("abcXYZ_é日\U0001f600") for _ in range(rng.randrange(1, 5))): (
            _random_json(rng, depth + 1)
        )
        for _ in range(rng.randrange(5))
    }


def test_canonical_json_matches_reference_library() -> None:
    rng = random.Random(1234)
    for _ in range(2000):
        value = {"v": _random_json(rng)}
        assert encode_canonical_json(value) == canonicaljson.encode_canonical_json(value)


def test_signatures_match_reference_library() -> None:
    rng = random.Random(99)
    key = SigningKey.generate("x1")
    ref_key = signedjson.key.decode_signing_key_base64(
        "ed25519", "x1", encode_base64(bytes(key.key))
    )
    for _ in range(200):
        obj = {"payload": _random_json(rng), "unsigned": {"ignored": True}}
        ours = sign_json(obj, "example.org", key)
        theirs = signedjson.sign.sign_json(dict(obj), "example.org", ref_key)
        assert ours["signatures"] == theirs["signatures"]
        signedjson.sign.verify_signed_json(
            ours, "example.org", signedjson.key.get_verify_key(ref_key)
        )


# --- base64 -------------------------------------------------------------------


@pytest.mark.parametrize("data", [b"", b"f", b"fo", b"foo", b"\xff\xfe\xfd\xfc"])
def test_base64_roundtrip(data: bytes) -> None:
    for urlsafe in (False, True):
        encoded = encode_base64(data, urlsafe=urlsafe)
        assert "=" not in encoded
        assert decode_base64(encoded) == data


def test_base64_accepts_padding() -> None:
    assert decode_base64("Zm8=") == b"fo"


# --- signing --------------------------------------------------------------------


def test_signing_key_line_roundtrip(tmp_path: Path) -> None:
    key = SigningKey.generate()
    assert SigningKey.from_line(key.to_line()).to_line() == key.to_line()
    path = tmp_path / "keys" / "server.signing.key"
    created = load_or_create_signing_key(path)
    assert path.stat().st_mode & 0o777 == 0o600
    assert load_or_create_signing_key(path).to_line() == created.to_line()


def test_verify_detects_tampering_and_ignores_unsigned() -> None:
    key = SigningKey.generate()
    signed = sign_json({"a": 1}, "s", key)
    signed["unsigned"] = {"anything": 1}
    verify_signed_json(signed, "s", key.verify_key)
    signed["a"] = 2
    with pytest.raises(SignatureError):
        verify_signed_json(signed, "s", key.verify_key)
    with pytest.raises(SignatureError):
        verify_signed_json({"a": 1}, "s", key.verify_key)


def test_sign_keeps_existing_signatures() -> None:
    k1, k2 = SigningKey.generate("1"), SigningKey.generate("2")
    signed = sign_json(sign_json({"a": 1}, "one", k1), "two", k2)
    verify_signed_json(signed, "one", k1.verify_key)
    verify_signed_json(signed, "two", k2.verify_key)


def test_verify_key_from_base64() -> None:
    key = SigningKey.generate("abc")
    vk = VerifyKey.from_base64("ed25519:abc", key.verify_key.public_base64)
    verify_signed_json(sign_json({}, "s", key), "s", vk)
    with pytest.raises(SignatureError):
        VerifyKey.from_base64("curve25519:abc", key.verify_key.public_base64)


# --- event hashing --------------------------------------------------------------


def _event() -> dict[str, Any]:
    return {
        "type": "m.room.message",
        "room_id": "!r:example.org",
        "sender": "@u:example.org",
        "origin_server_ts": 1,
        "depth": 2,
        "prev_events": ["$a"],
        "auth_events": ["$b"],
        "content": {"body": "hello", "msgtype": "m.text"},
        "unsigned": {"age": 1},
    }


def test_event_id_format_by_version() -> None:
    v3 = compute_event_id(_event(), get_room_version("3"))
    v11 = compute_event_id(_event(), get_room_version("11"))
    assert v3.startswith("$") and len(v3) == 44
    assert v11.startswith("$") and "+" not in v11 and "/" not in v11
    with pytest.raises(ValueError):
        compute_event_id(_event(), get_room_version("1"))


def test_event_id_stable_under_redaction_and_unsigned() -> None:
    version = get_room_version("11")
    key = SigningKey.generate()
    signed = hash_and_sign_event(_event(), "example.org", key, version)
    eid = compute_event_id(signed, version)
    changed = {**signed, "content": {"body": "edited"}, "unsigned": {"x": 1}}
    assert compute_event_id(changed, version) == eid  # content isn't covered (hash is)
    with pytest.raises(HashMismatchError):
        check_content_hash(changed, version)
    check_content_hash(signed, version)


def test_event_signature_covers_redacted_form() -> None:
    from fast_chat_server.core.redaction import redact_event

    version = get_room_version("11")
    key = SigningKey.generate()
    signed = hash_and_sign_event(_event(), "example.org", key, version)
    verify_signed_json(redact_event(signed, version), "example.org", key.verify_key)


# --- identifiers ----------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "example.org",
        "example.org:8448",
        "localhost",
        "1.2.3.4:80",
        "[::1]",
        "[1234:5678::abcd]:443",
    ],
)
def test_valid_server_names(name: str) -> None:
    parse_server_name(name)


@pytest.mark.parametrize(
    "name", ["", "exa mple.org", "example.org:", "example.org:99999", "[::1", "[zz]", "a:b:c"]
)
def test_invalid_server_names(name: str) -> None:
    with pytest.raises(InvalidIdError):
        parse_server_name(name)


def test_user_ids() -> None:
    uid = UserID.parse("@alice:eng.corp.example")
    assert (uid.localpart, uid.server_name, str(uid)) == (
        "alice",
        "eng.corp.example",
        "@alice:eng.corp.example",
    )
    UserID.parse("@Alice:example.org")  # historical, accepted from remote
    with pytest.raises(InvalidIdError):
        UserID.parse("@Alice:example.org", strict=True)
    with pytest.raises(InvalidIdError):
        UserID.parse("alice:example.org")
    with pytest.raises(InvalidIdError):
        UserID.parse("@:example.org")
    with pytest.raises(InvalidIdError):
        UserID.parse("@" + "a" * 260 + ":example.org")


def test_room_ids() -> None:
    rid = RoomID.generate("example.org")
    assert RoomID.parse(str(rid)) == rid


def test_normalize_localpart() -> None:
    assert normalize_localpart("Jane.Doe") == "jane.doe"
    assert normalize_localpart("josé ü") == "jos___"
    with pytest.raises(InvalidIdError):
        normalize_localpart("  ")


def test_room_versions() -> None:
    assert {str(n) for n in range(1, 12)} >= CREATABLE_ROOM_VERSIONS
    assert get_room_version("11").v11_redaction_rules
    assert not get_room_version("10").v11_redaction_rules
    with pytest.raises(UnsupportedRoomVersionError):
        get_room_version("99")
