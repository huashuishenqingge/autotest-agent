import hashlib
import hmac
import pytest
from itsdangerous.signer import HMACAlgorithm


@pytest.mark.parametrize("algorithm", [hashlib.sha256, hashlib.sha512])
@pytest.mark.parametrize("data", [b"", b"\x00", b"sample"])
def test_standard_library_interoperability(algorithm, data):
    instance = HMACAlgorithm(digest_method=algorithm)
    key = b"local-test-vector"
    assert instance.get_signature(key, data) == hmac.digest(key, data, algorithm)
