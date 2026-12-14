"""用空目录和随机回环端口检查客户端身份、两套 HTTP 网关和工作台。"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, ProxyHandler, build_opener
from uuid import uuid4

from init_config import initialize

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "shared"))
sys.path.insert(0, str(ROOT / "pdf" / "gateway"))
from desktop_access import AccessBroker
import gateway
import service


@contextmanager
def running(server):
    thread = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
    thread.start()
    try:
        yield "http://127.0.0.1:" + str(server.server_port)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def fetch(url, token):
    request = Request(url, headers={"Authorization": "Bearer " + token})
    with build_opener(ProxyHandler({})).open(request, timeout=5) as response:
        return response.read()


@unittest.skipUnless(os.name == "posix", "需要 POSIX 文件锁")
class GatewayTests(unittest.TestCase):
    def test_new_deployment(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for subdir in ("pdf/gateway", "sam2/gateway", "pdf/worker", "sam2/worker/sharing"):
                (root / subdir).mkdir(parents=True)
            page = Path("sam2/worker/workbench.html")
            (root / page).write_bytes((ROOT / page).read_bytes())
            sam_path, _ = initialize(root, "sam2")
            pdf_path, _ = initialize(root, "pdf")
            broker = AccessBroker(sam_path, pdf_path, root / "registry.json")

            sam_cfg = gateway.load_config(sam_path)
            sam_cfg["port"] = 0
            pdf_cfg = json.loads(pdf_path.read_text(encoding="utf-8"))
            handler = service.make_handler(service.JobStore(pdf_cfg["storage"]),
                                           pdf_cfg["client_key"], pdf_cfg["worker_key"])
            with running(gateway.make_server(sam_cfg, str(sam_path))) as sam, \
                    running(service.Server(("127.0.0.1", 0), handler)) as pdf:
                # 网关已启动，再签发新设备身份，确认无需重启即可生效。
                device = dict(client_id=uuid4().hex, label="test", version=1)
                a = broker.ensure(dict(service="sam2", **device))["access_code"]
                b = broker.ensure(dict(service="pdf", **device))["access_code"]
                self.assertIn(b"window.sam2Shared=true", fetch(sam + "/local/", a))
                self.assertIsNone(json.loads(fetch(sam + "/shared/me", a))["job"])
                self.assertFalse(json.loads(fetch(pdf + "/v1/health", b))["worker_ready"])
                for url, wrong in ((sam + "/shared/me", b), (pdf + "/v1/health", a)):
                    with self.assertRaises(HTTPError) as error:
                        fetch(url, wrong)
                    self.assertEqual(error.exception.code, 401)


if __name__ == "__main__":
    unittest.main()
