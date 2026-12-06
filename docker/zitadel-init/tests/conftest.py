"""Fixtures for provision.py's tests: a faked Zitadel, and the files the script reads."""

import json
import os
import sys

import pytest
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fake_zitadel import FakeZitadel

import provision

DEV_FIXTURE = os.path.join(os.path.dirname(provision.__file__), "dev", "instance.yaml")


@pytest.fixture
def zitadel():
    """A fresh faked Zitadel, external domain localhost (as the local stack's)."""
    return FakeZitadel()


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Point provision.py at temporary files, and return a function that runs
    it against a FakeZitadel with a given fixture (a dict) and environment.

    `run(zitadel, fixture, ZITADEL_EXTERNALDOMAIN=..., ...)` sets provision.py's
    settings as keyword arguments, and returns the generated.env it wrote as a
    dict.
    """
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key_path = tmp_path / "zitadel-admin-sa.json"
    key_path.write_text(
        json.dumps(
            {
                "type": "serviceaccount",
                "keyId": "test-key",
                "key": key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.TraditionalOpenSSL,
                    serialization.NoEncryption(),
                ).decode(),
                "userId": "zitadel-admin-sa",
            }
        )
    )
    bootstrap = tmp_path / "bootstrap"
    monkeypatch.setattr(provision, "MACHINE_KEY_PATH", str(key_path))
    monkeypatch.setattr(provision, "BOOTSTRAP_DIR", str(bootstrap))
    monkeypatch.setattr(provision, "ZITADEL_DOMAIN", "http://localhost:8080")
    monkeypatch.setattr(provision, "ZITADEL_EXTERNALDOMAIN", "")
    monkeypatch.setattr(provision, "ZITADEL_EXTERNALSECURE", "false")
    monkeypatch.setattr(provision.time, "sleep", lambda seconds: None)

    def run_provision(zitadel, fixture, **settings):
        fixture_path = tmp_path / "instance.yaml"
        fixture_path.write_text(yaml.safe_dump(fixture))
        monkeypatch.setattr(provision, "FIXTURE_PATH", str(fixture_path))
        for name, value in settings.items():
            monkeypatch.setattr(provision, name, value)
        provision.main(transport=zitadel.transport)
        lines = (bootstrap / "generated.env").read_text().splitlines()
        return dict(line.split("=", 1) for line in lines)

    return run_provision


@pytest.fixture
def dev_fixture():
    """The local stack's fixture, as committed."""
    with open(DEV_FIXTURE) as f:
        return yaml.safe_load(f)
