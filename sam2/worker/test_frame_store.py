"""验证长视频帧缓存上限，不创建大数组或长视频。"""
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

class FrameStoreTests(unittest.TestCase):
    def test_frames_are_normalized_and_cache_stays_bounded(self):
        self.assertIsNotNone(importlib.util.find_spec('frame_store'), '长视频帧缓存模块尚未实现')
        from frame_store import FrameStore
        from PIL import Image
        import torch
        with tempfile.TemporaryDirectory() as tmp:
            paths=[]
            for n in range(7):
                p=Path(tmp)/f'{n:05d}.jpg'
                Image.new('RGB',(32,24),(255,0,0)).save(p,quality=100,subsampling=0)
                paths.append(p)
            frames=FrameStore(paths,16,capacity=2)
            self.assertEqual(len(frames),7)
            first=frames[0].clone()
            self.assertEqual(tuple(first.shape),(3,16,16))
            self.assertAlmostEqual(float(first[0,0,0]),(254/255-.485)/.229,places=4)
            for n in range(7):
                self.assertEqual(frames[n].device.type,'cpu')
                self.assertLessEqual(frames.cached_frame_count,2)
            self.assertTrue(torch.equal(frames[0],first))
            self.assertLessEqual(frames.cached_frame_count,2)
            self.assertEqual(frames[-1].shape,first.shape)
            with self.assertRaises(IndexError):frames[7]

if __name__=='__main__':unittest.main()
