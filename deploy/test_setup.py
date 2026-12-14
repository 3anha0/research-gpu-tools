"""在空目录中验证首次部署和误操作保护，不接触生产环境。"""
import json
import os
from pathlib import Path
import tempfile
import unittest

from init_config import initialize


class DeployTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        for folder in ("pdf/gateway", "sam2/gateway", "sam2/worker/sharing", "pdf/worker"):
            (self.root / folder).mkdir(parents=True)
        (self.root / "sam2/worker/workbench.html").write_text("<html></html>", encoding="utf-8")

    def read(self, path):
        if os.name == "posix":
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        return json.loads(path.read_text(encoding="utf-8"))

    def test_matching_worker_and_private_gateway(self):
        observed = set()
        for app, port in (("sam2", 18741), ("pdf", 18740)):
            server, worker = initialize(self.root, app)
            gateway, config = self.read(server), self.read(worker)
            self.assertEqual((gateway["host"], gateway["port"]), ("127.0.0.1", port))
            self.assertEqual(config.get("gateway", config.get("address")), f"http://127.0.0.1:{port}")
            self.assertEqual(gateway["worker_key"], config["worker_key"])
            self.assertNotIn("client_key", config)
            observed.add(config["worker_key"])
            if app == "pdf":
                observed.add(gateway["client_key"])
            else:
                self.assertEqual(gateway["users"], {})
                self.assertTrue(Path(gateway["workbench_path"]).is_file())
        self.assertEqual(len(observed), 3)
        self.assertTrue(all(len(key) >= 40 for key in observed))

    def test_existing_or_partial_install_never_rotates_other_secret(self):
        server, worker = initialize(self.root, "pdf")
        original = worker.read_bytes()
        with self.assertRaises(FileExistsError):
            initialize(self.root, "pdf")
        self.assertEqual(worker.read_bytes(), original)
        server.unlink()
        with self.assertRaises(FileExistsError):
            initialize(self.root, "pdf")
        self.assertFalse(server.exists())
        self.assertEqual(worker.read_bytes(), original)

    def test_separate_cluster_paths(self):
        destination = self.root / "different-home" / "research-gpu-tools"
        _, worker = initialize(self.root, "pdf", destination)
        self.assertEqual(Path(self.read(worker)["parser_root"]), destination / "pdf" / "worker")
        self.assertFalse(destination.exists())


if __name__ == "__main__":
    unittest.main()
