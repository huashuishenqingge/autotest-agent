import base64
import hashlib
import hmac
import pytest
from itsdangerous import Signer


@pytest.mark.parametrize("algorithm", [hashlib.sha256, hashlib.sha512])
@pytest.mark.parametrize("text", ["", b"", "rain", b"\x00"])
def test_signer_wire_format(algorithm, text):
    signer = Signer(b"local-test-vector", salt=b"test-salt", digest_method=algorithm)
    value = text if isinstance(text, bytes) else text.encode()
    expected = hmac.digest(signer.derive_key(), value, algorithm)
    assert signer.get_signature(text) == base64.urlsafe_b64encode(expected).rstrip(b"=")
