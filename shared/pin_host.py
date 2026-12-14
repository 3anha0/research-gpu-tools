"""将部署者已核对的 OpenSSH 主机公钥固定到本地构建。"""
import argparse
import base64
import hmac
import json
from pathlib import Path

import paramiko
from service_connection import fingerprint


def pin(public_key, output, expected=None):
    fields = public_key.read_text(encoding="utf-8-sig").strip().split(maxsplit=2)
    if len(fields) < 2 or fields[0] not in {"ssh-rsa", "ssh-ed25519", "ecdsa-sha2-nistp256",
                                        "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521"}:
        raise ValueError("请提供一份 OpenSSH 服务器主机公钥文件（.pub）")
    try:
        key = paramiko.PKey.from_type_string(fields[0], base64.b64decode(fields[1], validate=True))
    except Exception:
        raise ValueError("无法读取主机公钥") from None
    actual = fingerprint(key)
    if expected and not hmac.compare_digest(actual.encode(), expected.encode()):
        raise ValueError("主机公钥指纹不匹配，未写入文件")
    record = dict(type=key.get_name(), base64=key.get_base64(), sha256=actual)
    with output.open("x", encoding="utf-8") as stream:
        json.dump({"keys": [record]}, stream, indent=2)
        stream.write("\n")
    return actual


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("public_key", type=Path, help="从可信管理员获取的服务器主机公钥")
    parser.add_argument("--sha256", help="通过独立渠道核对的 SHA256:… 主机指纹")
    args = parser.parse_args()
    try:
        print(pin(args.public_key, Path(__file__).with_name("service_host_keys.json"), args.sha256))
    except FileExistsError:
        parser.exit(1, "已存在固定公钥。主机更换时请先核实新指纹并备份旧文件。\n")
    except (OSError, ValueError) as error:
        parser.exit(1, f"未能固定公钥 {error}\n")
