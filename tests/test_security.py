from minicode_saas.security import hash_password, new_session_token, token_hash, verify_password


def test_password_hash_roundtrip():
    encoded = hash_password("correct horse battery staple")
    assert encoded.startswith("scrypt$")
    assert verify_password("correct horse battery staple", encoded)
    assert not verify_password("wrong password", encoded)


def test_password_hash_has_unique_salt():
    assert hash_password("same password") != hash_password("same password")


def test_session_tokens_are_opaque_and_hashed():
    raw = new_session_token()
    assert len(raw) >= 32
    assert raw != token_hash(raw)
    assert token_hash(raw) == token_hash(raw)
