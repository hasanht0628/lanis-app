from app.observability.redaction import REDACTED, redact, redact_text


def test_formatted_and_bare_ssns_are_masked() -> None:
    assert "123-45-6789" not in redact_text("consumer ssn 123-45-6789 on file")
    assert "123456789" not in redact_text("ssn=123456789")


def test_long_account_numbers_keep_only_last_four() -> None:
    out = redact_text("card 4111111111111111 charged")
    assert "4111111111111111" not in out
    assert out.endswith("****1111] charged")


def test_uuids_and_short_numbers_are_not_redacted() -> None:
    case_id = "123e4567-e89b-12d3-a456-426614174000"
    assert redact_text(f"case {case_id} attempt 3") == f"case {case_id} attempt 3"


def test_connection_url_password_is_masked() -> None:
    out = redact_text("postgresql+asyncpg://lanis:s3cr3t@localhost:5433/lanis")
    assert "s3cr3t" not in out
    assert out == f"postgresql+asyncpg://lanis:{REDACTED}@localhost:5433/lanis"


def test_sensitive_keys_are_masked_recursively() -> None:
    event = {
        "event": "consumer.loaded",
        "consumer": {"ssn": "123-45-6789", "dob": "1980-01-01", "legal_name": "Jane Doe"},
        "headers": [{"Authorization": "Bearer abc"}],
        "api_key": "xyz",
        "db_password": "hunter2",
        "case_id": "c-1",
    }
    out = redact(event)
    assert out["consumer"] == {"ssn": REDACTED, "dob": REDACTED, "legal_name": REDACTED}
    assert out["headers"] == [{"Authorization": REDACTED}]
    assert out["api_key"] == REDACTED
    assert out["db_password"] == REDACTED
    assert out["case_id"] == "c-1"
    assert out["event"] == "consumer.loaded"


def test_token_counts_stay_visible_but_tokens_do_not() -> None:
    redacted = redact(
        {"input_tokens": 2329, "output_tokens": 2202, "access_token": "abc", "refresh_tokens": "x"}
    )
    assert redacted["input_tokens"] == 2329
    assert redacted["output_tokens"] == 2202
    assert redacted["access_token"] == REDACTED
    assert redacted["refresh_tokens"] == REDACTED  # a string, so still treated as a secret
