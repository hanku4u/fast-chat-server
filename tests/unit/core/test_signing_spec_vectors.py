"""Examples from the Matrix spec, appendix "Signing JSON" and "Signing events".

All use the spec's example key: seed YJDBA9Xnr2sVqXD9Vj7XVUnmFZcZrlw8Md7kMW+3XA1,
key id ed25519:1, server name "domain".
"""

from fast_chat_server.core.canonical_json import encode_canonical_json
from fast_chat_server.core.hashing import add_content_hash, hash_and_sign_event
from fast_chat_server.core.room_versions import get_room_version
from fast_chat_server.core.signing import SigningKey, sign_json, verify_signed_json

SPEC_KEY = SigningKey.from_seed("1", "YJDBA9Xnr2sVqXD9Vj7XVUnmFZcZrlw8Md7kMW+3XA1")


def test_spec_public_key() -> None:
    assert SPEC_KEY.verify_key.public_base64 == "XGX0JRS2Af3be3knz2fBiRbApjm2Dh61gXDJA8kcJNI"


def test_sign_empty_object() -> None:
    signed = sign_json({}, "domain", SPEC_KEY)
    assert signed == {
        "signatures": {
            "domain": {
                "ed25519:1": (
                    "K8280/U9SSy9IVtjBuVeLr+HpOB4BQFWbg+UZaADMtTdGYI7Geitb76LTrr5QV/"
                    "7Xg4ahLwYGYZzuHGZKM5ZAQ"
                )
            }
        }
    }
    verify_signed_json(signed, "domain", SPEC_KEY.verify_key)


def test_sign_simple_object() -> None:
    signed = sign_json({"one": 1, "two": "Two"}, "domain", SPEC_KEY)
    assert signed["signatures"]["domain"]["ed25519:1"] == (
        "KqmLSbO39/Bzb0QIYE82zqLwsA+PDzYIpIRA2sRQ4sL53+sN6/fpNSoqE7BP7vBZhG6kYdD13EIMJpvhJI+6Bw"
    )


MINIMAL_EVENT = {
    "room_id": "!x:domain",
    "sender": "@a:domain",
    "origin": "domain",
    "origin_server_ts": 1000000,
    "signatures": {},
    "hashes": {},
    "type": "X",
    "content": {},
    "prev_events": [],
    "auth_events": [],
    "depth": 3,
    "unsigned": {"age_ts": 1000000},
}


def test_sign_minimal_event() -> None:
    # The spec example predates room v11; its redaction keeps "origin".
    version = get_room_version("1")
    signed = hash_and_sign_event(MINIMAL_EVENT, "domain", SPEC_KEY, version)
    assert signed["hashes"] == {"sha256": "5jM4wQpv6lnBo7CLIghJuHdW+s2CMBJPUOGOC89ncos"}
    assert signed["signatures"] == {
        "domain": {
            "ed25519:1": (
                "KxwGjPSDEtvnFgU00fwFz+l6d2pJM6XBIaMEn81SXPTRl16AqLAYqfIReFGZlHi5"
                "KLjAWbOoMszkwsQma+lYAg"
            )
        }
    }
    assert signed["unsigned"] == {"age_ts": 1000000}


# The next two vectors come from Synapse's test suite (tests/crypto/test_event_signing.py),
# which uses the same spec key. They give an independent check of hashing + signing.


def test_sign_minimal_event_synapse_vector() -> None:
    event = {
        "event_id": "$0:domain",
        "origin_server_ts": 1000000,
        "signatures": {},
        "type": "X",
        "content": {},
        "unsigned": {"age_ts": 1000000},
    }
    signed = hash_and_sign_event(event, "domain", SPEC_KEY, get_room_version("1"))
    assert signed["hashes"]["sha256"] == "mq4QfPPpC+QsBd6eqfVsmJIEz8uvMSVK0+AU67PLESk"
    assert signed["signatures"]["domain"]["ed25519:1"] == (
        "18rGIkd4JJXxw9m+1j3BtN+TmqmLip4VHvFbyXLngpBLXOqbxlQViQABRzep2cODQ2aa5FnFgz+Llt2P03WiAw"
    )


def test_sign_message_event_synapse_vector() -> None:
    event = {
        "content": {"body": "Here is the message content"},
        "event_id": "$0:domain",
        "origin_server_ts": 1000000,
        "type": "m.room.message",
        "room_id": "!r:domain",
        "sender": "@u:domain",
        "signatures": {},
        "unsigned": {"age_ts": 1000000},
    }
    version = get_room_version("1")
    signed = hash_and_sign_event(event, "domain", SPEC_KEY, version)
    assert add_content_hash(event, version)["hashes"] == signed["hashes"]
    assert signed["hashes"]["sha256"] == "rDCeYBepPlI891h/RkI2/Lkf9bt7u0TxFku4tMs7WKk"
    assert signed["signatures"]["domain"]["ed25519:1"] == (
        "Ay4aj2b5oJ1k8INYZ9n3KnszCflM0emwcmQQ7vxpbdcSv9bkJxIZdWX1IJllcZLq89+D3sSabE+vqPtZs9akDw"
    )


def test_canonical_json_spec_examples() -> None:
    cases = [
        ({}, b"{}"),
        ({"one": 1, "two": "Two"}, b'{"one":1,"two":"Two"}'),
        ({"b": "2", "a": "1"}, b'{"a":"1","b":"2"}'),
        (
            {
                "auth": {
                    "success": True,
                    "mxid": "@john.doe:example.com",
                    "profile": {
                        "display_name": "John Doe",
                        "three_pids": [
                            {"medium": "email", "address": "john.doe@example.org"},
                            {"medium": "msisdn", "address": "123456789"},
                        ],
                    },
                }
            },
            b'{"auth":{"mxid":"@john.doe:example.com","profile":{"display_name":"John Doe",'
            b'"three_pids":[{"address":"john.doe@example.org","medium":"email"},'
            b'{"address":"123456789","medium":"msisdn"}]},"success":true}}',
        ),
        ({"a": "日本語"}, '{"a":"日本語"}'.encode()),
        ({"本": 2, "日": 1}, '{"日":1,"本":2}'.encode()),
        ({"a": "日"}, '{"a":"日"}'.encode()),
        ({"a": None}, b'{"a":null}'),
        ({"a": -0}, b'{"a":0}'),
        ({"a": 2**53 - 1}, b'{"a":9007199254740991}'),
    ]
    for value, expected in cases:
        assert encode_canonical_json(value) == expected
