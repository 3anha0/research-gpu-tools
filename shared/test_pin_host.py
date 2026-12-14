"""只使用动态生成的临时身份。"""
import json
import paramiko
import pytest
from pin_host import pin
from service_connection import _PinnedHostKeys, fingerprint


def test_key_must_match_out_of_band_fingerprint(tmp_path):
    key = paramiko.RSAKey.generate(2048)
    source, output = tmp_path / "gateway.pub", tmp_path / "keys.json"
    source.write_text(f"{key.get_name()} {key.get_base64()} ignored-comment\n", encoding="ascii")
    with pytest.raises(ValueError):
        pin(source, output, "SHA256:wrong")
    assert not output.exists()
    pin(source, output, fingerprint(key))
    _PinnedHostKeys(output).missing_host_key(None, "test.example.org", key)
    assert "ignored-comment" not in output.read_text(encoding="utf-8")
    assert json.loads(output.read_text(encoding="utf-8"))["keys"][0]["sha256"] == fingerprint(key)
    with pytest.raises(FileExistsError):
        pin(source, output, fingerprint(key))


def test_not_a_host_public_key(tmp_path):
    source, output = tmp_path / "invalid.pub", tmp_path / "keys.json"
    source.write_text("not an OpenSSH key\n", encoding="ascii")
    with pytest.raises(ValueError):
        pin(source, output, "SHA256:wrong")
    assert not output.exists()
