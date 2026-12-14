"""导出已在工作台提示过的会话：python export_masks.py SESSION_ID。"""
import argparse
import json
import time
import urllib.request

p=argparse.ArgumentParser(description='从本地 SAM 2 工作台导出 PNG 蒙版及叠加视频')
p.add_argument('session', help='工作台 URL 的 session 参数，或载入文件接口返回的 session')
p.add_argument('--url', default='http://127.0.0.1:7263')
a=p.parse_args()
body=json.dumps({'session':a.session}).encode()
req=urllib.request.Request(a.url+'/local/export',data=body,headers={'Content-Type':'application/json'})
job=json.load(urllib.request.urlopen(req))['job']
while True:
    result=json.load(urllib.request.urlopen(a.url+'/local/job/'+job))
    print(f"{result['status']} {result['done']}/{result['total']}")
    if result['status'] in ('error', 'cancelled'):
        raise SystemExit(result.get('error') or '导出已取消')
    if result['status']=='done':
        print('GPU 电脑保存位置：'+result['path'])
        print('下载地址：'+a.url+result['download'])
        break
    time.sleep(1)
