"""Lane 7C: validating an Entra token (`06-SPECS.md` section 3.1; PC-08).

Tokens are signed by the tests with synthetic keys and checked against a key set served
in-process. No tenant or key set is ever fetched.
"""

import pytest
from workflow_studio_server import entra_token

from studio_tests import entra_fixtures as fx


def validator(*pairs, now=fx.NOW, source=None, clock=None):
    pairs = pairs or (fx.key_pair(),)
    calls = []

    def serve():
        calls.append(1)
        return entra_token.parse_key_set(fx.key_set(*pairs))

    keys = entra_token.SigningKeys(source or serve, clock=clock or (lambda: 0.0))
    settings = entra_token.Settings(fx.TENANT, fx.API, fx.SCOPE)
    return entra_token.Validator(settings, keys, now=lambda: now), calls


def refused(validator_, token):
    with pytest.raises(entra_token.TokenRefused) as error:
        validator_.validate(token)
    assert error.value.code == "token_invalid" and str(error.value) == ""


def test_a_person_and_an_application_are_told_apart():
    check, _ = validator()
    person = check.validate(fx.person(fx.ANALYST, "Analyst", "Auditor"))
    assert person == entra_token.Token(fx.ANALYST, "person", ("Analyst", "Auditor"))
    app = check.validate(fx.application(fx.CALLER_APP, "WorkflowCaller"))
    assert app == entra_token.Token(fx.CALLER_APP, "application", ("WorkflowCaller",))


@pytest.mark.parametrize(
    "overrides",
    [
        {"iss": "https://login.microsoftonline.com/another-tenant/v2.0"},
        {"iss": f"https://sts.windows.net/{fx.TENANT}/"},  # version 1 issuer
        {"tid": "00000000-0000-4000-8000-0000000000ff"},
        {"aud": "api://another-audience"},
        {"aud": [fx.API]},
        {"exp": fx.NOW - 61},
        {"nbf": fx.NOW + 61},
        {"exp": None},
        {"exp": str(fx.NOW + 3600)},
        {"oid": "Synthetic Analyst"},
        {"oid": None},
        {"scp": "User.Read"},
        {"scp": ["Studio.Use"]},
        {"roles": "Analyst"},
        {"scp": fx.SCOPE, "idtyp": "app"},
    ],
)
def test_wrong_issuer_tenant_audience_expiry_or_shape_is_refused(overrides):
    check, _ = validator()
    refused(check, fx.person(fx.ANALYST, "Analyst", **overrides))


def test_clock_difference_of_up_to_sixty_seconds_is_allowed():
    check, _ = validator()
    assert check.validate(fx.person(fx.ANALYST, exp=fx.NOW - 59)).object_id == fx.ANALYST
    assert check.validate(fx.person(fx.ANALYST, nbf=fx.NOW + 59)).object_id == fx.ANALYST


def test_a_validly_signed_id_token_for_the_same_registration_is_refused():
    check, _ = validator()
    token = fx.id_token(fx.ANALYST, "Analyst")
    claims = fx.claims(fx.ANALYST, "Analyst", scp=None, nonce="synthetic-nonce")
    # It would pass every check of issuer, tenant, audience and time.
    assert claims["aud"] == fx.API and claims["iss"] == fx.ISSUER
    refused(check, token)


def test_signatures_algorithms_and_keys_are_checked():
    check, _ = validator()
    good = fx.person(fx.ANALYST, "Analyst")
    head, body, signature = good.split(".")
    tampered = fx.person(fx.OWNER, "ReleaseOwner").split(".")[1]
    refused(check, f"{head}.{tampered}.{signature}")
    refused(check, f"{head}.{body}.{signature[:-4]}AAAA")
    stranger = fx.key_pair("synthetic-key-1", seed=99)  # same key ID, another key
    refused(check, fx.person(fx.ANALYST, pair=stranger))
    for header in ({"alg": "none"}, {"alg": "HS256"}, {"alg": "RS256"}, {"alg": "PS256"}):
        forged = fx.sign({**header, "kid": "synthetic-key-1"}, fx.claims(fx.ANALYST), fx.key_pair())
        if header == {"alg": "RS256"}:
            assert check.validate(forged).object_id == fx.ANALYST
        else:
            refused(check, forged)
    refused(check, fx.sign({"alg": "RS256"}, fx.claims(fx.ANALYST), fx.key_pair()))
    crit = {"alg": "RS256", "kid": "synthetic-key-1", "crit": ["exp"]}
    refused(check, fx.sign(crit, fx.claims(fx.ANALYST), fx.key_pair()))


@pytest.mark.parametrize(
    "token",
    ["", "a.b", "a.b.c.d", "not a token", "ä.b.c", "x" * 20_000, "e30.e30.", "W10.e30.AA"],
)
def test_malformed_tokens_are_refused(token):
    check, _ = validator()
    refused(check, token)


def test_an_unknown_key_id_refetches_the_key_set_at_most_once_a_minute():
    now = [0.0]
    rotated = fx.key_pair("synthetic-key-2")
    served = [fx.key_pair()]
    check, calls = validator(clock=lambda: now[0])
    check.keys.source = lambda: (calls.append(1), entra_token.parse_key_set(fx.key_set(*served)))[1]
    assert check.validate(fx.person(fx.ANALYST)).object_id == fx.ANALYST
    assert len(calls) == 1
    served.append(rotated)
    now[0] = 30.0
    refused(check, fx.person(fx.ANALYST, pair=rotated))  # too soon to fetch again
    assert len(calls) == 1
    now[0] = 61.0
    assert check.validate(fx.person(fx.ANALYST, pair=rotated)).object_id == fx.ANALYST
    assert len(calls) == 2
    # Known keys need no fetch.
    for _ in range(3):
        check.validate(fx.person(fx.ANALYST))
    assert len(calls) == 2


def test_an_unreachable_key_set_refuses_without_detail():
    def down():
        raise OSError("synthetic outage")

    check, _ = validator(source=down)
    refused(check, fx.person(fx.ANALYST))


def test_key_sets_keep_only_rsa_signing_keys():
    pair = fx.key_pair()
    document = {
        "keys": [
            pair.public(),
            {**pair.public(), "kid": "enc", "use": "enc"},
            {"kty": "EC", "kid": "ec", "crv": "P-256", "x": "AA", "y": "AA"},
            {"kty": "RSA", "kid": "broken", "n": "!!", "e": "AQAB"},
            "not a key",
        ]
    }
    assert set(entra_token.parse_key_set(document)) == {pair.kid}
    assert entra_token.parse_key_set({"keys": "none"}) == {}


def test_short_rsa_keys_never_verify():
    assert not entra_token.rsa_sha256_verifies(b"m", b"\x00" * 128, (1 << 1023) + 1, 65537)
