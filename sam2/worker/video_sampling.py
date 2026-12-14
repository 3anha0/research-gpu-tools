"""按源视频时间戳采样为恒定处理帧率，空档沿用上一帧。"""
def sampled_frames(frames,start,seconds,fps,source_fps,origin=0):
    end=start+seconds
    index=0
    previous=None
    previous_time=None
    for frame in frames:
        if frame.time is None:raise ValueError('视频帧缺少有效时间戳，无法可靠选取片段。')
        timestamp=float(frame.time)-origin
        if previous_time is not None and timestamp<previous_time-1e-6:
            raise ValueError('视频时间戳顺序异常，请先转换为标准 MP4。')
        if previous is not None:
            while start+index/fps < min(timestamp,end)-1e-6:
                yield previous
                index+=1
        previous,previous_time=frame,timestamp
        if timestamp>=end-1e-6:return
    if previous is None:return
    ticks=getattr(previous,'duration',0) or getattr(previous,'pkt_duration',0)
    duration=float(ticks*previous.time_base) if ticks and previous.time_base else 1/source_fps
    source_end=previous_time+duration
    while start+index/fps<min(end,source_end)-1e-6:
        yield previous
        index+=1
