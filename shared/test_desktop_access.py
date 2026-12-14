#!/usr/bin/env python3
"""只使用临时目录与合成凭据验证已认证 SSH 凭据领取协议。"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parent
CLI = SOURCE / 'desktop_access.py'
EXISTING_OWNER = 'a' * 32
CLIENT = '1' * 32


def digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


@unittest.skipUnless(os.name == 'posix', '网关依赖 POSIX 文件锁及权限')
class DesktopAccessTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(CLI.is_file(), '尚未实现 desktop_access.py 凭据领取接口')
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.sam = self.root / 'server_config.json'
        self.pdf = self.root / 'pdf_config.json'
        self.registry = self.root / 'client_registry.json'
        self.write(self.sam, dict(worker_key='synthetic-sam-worker-secret', users={
            EXISTING_OWNER: dict(name='原有用户', token_sha256=digest('synthetic-existing-code'), enabled=True)}))
        self.write(self.pdf, dict(client_key='synthetic-pdf-client-code', worker_key='synthetic-pdf-worker-secret'))
        self.driver = self.root / 'invoke.py'
        self.driver.write_text(
            'import sys\n'
            'sys.path.insert(0, {!r})\n'
            'from desktop_access import AccessBroker, run_cli\n'
            'broker = AccessBroker({!r}, {!r}, {!r})\n'
            'sys.exit(run_cli(broker=broker))\n'.format(str(SOURCE), str(self.sam), str(self.pdf), str(self.registry)),
            encoding='utf-8')

    def write(self, path, value):
        path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
        os.chmod(str(path), 0o600)

    def request(self, client=CLIENT, service='sam2', **extra):
        result = dict(version=1, service=service, client_id=client)
        result.update(extra)
        return result

    def call(self, value):
        raw = value if isinstance(value, bytes) else json.dumps(value).encode('utf-8')
        return subprocess.run([sys.executable, str(self.driver)], input=raw, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=15)

    def success(self, value):
        result = self.call(value)
        self.assertEqual(result.returncode, 0, result.stdout.decode('utf-8', 'replace'))
        self.assertEqual(result.stderr, b'')
        self.assertEqual(len(result.stdout.splitlines()), 1)
        return json.loads(result.stdout.decode('utf-8'))

    def test_device_retry_is_stable_and_other_device_is_independent(self):
        first = self.success(self.request(label='测试设备'))
        retry = self.success(self.request(client='1' * 32, label='改名不换身份'))
        second = self.success(self.request(client='2' * 32))
        self.assertEqual(first, retry)
        self.assertNotEqual(first['owner'], second['owner'])
        self.assertNotEqual(first['access_code'], second['access_code'])
        self.assertEqual(set(first), {'version', 'service', 'owner', 'access_code', 'remote_port'})
        self.assertEqual((first['version'], first['service'], first['remote_port']), (1, 'sam2', 18741))
        config = json.loads(self.sam.read_text(encoding='utf-8'))
        self.assertEqual(config['users'][first['owner']]['token_sha256'], digest(first['access_code']))
        self.assertIn(EXISTING_OWNER, config['users'])
        self.assertEqual(config['worker_key'], 'synthetic-sam-worker-secret')

    def test_disabled_or_removed_or_rotated_device_is_never_reenabled(self):
        for field in ('disabled', 'removed', 'rotated'):
            with self.subTest(field=field):
                client = {'disabled': '3', 'removed': '4', 'rotated': '5'}[field] * 32
                first = self.success(self.request(client=client))
                config = json.loads(self.sam.read_text(encoding='utf-8'))
                if field == 'removed':
                    del config['users'][first['owner']]
                elif field == 'disabled':
                    config['users'][first['owner']]['enabled'] = False
                else:
                    config['users'][first['owner']]['token_sha256'] = digest('replacement-code')
                self.write(self.sam, config)
                result = self.call(self.request(client=client))
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(json.loads(result.stdout.decode())['code'], 'ACCESS_REVOKED')
                self.assertNotIn(first['access_code'].encode(), result.stdout + result.stderr)
                self.assertEqual(config, json.loads(self.sam.read_text(encoding='utf-8')))

    def test_pending_registry_recovers_both_crash_windows_without_new_token(self):
        for present in (False, True):
            with self.subTest(config_already_saved=present):
                owner = ('b' if present else 'c') * 32
                code = 'synthetic-pending-' + str(present)
                client = ('6' if present else '7') * 32
                self.write(self.registry, dict(version=1, clients={client: dict(
                    owner=owner, access_code=code, state='pending', label='中断恢复')}))
                if present:
                    config = json.loads(self.sam.read_text(encoding='utf-8'))
                    config['users'][owner] = dict(name='中断恢复', token_sha256=digest(code), enabled=True)
                    self.write(self.sam, config)
                result = self.success(self.request(client=client))
                self.assertEqual(result['access_code'], code)
                self.assertEqual(result['owner'], owner)
                saved = json.loads(self.registry.read_text(encoding='utf-8'))
                self.assertEqual(saved['clients'][client]['state'], 'active')
                config = json.loads(self.sam.read_text(encoding='utf-8'))
                self.assertEqual(config['users'][owner]['token_sha256'], digest(code))

    def test_pending_device_does_not_override_an_admin_revocation(self):
        owner = 'b' * 32
        self.write(self.registry, dict(version=1, clients={CLIENT: dict(
            owner=owner, access_code='synthetic-pending-revoked', state='pending', label='设备')}))
        config = json.loads(self.sam.read_text(encoding='utf-8'))
        config['users'][owner] = dict(name='设备', token_sha256=digest('synthetic-pending-revoked'), enabled=False)
        self.write(self.sam, config)
        result = self.call(self.request())
        self.assertEqual(json.loads(result.stdout.decode())['code'], 'ACCESS_REVOKED')
        self.assertFalse(json.loads(self.sam.read_text())['users'][owner]['enabled'])

    def test_pdf_returns_only_client_code_and_no_device_state(self):
        result = self.success(self.request(service='pdf'))
        self.assertEqual(result, dict(version=1, service='pdf', access_code='synthetic-pdf-client-code', remote_port=18740))
        self.assertFalse(self.registry.exists())
        self.assertFalse(list(self.root.glob('pdf_config.json.backup.*')))

    def test_strict_request_validation_and_safe_errors(self):
        invalid = [b'', b'null', b'[]', b'{}', b'\xff', b'{' + b' ' * 4096 + b'}',
                   b'{"version":1,"version":1,"service":"pdf","client_id":"' + CLIENT.encode() + b'"}',
                   json.dumps(self.request()).encode() + b'\n' + json.dumps(self.request()).encode(),
                   self.request(version=True), self.request(version=2), self.request(client='../../secret'),
                   self.request(service='worker'), self.request(password='never-forward-password'),
                   self.request(label='bad\nlabel'), self.request(label=7), self.request(label='x' * 81)]
        before = self.sam.read_bytes()
        for value in invalid:
            with self.subTest(value_type=type(value).__name__):
                result = self.call(value)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(len(result.stdout.splitlines()), 1)
                error = json.loads(result.stdout.decode('utf-8'))
                self.assertEqual(set(error), {'version', 'code', 'error'})
                self.assertEqual(error['code'], 'INVALID_REQUEST')
                self.assertEqual(result.stderr, b'')
                self.assertNotIn(b'never-forward-password', result.stdout)
        self.assertEqual(before, self.sam.read_bytes())
        self.assertFalse(self.registry.exists())

    def test_storage_failure_does_not_print_paths_or_worker_secrets(self):
        self.pdf.write_text('{ broken synthetic-pdf-worker-secret ' + str(self.root), encoding='utf-8')
        result = self.call(self.request(service='pdf'))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout.decode())['code'], 'ACCESS_UNAVAILABLE')
        for forbidden in ('synthetic-pdf-worker-secret', str(self.root), 'Traceback'):
            self.assertNotIn(forbidden.encode(), result.stdout + result.stderr)

    def test_simultaneous_device_ensure_and_admin_add_preserve_every_user(self):
        tasks = []
        for index in range(8):
            process = subprocess.Popen([sys.executable, str(self.driver)], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            process.stdin.write(json.dumps(self.request(client=('{:032x}'.format(index + 100)))).encode())
            process.stdin.close()
            process.stdin = None
            tasks.append(('ensure', process))
        for index in range(4):
            process = subprocess.Popen([sys.executable, str(SOURCE.parent / 'sam2' / 'gateway' / 'gateway_admin.py'), '--config', str(self.sam),
                                        'add-user', '--name', '管理员新增{}'.format(index),
                                        '--output', str(self.root / ('invite-{}.json'.format(index)))],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            tasks.append(('admin', process))
        owners = set()
        for kind, process in tasks:
            out, err = process.communicate(timeout=20)
            self.assertEqual(process.returncode, 0, err.decode('utf-8', 'replace'))
            if kind == 'ensure':
                owners.add(json.loads(out.decode())['owner'])
        config = json.loads(self.sam.read_text(encoding='utf-8'))
        self.assertEqual(len(config['users']), 13)
        self.assertEqual(len(owners), 8)
        self.assertIn(EXISTING_OWNER, config['users'])
        self.assertEqual(sum(user['name'].startswith('管理员新增') for user in config['users'].values()), 4)
        for path in [self.sam, self.registry] + list(self.root.glob('*.backup.*')):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_admin_revoke_and_parallel_retries_finish_revoked(self):
        first = self.success(self.request())
        tasks = []
        for unused in range(5):
            process = subprocess.Popen([sys.executable, str(self.driver)], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            process.stdin.write(json.dumps(self.request()).encode())
            process.stdin.close()
            process.stdin = None
            tasks.append(process)
        revoke = subprocess.run([sys.executable, str(SOURCE.parent / 'sam2' / 'gateway' / 'gateway_admin.py'), '--config', str(self.sam),
                                 'revoke', first['owner']], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
        self.assertEqual(revoke.returncode, 0, revoke.stderr.decode())
        for process in tasks:
            process.communicate(timeout=20)
        last = self.call(self.request())
        self.assertEqual(json.loads(last.stdout.decode())['code'], 'ACCESS_REVOKED')
        self.assertFalse(json.loads(self.sam.read_text())['users'][first['owner']]['enabled'])


if __name__ == '__main__':
    unittest.main()
