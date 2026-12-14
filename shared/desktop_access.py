#!/usr/bin/env python3
"""供已认证 SSH 会话领取应用访问码；不接收或处理 SSH 登录密码。"""
import hashlib
import hmac
import json
from pathlib import Path
import re
import secrets
import sys
import uuid

SAM_ROOT = Path(__file__).resolve().parents[1] / 'sam2' / 'gateway'
PDF_ROOT = Path(__file__).resolve().parents[1] / 'pdf' / 'gateway'
sys.path.append(str(SAM_ROOT))
MAX_REQUEST_BYTES = 4096
HEX32 = re.compile(r'^[0-9a-f]{32}$')


class AccessError(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message


def invalid_request():
    raise AccessError('INVALID_REQUEST', '请求格式无效，请更新客户端后重试。')


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            invalid_request()
        result[key] = value
    return result


def parse_request(raw):
    if not isinstance(raw, bytes) or not raw or len(raw) > MAX_REQUEST_BYTES:
        invalid_request()
    try:
        value = json.loads(raw.decode('utf-8'), object_pairs_hook=unique_object,
                           parse_constant=lambda unused: invalid_request())
    except (ValueError, UnicodeError):
        invalid_request()
    if (not isinstance(value, dict) or set(value) - {'version', 'service', 'client_id', 'label'}
            or set(value) < {'version', 'service', 'client_id'}):
        invalid_request()
    if type(value.get('version')) is not int or value['version'] != 1:
        invalid_request()
    if value.get('service') not in ('sam2', 'pdf'):
        invalid_request()
    client_id = value.get('client_id')
    if not isinstance(client_id, str) or not HEX32.fullmatch(client_id.lower()):
        invalid_request()
    label = value.get('label', '')
    if not isinstance(label, str) or len(label) > 80 or any(ord(char) < 32 or ord(char) == 127 for char in label):
        invalid_request()
    return dict(version=1, service=value['service'], client_id=client_id.lower(), label=label.strip())


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


class AccessBroker:
    def __init__(self, sam_config=None, pdf_config=None, registry=None):
        self.sam_config = Path(sam_config) if sam_config is not None else SAM_ROOT / 'server_config.json'
        self.pdf_config = Path(pdf_config) if pdf_config is not None else PDF_ROOT / 'server_config.json'
        self.registry = Path(registry) if registry is not None else Path(__file__).resolve().parent / 'client_registry.json'

    def ensure(self, request):
        if request['service'] == 'pdf':
            code = read_json(self.pdf_config)['client_key']
            if not isinstance(code, str) or not code or len(code) > 4096:
                raise ValueError('invalid client credential')
            return dict(version=1, service='pdf', access_code=code, remote_port=18740)
        return self.ensure_sam(request)

    def load_registry(self):
        registry = read_json(self.registry) if self.registry.exists() else dict(version=1, clients={})
        if (not isinstance(registry, dict) or set(registry) != {'version', 'clients'}
                or type(registry['version']) is not int or registry['version'] != 1
                or not isinstance(registry['clients'], dict)):
            raise ValueError('invalid device registry')
        owners = set()
        for client_id, record in registry['clients'].items():
            if (not isinstance(client_id, str) or not HEX32.fullmatch(client_id)
                    or not isinstance(record, dict) or set(record) != {'owner', 'access_code', 'state', 'label'}
                    or not isinstance(record['owner'], str) or not HEX32.fullmatch(record['owner'])
                    or record['owner'] in owners or record['state'] not in ('pending', 'active')
                    or not isinstance(record['access_code'], str) or not record['access_code']
                    or len(record['access_code']) > 256 or not isinstance(record['label'], str)):
                raise ValueError('invalid device record')
            owners.add(record['owner'])
        return registry

    def ensure_sam(self, request):
        from credential_store import credential_lock, save_private_json
        with credential_lock(self.sam_config):
            config = read_json(self.sam_config)
            if not isinstance(config, dict) or not isinstance(config.get('users'), dict):
                raise ValueError('invalid user configuration')
            registry = self.load_registry()
            clients, users = registry['clients'], config['users']
            client_id = request['client_id']
            if client_id not in clients:
                owner = uuid.uuid4().hex
                while owner in users or any(item['owner'] == owner for item in clients.values()):
                    owner = uuid.uuid4().hex
                clients[client_id] = dict(owner=owner, access_code=secrets.token_urlsafe(32),
                                          state='pending', label=request['label'] or '设备-' + client_id[:8])
                save_private_json(self.registry, registry)
            record = clients[client_id]
            owner = record['owner']
            digest = hashlib.sha256(record['access_code'].encode('utf-8')).hexdigest()
            user = users.get(owner)
            if user is None and record['state'] == 'pending':
                users[owner] = dict(name=record['label'], token_sha256=digest, enabled=True)
                save_private_json(self.sam_config, config)
                user = users[owner]
            if (not isinstance(user, dict) or not user.get('enabled', True)
                    or not isinstance(user.get('token_sha256'), str)
                    or not hmac.compare_digest(user['token_sha256'], digest)):
                raise AccessError('ACCESS_REVOKED', '本设备访问权限已撤销，请联系维护者。')
            if record['state'] != 'active':
                record['state'] = 'active'
                save_private_json(self.registry, registry)
            return dict(version=1, service='sam2', access_code=record['access_code'],
                        owner=owner, remote_port=18741)


def run_cli(stdin=None, stdout=None, broker=None):
    stdin = stdin if stdin is not None else sys.stdin.buffer
    stdout = stdout if stdout is not None else sys.stdout
    exit_code = 0
    try:
        if len(sys.argv) != 1:
            invalid_request()
        request = parse_request(stdin.read(MAX_REQUEST_BYTES + 1))
        result = (broker or AccessBroker()).ensure(request)
    except AccessError as error:
        result = dict(version=1, code=error.code, error=error.message)
        exit_code = 1
    except Exception:
        result = dict(version=1, code='ACCESS_UNAVAILABLE', error='暂时无法领取应用访问权限，请稍后重试或联系维护者。')
        exit_code = 1
    stdout.write(json.dumps(result, ensure_ascii=False, separators=(',', ':')) + '\n')
    stdout.flush()
    return exit_code


if __name__ == '__main__':
    sys.exit(run_cli())
