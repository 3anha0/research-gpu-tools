"""按需读取官方 JPEG 输入帧，避免长视频一次占用数百 GiB 内存。"""
from collections import OrderedDict
import operator
from threading import Lock

import numpy as np
from PIL import Image
import torch


class FrameStore:
    def __init__(self, paths, image_size, capacity=8, img_mean=(.485,.456,.406),
                 img_std=(.229,.224,.225), compute_device='cpu'):
        self.paths=paths
        self.image_size=image_size
        self.capacity=max(1,capacity)
        self.mean=torch.tensor(img_mean,dtype=torch.float32)[:,None,None]
        self.std=torch.tensor(img_std,dtype=torch.float32)[:,None,None]
        self.device=compute_device
        self.cache=OrderedDict()
        self.lock=Lock()

    def __len__(self):
        return len(self.paths)

    @property
    def cached_frame_count(self):
        return len(self.cache)

    def __getitem__(self,index):
        index=operator.index(index)
        if index<0:index+=len(self)
        if not 0<=index<len(self):raise IndexError(index)
        with self.lock:
            if index in self.cache:
                self.cache.move_to_end(index)
                return self.cache[index]
            with Image.open(self.paths[index]) as im:
                pixels=np.array(im.convert('RGB').resize((self.image_size,self.image_size)),dtype=np.float32)/255.0
            frame=torch.from_numpy(pixels).permute(2,0,1)
            frame=(frame-self.mean)/self.std
            frame=frame.to(self.device)
            self.cache[index]=frame
            while len(self.cache)>self.capacity:self.cache.popitem(last=False)
            return frame


def load_jpeg_frames(video_path,image_size,offload_video_to_cpu,img_mean=(.485,.456,.406),
                     img_std=(.229,.224,.225),async_loading_frames=False,compute_device='cuda'):
    from pathlib import Path
    folder=Path(video_path)
    paths=sorted((p for p in folder.iterdir() if p.suffix.lower() in ('.jpg','.jpeg')),
                 key=lambda p:int(p.stem))
    if not paths:raise ValueError('所选范围内没有 JPEG 视频帧。')
    with Image.open(paths[0]) as im:width,height=im.size
    frames=FrameStore(paths,image_size,img_mean=img_mean,img_std=img_std,
                       compute_device='cpu' if offload_video_to_cpu else compute_device)
    return frames,height,width


def install():
    import sam2.utils.misc
    sam2.utils.misc.load_video_frames_from_jpg_images=load_jpeg_frames


def install_cpu_state_sync(predictor):
    """合并CPU蒙版前等待CUDA异步复制，避免即时预览读到未完成的数据。"""
    original=predictor._consolidate_temp_output_across_obj
    def synchronized(inference_state,*args,**kwargs):
        if inference_state['storage_device'].type=='cpu':
            torch.cuda.current_stream(predictor.device).synchronize()
        return original(inference_state,*args,**kwargs)
    predictor._consolidate_temp_output_across_obj=synchronized
