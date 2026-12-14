"""只模拟 Slurm 的命令响应，不需要集群账户或 GPU。"""
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest


class SlurmControlTests(unittest.TestCase):
    def setUp(self):
        source = Path(__file__).with_name("service_control.py")
        self.assertTrue(source.is_file(), "尚未提供独立的 Slurm 控制器")
        spec = importlib.util.spec_from_file_location("slurm_control", source)
        self.control = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.control)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name).resolve()
        self.script = self.repo / "deploy/slurm/sam2.sbatch"
        self.script.parent.mkdir(parents=True)
        self.script.touch()
        self.state = self.repo / "deploy/slurm/.slurm-state/sam2/slurm-job.json"
        self.state.parent.mkdir(parents=True)
        self.state.write_text('{"job_id":"24"}', encoding="utf-8")
        self.calls = []
        self.queue = "24\n25"
        self.record = f"JobId=24 UserId=researcher(123) JobState=RUNNING Command={self.script}"

    def scheduler(self, *args):
        self.calls.append(args)
        if args[0] == "squeue":
            return self.queue
        if args[0] == "scontrol":
            return self.record
        if args[0] == "sbatch":
            return "99;lab"
        self.assertEqual(args[0], "scancel")
        return ""

    def invoke(self, action):
        return self.control.control(self.repo, "sam2", action, "researcher", self.scheduler)

    def test_start_does_not_duplicate_running_job(self):
        self.assertEqual(self.invoke("start")["state"], "RUNNING")
        self.assertEqual([cmd[0] for cmd in self.calls], ["squeue", "scontrol"])

    def test_stop_uses_checked_job_only(self):
        self.assertEqual(self.invoke("stop")["state"], "stopping")
        self.assertEqual(self.calls[-1], ("scancel", "--user=researcher", "24"))

    def test_bad_identity_never_cancels(self):
        original = self.record
        for bad in (original.replace("researcher", "other"),
                    original.replace("sam2.sbatch", "pdf.sbatch"),
                    original.replace("JobId=24", "JobId=25"),
                    original.replace("JobState=RUNNING", ""),
                    original + " Command=/other/worker.sbatch"):
            with self.subTest(record=bad):
                self.record = bad
                with self.assertRaisesRegex(ValueError, "身份"):
                    self.invoke("stop")
                self.assertNotIn("scancel", [cmd[0] for cmd in self.calls])

    def test_scheduler_failure_does_not_resubmit(self):
        def unavailable(*args):
            self.assertEqual(args[0], "squeue")
            raise subprocess.CalledProcessError(1, args)
        self.scheduler = unavailable
        with self.assertRaises(subprocess.CalledProcessError):
            self.invoke("start")
        self.assertEqual(json.loads(self.state.read_text())["job_id"], "24")

    def test_stale_record_submits_with_portable_paths(self):
        self.queue = "25"
        self.assertEqual(self.invoke("start")["state"], "submitted")
        self.assertIn("--chdir=" + str(self.repo), self.calls[-1])
        self.assertEqual(self.calls[-1][-1], str(self.script))
        self.assertEqual(json.loads(self.state.read_text())["job_id"], "99")

    def test_invalid_job_number_never_reaches_scheduler(self):
        self.state.write_text('{"job_id":"24,25"}', encoding="utf-8")
        with self.assertRaises(ValueError):
            self.invoke("stop")
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
