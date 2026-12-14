"""按时间戳抽取可变帧率视频，避免按平均帧号截错片段。"""
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parent))

class SamplingTests(unittest.TestCase):
    def test_vfr_uses_timestamps_and_preserves_gaps(self):
        self.assertIsNotNone(importlib.util.find_spec('video_sampling'),'时间戳抽帧模块尚未实现')
        from video_sampling import sampled_frames
        frames=[SimpleNamespace(time=t,duration=.1,time_base=1) for t in [0,.1,.2,.9,1.5,1.6,2.0]]
        result=list(sampled_frames(iter(frames),start=.4,seconds=1.2,fps=5,source_fps=10))
        self.assertEqual([round(f.time,1) for f in result],[.2,.2,.2,.9,.9,.9])
    def test_short_source_is_not_extended_to_requested_limit(self):
        self.assertIsNotNone(importlib.util.find_spec('video_sampling'),'时间戳抽帧模块尚未实现')
        from video_sampling import sampled_frames
        frames=[SimpleNamespace(time=t,duration=1,time_base=1) for t in [0,1,2]]
        self.assertEqual(len(list(sampled_frames(iter(frames),0,1200,1,1))),3)

if __name__=='__main__':unittest.main()
