from itsdangerous import Signer
import pytest


@pytest.mark.parametrize("malformed", [b"a", b"AAAAA", b"abcdefghi"])
def test_incorrect_encoding_is_rejected(malformed):
    signer = Signer(b"local-fixture")
    assert signer.verify_signature(b"record", malformed) is False


def test_library_round_trip_and_distinct_messages():
    signer = Signer(b"local-fixture")
    signature = signer.get_signature(b"record")
    assert signer.verify_signature(b"record", signature) is True
    assert signer.verify_signature(b"different", signature) is False
