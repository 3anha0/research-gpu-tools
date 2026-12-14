"""内网HTTP调用；桌面端和GPU worker共用，不依赖第三方包。"""
import json
from pathlib import Path
import socket
import urllib.error
import urllib.parse
import urllib.request


class Api:
    def __init__(self, address, key):
        parsed = urllib.parse.urlparse(address)
        if parsed.scheme not in ('http', 'https') or not parsed.netloc or parsed.username or parsed.password:
            raise ValueError('服务地址应为 http://内网地址:端口')
        self.address = address.rstrip('/')
        self.key = key.strip()
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(self, path, data=None, binary=False, headers=None, timeout=180):
        request_headers = {'Authorization': 'Bearer '+self.key}
        if isinstance(data, dict):
            data = json.dumps(data, ensure_ascii=False).encode('utf-8')
            request_headers['Content-Type'] = 'application/json'
        request_headers.update(headers or {})
        request = urllib.request.Request(self.address+path, data=data, headers=request_headers)
        try:
            with self.opener.open(request, timeout=timeout) as response:
                content = response.read()
            return content if binary else json.loads(content.decode('utf-8'))
        except urllib.error.HTTPError as error:
            try:
                message = json.loads(error.read().decode('utf-8')).get('error', str(error.code))
            except (ValueError, UnicodeError):
                message = '服务返回错误（{}），请稍后重试'.format(error.code)
            raise RuntimeError(message) from error
        except (urllib.error.URLError, socket.timeout, OSError) as error:
            raise RuntimeError('无法连接解析服务，请确认已连接内网，并检查服务地址') from error

    def health(self):
        return self.request('/v1/health', timeout=10)

    def submit(self, pdf):
        pdf = Path(pdf)
        if pdf.suffix.lower() != '.pdf':
            raise ValueError('只支持PDF文件')
        if pdf.stat().st_size > 100 * 1024 * 1024:
            raise ValueError('PDF超过100 MB，请拆分后提交')
        return self.request('/v1/jobs?filename='+urllib.parse.quote(pdf.name), data=pdf.read_bytes(),
                            headers={'Content-Type': 'application/pdf'})

    def status(self, job_id):
        return self.request('/v1/jobs/'+job_id, timeout=20)

    def download(self, job_id):
        return self.request('/v1/jobs/'+job_id+'/result', binary=True)
