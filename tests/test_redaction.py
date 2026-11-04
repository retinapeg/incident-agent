"""Unit tests for ``incident_copilot.governance.redaction``: secret and PII scrubbing."""
from __future__ import annotations

import copy
import dataclasses
import unittest

from incident_copilot.governance.redaction import Redactor

PEM = "-----BEGIN RSA PRIVATE KEY-----\nMIIBogIBAAJBAK\n-----END RSA PRIVATE KEY-----"
NESTED = {
    "user": {"email": "a.kumar@example.com"},
    "keys": ["AKIAIOSFODNN7EXAMPLE", ("password=Hunter2!",)],
    "count": 3,
}
NESTED_REDACTED = {
    "user": {"email": "[REDACTED:email]"},
    "keys": ["[REDACTED:aws_key]", ("password=[REDACTED:password]",)],
    "count": 3,
}


@dataclasses.dataclass(frozen=True)
class _Note:
    author: str
    body: str


class RedactorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.redactor = Redactor()

    def _text(self, text: str) -> str:
        return self.redactor.redact_text(text)

    # redact_text, one kind at a time

    def test_aws_access_key_is_redacted(self) -> None:
        self.assertEqual("key [REDACTED:aws_key] here", self._text("key AKIAIOSFODNN7EXAMPLE here"))

    def test_bearer_token_is_redacted(self) -> None:
        self.assertEqual(
            "Authorization: [REDACTED:bearer]", self._text("Authorization: Bearer abc.DEF-123_xyz==")
        )

    def test_password_value_is_redacted_and_key_kept(self) -> None:
        self.assertEqual("password=[REDACTED:password]", self._text("password=Hunter2!"))

    def test_passwd_variant_is_redacted(self) -> None:
        self.assertEqual("passwd: [REDACTED:password]", self._text("passwd: s3cret"))

    def test_pwd_variant_is_redacted(self) -> None:
        self.assertEqual("pwd=[REDACTED:password]", self._text("pwd=letmein"))

    def test_api_key_keyed_value_is_redacted(self) -> None:
        self.assertEqual("api_key=[REDACTED:api_key]", self._text("api_key=abc123"))

    def test_secret_keyed_value_is_redacted(self) -> None:
        self.assertEqual("secret: [REDACTED:api_key]", self._text("secret: sh"))

    def test_token_keyed_value_is_redacted(self) -> None:
        self.assertEqual("token=[REDACTED:api_key]", self._text("token=tok_123"))

    def test_pem_private_key_block_is_redacted(self) -> None:
        self.assertEqual("cert [REDACTED:private_key] end", self._text(f"cert {PEM} end"))

    def test_iban_is_redacted(self) -> None:
        self.assertEqual("iban [REDACTED:iban] end", self._text("iban DE89370400440532013000 end"))

    def test_luhn_valid_card_is_redacted(self) -> None:
        self.assertEqual("card [REDACTED:card] end", self._text("card 4111 1111 1111 1111 end"))

    def test_luhn_invalid_digit_run_is_not_redacted_as_card(self) -> None:
        self.assertNotIn("[REDACTED:card]", self._text("ref 4111 1111 1111 1112 end"))

    def test_email_is_redacted(self) -> None:
        self.assertEqual("mail [REDACTED:email] end", self._text("mail a.kumar@example.com end"))

    def test_phone_is_redacted(self) -> None:
        self.assertEqual("call [REDACTED:phone] now", self._text("call +49 30 1234 5678 now"))

    def test_text_without_secrets_is_returned_unchanged(self) -> None:
        text = "ERROR payments-api OutOfMemoryError in worker 7 after deploy r2"
        self.assertEqual(text, self._text(text))

    # redact (structured values)

    def test_redact_returns_new_containers_of_the_same_types(self) -> None:
        out = self.redactor.redact(NESTED)
        self.assertIsNot(NESTED, out)
        self.assertIsNot(NESTED["user"], out["user"])
        self.assertIsNot(NESTED["keys"], out["keys"])
        self.assertIsNot(NESTED["keys"][1], out["keys"][1])
        self.assertEqual((dict, dict, list, tuple), (type(out), type(out["user"]), type(out["keys"]), type(out["keys"][1])))

    def test_redact_does_not_mutate_the_input(self) -> None:
        value = copy.deepcopy(NESTED)
        before = copy.deepcopy(value)
        self.redactor.redact(value)
        self.assertEqual(before, value)

    def test_redact_scrubs_nested_strings(self) -> None:
        self.assertEqual(NESTED_REDACTED, self.redactor.redact(NESTED))

    def test_non_string_scalars_pass_through_unchanged(self) -> None:
        for scalar in (7, 1.5, None, True, False):
            with self.subTest(scalar=scalar):
                self.assertIs(scalar, self.redactor.redact(scalar))

    def test_dataclass_instance_becomes_redacted_dict(self) -> None:
        note = _Note(author="a.kumar@example.com", body="pwd=letmein")
        out = self.redactor.redact(note)
        self.assertEqual({"author": "[REDACTED:email]", "body": "pwd=[REDACTED:password]"}, out)
        self.assertIs(dict, type(out))

    def test_mapping_key_that_is_a_secret_is_redacted_in_key_position(self) -> None:
        out = self.redactor.redact({"AKIAIOSFODNN7EXAMPLE": 1})
        self.assertEqual({"[REDACTED:aws_key]": 1}, out)
        self.assertIn("[REDACTED:aws_key]", out)

    def test_value_under_secret_named_key_is_redacted_whatever_it_looks_like(self) -> None:
        for key in ("password", "passwd", "api_key", "secret", "token"):
            with self.subTest(key=key):
                self.assertEqual({key: f"[REDACTED:{key}]"}, self.redactor.redact({key: "x"}))
        self.assertEqual({"password": None, "note": "x"}, self.redactor.redact({"password": None, "note": "x"}))

    # findings

    def test_findings_lists_kinds_in_order_of_first_appearance(self) -> None:
        text = "x a@b.com AKIAIOSFODNN7EXAMPLE password=Hunter2!"
        self.assertEqual(["email", "aws_key", "password"], self.redactor.findings(text))

    def test_findings_deduplicates_repeated_kinds(self) -> None:
        self.assertEqual(["email"], self.redactor.findings("a@b.com and c@d.com"))

    def test_findings_is_empty_for_clean_text(self) -> None:
        self.assertEqual([], self.redactor.findings("nothing to see here"))


if __name__ == "__main__":
    unittest.main()
