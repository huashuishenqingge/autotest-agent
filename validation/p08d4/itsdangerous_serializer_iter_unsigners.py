from itsdangerous import Serializer, Signer
import pytest


@pytest.mark.parametrize("salt, expected", [
    (None, b"example-default"), (b"", b""), ("", b""), (b"second", b"second")
])
def test_primary_and_fallback_share_explicit_salt(salt, expected):
    configured = Serializer([b"fixture-A", b"fixture-B"], salt=b"example-default",
                            fallback_signers=[Signer])
    entries = list(configured.iter_unsigners(salt))
    assert len(entries) == 3
    assert [entry.salt for entry in entries] == [expected] * 3
    assert configured.salt == b"example-default"
