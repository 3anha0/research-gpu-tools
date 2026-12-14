#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""维护者访问码管理；与设备凭据领取共用配置写锁。"""
import argparse
import hashlib
import json
import os
import secrets
import sys
import uuid

from gateway import load_config
from credential_store import credential_lock, save_private_json


def main(argv=None):
    parser = argparse.ArgumentParser(description='管理 SAM2 分享入口个人访问码')
    parser.add_argument('--config', required=True)
    commands = parser.add_subparsers(dest='command')
    add = commands.add_parser('add-user', help='新增用户，明文访问码仅写指定私密文件')
    add.add_argument('--name', required=True)
    add.add_argument('--output', required=True, help='新建私密 JSON 文件；不得已存在')
    revoke = commands.add_parser('revoke', help='立即撤销用户访问码')
    revoke.add_argument('owner')
    commands.add_parser('list', help='只显示 owner、名称、启用状态')
    args = parser.parse_args(argv)
    if not args.command:
        parser.error('请选择 add-user、revoke 或 list')
    with credential_lock(args.config):
        config = load_config(args.config)
        users = config.setdefault('users', {})
        if args.command == 'add-user':
            owner, token = uuid.uuid4().hex, secrets.token_urlsafe(32)
            descriptor = os.open(os.path.abspath(args.output), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(descriptor, 'w', encoding='utf-8') as output:
                    json.dump(dict(owner=owner, name=args.name, token=token), output, ensure_ascii=False)
                    output.flush()
                    os.fsync(output.fileno())
                users[owner] = dict(name=args.name, token_sha256=hashlib.sha256(token.encode('utf-8')).hexdigest(), enabled=True)
                save_private_json(args.config, config)
            except Exception:
                os.unlink(args.output)
                raise
            print('已创建用户 {}；访问码仅存于指定私密输出文件。'.format(owner))
        elif args.command == 'revoke':
            if args.owner not in users:
                raise ValueError('用户不存在。')
            users[args.owner]['enabled'] = False
            save_private_json(args.config, config)
            print('已撤销用户 {}。'.format(args.owner))
        else:
            for owner, user in sorted(users.items()):
                print('{}\t{}\t{}'.format(owner, user.get('name', ''), '启用' if user.get('enabled', True) else '已撤销'))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError):
        print('管理操作失败：请检查私密配置、用户编号和输出文件权限；输出文件不得覆盖。', file=sys.stderr)
        sys.exit(1)
