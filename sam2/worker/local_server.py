"""跨平台服务与本地工作台；直接复用官方 demo 的 CUDA 模型。"""
import io
from collections import deque
import tempfile
import hmac
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import zipfile

ROOT = Path(__file__).resolve().parent
REPO = ROOT / 'repo'
os.environ.setdefault('CUDA_VISIBLE_DEVICES', '0')
os.environ.setdefault('OMP_NUM_THREADS', '8')
os.environ.update(APP_ROOT=str(REPO), DATA_PATH=str(REPO / 'demo/data'),
                  MODEL_SIZE='large', API_URL='http://localhost:7263',
                  DEFAULT_VIDEO_PATH='gallery/05_default_juggle.mp4')
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / 'demo/backend/server'))
sys.path.insert(0, str(ROOT))

import cv2
import av
import imageio_ffmpeg
import numpy as np
from PIL import Image, ImageOps
import torch
from flask import Flask, g, has_request_context, jsonify, request, send_file, send_from_directory
from waitress import serve
from ffmpeg_runtime import prepare_ffmpeg

torch.set_num_threads(8)
if not torch.cuda.is_available():
    raise RuntimeError('CUDA 不可用，拒绝静默使用 CPU。请检查 logs/server.err.log')
BIN = ROOT / 'bin'
FFMPEG = prepare_ffmpeg(BIN)
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

from app import app, inference_api
from sam2.sam2_image_predictor import SAM2ImagePredictor
from frame_store import install as install_frame_store, install_cpu_state_sync
from video_sampling import sampled_frames

install_frame_store()
install_cpu_state_sync(inference_api.predictor)

assert inference_api.device.type == 'cuda'
assert next(inference_api.predictor.parameters()).device.type == 'cuda'
image_predictor = SAM2ImagePredictor(inference_api.predictor)
lock = inference_api.inference_lock
state_lock = threading.RLock()
SHARED = os.environ.get('SAM2_SHARED') == '1'
SHARED_KEY = os.environ.get('SAM2_SHARED_WORKER_KEY', '')
if SHARED and not SHARED_KEY:
    raise RuntimeError('分享服务缺少独立 worker 身份，拒绝启动。')
sessions = {}
jobs = {}
job_lock = threading.RLock()
export_queue = deque()
export_condition = threading.Condition(job_lock)
export_thread = None
STORAGE = Path(os.environ['SAM2_SHARED_DATA_ROOT']) if SHARED else ROOT
DATA = STORAGE / 'workspace'
OUT = STORAGE / 'results'
DATA.mkdir(exist_ok=True, parents=True)
OUT.mkdir(exist_ok=True, parents=True)
if SHARED:
    sys.path.insert(0, str(ROOT / 'sharing'))
    from isolation import SharedState, valid_owner
    from media_policy import MediaPolicyError, validate_dimensions, open_local_video, encode_to_budget
    shared_state = SharedState(sessions, jobs, DATA, OUT)
COLORS = [(43, 219, 156), (255, 154, 66), (119, 153, 255), (244, 103, 182)]


def actor():
    return getattr(g, 'shared_owner', None) if has_request_context() else None


def get_session(sid, owner=None):
    if SHARED:
        return shared_state.lookup(sid, owner or actor())
    if sid not in sessions:
        raise ValueError('会话已释放，请重新载入文件。')
    return sessions[sid]


def frame_image(s, index):
    if not 0 <= index < s['frames']:
        raise ValueError('帧号超出范围。')
    return np.array(Image.open(s['folder'] / f'{index:05d}.jpg').convert('RGB'))


def overlay(rgb, masks):
    result = rgb.copy()
    for obj, mask in sorted(masks.items()):
        color = np.array(COLORS[(int(obj) - 1) % len(COLORS)])
        result[mask] = (result[mask] * .5 + color * .5).astype(np.uint8)
    return Image.fromarray(result)


def description(sid, s):
    return dict(session=sid, name=s['name'], kind=s['kind'], frames=s['frames'],
                width=s['width'], height=s['height'], fps=s['fps'],
                start_sec=s['start_sec'], frame=f'/local/frame/{sid}/0', prompts=list(s['prompts'].values()),
                source_fps=s.get('source_fps',s['fps']),processing_fps=s['fps'],estimated_frame_ram_mb=96)


def discard_frames(folder):
    folder = Path(folder).resolve()
    if folder.parent != DATA.resolve() or not re.fullmatch(r'[0-9a-f]{32}', folder.name):
        raise ValueError('临时目录不在本项目 workspace 内，拒绝清理。')
    try:
        shutil.rmtree(folder)
    except OSError:
        logging.warning('临时帧目录仍被读取，暂时保留：%s', folder)


def load_source(source, name, start=0, seconds=10, max_side=1280, processing_fps=5):
    sid = uuid.uuid4().hex
    try:
        return load_source_impl(source, name, start, seconds, max_side, sid, processing_fps)
    except Exception:
        if (DATA / sid).is_dir():
            discard_frames(DATA / sid)
        raise


def load_source_impl(source, name, start, seconds, max_side, sid, processing_fps):
    if not source.is_file():
        raise ValueError('所选文件不存在。')
    if SHARED:
        owner = actor()
        shared_state.check_capacity(owner)
        shared_state.check_quota(owner, source.stat().st_size)
    if jobs and any(j['status'] in ('queued', 'running', 'cancelling') and (not SHARED or j.get('owner') == actor()) for j in jobs.values()):
        raise ValueError('正在追踪，请等待完成后再载入其他文件。')
    if not np.isfinite(start) or start<0:raise ValueError('起始秒数须为大于或等于0的有限数值。')
    if not np.isfinite(seconds) or not 0<seconds<=1200:
        raise ValueError(f'处理时长为 {seconds:g} 秒；单次须大于0且不超过1200秒（20分钟）。')
    if not 256<=max_side<=4096:raise ValueError('最长边须为256–4096像素。')
    if not np.isfinite(processing_fps) or not (processing_fps==0 or 1<=processing_fps<=60):
        raise ValueError('处理帧率须为1–60，或选择原帧率（0）。')
    folder = DATA / sid
    folder.mkdir()
    s = dict(folder=folder, name=name, prompts={}, masks={}, start_sec=start, dirty_frames=set())
    if SHARED:
        s.update(owner=owner, last_access=time.time())
        (folder / '.owner').write_text(owner, encoding='ascii')
        write_budget = shared_state.budget(owner)
    try:
        with Image.open(source) as im:
            if SHARED:validate_dimensions(im.width, im.height)
            im = ImageOps.exif_transpose(im).convert('RGB')
            s.update(kind='image', fps=1, source_fps=1, frames=1, width=im.width, height=im.height)
            # PNG 保留原始像素供图片预测；JPEG 仅用于通用帧显示。
            if SHARED:
                with write_budget.open(folder / 'image.png') as output:im.save(output, format='PNG')
                with write_budget.open(folder / '00000.jpg') as output:im.save(output, format='JPEG',quality=98)
            else:
                im.save(folder / 'image.png')
                im.save(folder / '00000.jpg', quality=98)
    except (OSError, ValueError) as input_failure:
        if SHARED and isinstance(input_failure, (MediaPolicyError, ValueError)) and not isinstance(input_failure,OSError):
            raise
        n = 0
        with (open_local_video(source) if SHARED else av.open(str(source))) as container:
            if not container.streams.video:raise ValueError('文件中没有视频轨道。')
            stream=container.streams.video[0]
            if SHARED:validate_dimensions(stream.codec_context.width,stream.codec_context.height,64_000_000)
            source_fps=float(stream.average_rate or stream.guessed_rate or 0)
            if not np.isfinite(source_fps) or source_fps<=0:raise ValueError('视频缺少有效帧率。')
            fps=source_fps if processing_fps==0 else min(source_fps,processing_fps)
            origin=float((stream.start_time or 0)*stream.time_base)
            if start>0:container.seek(int((start+origin)/stream.time_base),stream=stream,backward=True)
            for decoded in sampled_frames(container.decode(stream),start,seconds,fps,source_fps,origin):
                rgb=decoded.to_ndarray(format='rgb24')
                h, w = rgb.shape[:2]
                ratio = min(1, max_side / max(h, w))
                if ratio < 1:
                    rgb = cv2.resize(rgb, (max(2, int(w * ratio)), max(2, int(h * ratio))))
                if SHARED:
                    with write_budget.open(folder / f'{n:05d}.jpg') as output:Image.fromarray(rgb).save(output, format='JPEG',quality=95)
                else:Image.fromarray(rgb).save(folder / f'{n:05d}.jpg', quality=95)
                n += 1
                if SHARED and n % 100 == 0:
                    shared_state.check_quota(owner)
        if not n:
            raise ValueError('所选时间范围内没有视频帧。')
        im = Image.open(folder / '00000.jpg')
        s.update(kind='video', fps=fps, source_fps=source_fps, frames=n, width=im.width, height=im.height)
    with lock, torch.inference_mode(), inference_api.autocast_context():
        # 本地工作台仅保留当前文件，避免反复上传积累显存；磁盘结果保留。
        if s['kind'] == 'video':
            s['state'] = inference_api.predictor.init_state(str(folder), offload_video_to_cpu=True,offload_state_to_cpu=True)
        old_folders = []
        if SHARED:
            shared_state.check_quota(owner)
            shared_state.replace(owner, sid, s)
        else:
            old_folders = [old['folder'] for old in sessions.values()]
            sessions.clear()
            sessions[sid] = s
        torch.cuda.empty_cache()
        for old_folder in old_folders:
            discard_frames(old_folder)
    return description(sid, s)


@app.before_request
def local_origin_check():
    if SHARED:
        if not hmac.compare_digest(request.headers.get('X-SAM2-Worker-Key', ''), SHARED_KEY):
            return jsonify(error='只接受已授权的计算节点请求。'), 403
        try:
            g.shared_owner = valid_owner(request.headers.get('X-SAM2-Owner'))
        except ValueError as failure:
            return jsonify(error=str(failure)), 403
        allowed = (request.method == 'POST' and request.path in ('/local/load','/local/prompt','/local/export','/local/reset','/local/clear_prompt','/local/cancel')) or (
            request.method == 'GET' and (request.path in ('/local/health', '/local/tasks') or re.fullmatch(
                r'/local/(?:session/[a-f0-9]{32}|(?:frame|preview)/[a-f0-9]{32}/\d+|job/\d{8}-\d{6}-[a-f0-9]{8}|results/\d{8}-\d{6}-[a-f0-9]{8}/(?:masks\.zip|overlay\.mp4|metadata\.json|overlay_\d{5}\.jpg))',request.path)))
        if not allowed:
            return jsonify(error='分享服务未开放此接口。'), 404
    if request.path.startswith('/local/') and request.method == 'POST':
        origin = request.headers.get('Origin')
        if not SHARED and origin and origin not in ('http://localhost:7263', 'http://127.0.0.1:7263'):
            return jsonify(error='只接受本机工作台请求。'), 403
        if request.path == '/local/cancel':
            return None
        # 把载入、提示与任务登记视为同一状态事务，防止多个标签页互相覆盖。
        state_lock.acquire()
        g.local_state_locked = True
        if request.path != '/local/cancel' and any(j['status'] in ('queued','running','cancelling') and (not SHARED or j.get('owner')==actor()) for j in jobs.values()):
            return jsonify(error='正在追踪或导出，请等待完成后再修改或载入文件。'), 409


@app.after_request
def release_local_state(response):
    if getattr(g, 'local_state_locked', False):
        g.local_state_locked = False
        state_lock.release()
    return response


@app.teardown_request
def release_local_state_on_error(error):
    if getattr(g, 'local_state_locked', False):
        g.local_state_locked = False
        state_lock.release()


@app.errorhandler(ValueError)
def bad_input(e):
    return jsonify(error=str(e)), 400


@app.get('/local/health')
def health():
    return jsonify(device=str(next(inference_api.predictor.parameters()).device),
                   gpu=torch.cuda.get_device_name(0), torch=torch.__version__,
                   cuda=torch.version.cuda, model='sam2.1_hiera_large',
                   config='configs/sam2.1/sam2.1_hiera_l.yaml',
                   allocated_mb=round(torch.cuda.memory_allocated() / 2**20),
                   results=str(OUT),max_duration_sec=1200,frame_cache_capacity=8,max_objects=8 if SHARED else 255,shared=SHARED)


@app.get('/local/')
def workbench():
    return send_file(ROOT / 'workbench.html')


@app.post('/local/load')
def load():
    if 'file' not in request.files:
        raise ValueError('请选择文件。')
    f = request.files['file']
    source = DATA / (uuid.uuid4().hex + Path(f.filename or 'input').suffix)
    try:
        f.save(source)
        from sharing.upload_integrity import validate_upload
        integrity=validate_upload(source,request.form)
        result=load_source(source, f.filename, float(request.form.get('start', 0)),
                                   float(request.form.get('seconds', 10)), int(request.form.get('max_side', 1280)),
                                   float(request.form.get('processing_fps',5)))
        result.update(integrity)
        return jsonify(result)
    finally:
        source.unlink(missing_ok=True)


@app.post('/local/import')
def import_path():
    d = request.get_json()
    p = Path(d['path'])
    return jsonify(load_source(p, p.name, float(d.get('start', 0)),
                               float(d.get('seconds', 10)), int(d.get('max_side', 1280)),float(d.get('processing_fps',5))))


@app.get('/local/session/<sid>')
def session_info(sid):
    return jsonify(description(sid, get_session(sid)))


@app.get('/local/frame/<sid>/<int:index>')
def frame(sid, index):
    s = get_session(sid)
    if not 0 <= index < s['frames']:
        raise ValueError('帧号超出范围。')
    if s['kind'] == 'image':
        return send_file(s['folder'] / 'image.png')
    return send_file(s['folder'] / f'{index:05d}.jpg')


@app.post('/local/prompt')
def prompt():
    d = request.get_json()
    s = get_session(d['session'])
    index, obj = int(d.get('frame', 0)), int(d.get('object', 1))
    if SHARED:
        shared_state.check_object(s, obj)
    pts, labels, box = d.get('points', []), d.get('labels', []), d.get('box')
    if not 0 <= index < s['frames'] or not 1 <= obj <= 255:
        raise ValueError('帧号或目标编号无效。')
    if len(pts) != len(labels) or any(v not in (0, 1) for v in labels):
        raise ValueError('正负点标签须与坐标一一对应。')
    if not pts and box is None:
        raise ValueError('请先添加正点或框选目标。')
    p = np.asarray(pts, dtype=np.float32).reshape(-1, 2) if pts else None
    b = np.asarray(box, dtype=np.float32).reshape(4) if box is not None else None
    if p is not None and (not np.isfinite(p).all() or (p < 0).any() or (p[:, 0] >= s['width']).any() or (p[:, 1] >= s['height']).any()):
        raise ValueError('点击坐标超出图像范围。')
    if b is not None and (not np.isfinite(b).all() or b[0] >= b[2] or b[1] >= b[3] or (b < 0).any() or b[2] > s['width'] or b[3] > s['height']):
        raise ValueError('框坐标无效。')
    with lock, torch.inference_mode(), inference_api.autocast_context():
        if s['kind'] == 'image':
            image_predictor.set_image(np.array(Image.open(s['folder'] / 'image.png').convert('RGB')))
            masks, scores, _ = image_predictor.predict(point_coords=p, point_labels=np.array(labels) if pts else None,
                                                       box=b, multimask_output=True)
            mask = masks[int(np.argmax(scores))].astype(bool)
            s['masks'].setdefault(index, {})[obj] = mask
        else:
            _, ids, logits = add_local_video_prompt(s['state'], index, obj,
                points=p,labels=labels if pts else None,box=b,clear_old_points=True)
            s['masks'][index] = {int(oid): m[0].cpu().numpy()>0 for oid,m in zip(ids,logits)}
        s['prompts'][f'{index}:{obj}'] = dict(frame=index, object=obj, points=pts, labels=labels, box=box)
        s['dirty_frames'].add(index)
    return jsonify(areas={str(k): int(v.sum()) for k, v in s['masks'][index].items()},
                   preview=f'/local/preview/{d["session"]}/{index}?t={time.time()}')


@app.get('/local/preview/<sid>/<int:index>')
def preview(sid, index):
    s = get_session(sid)
    if not 0 <= index < s['frames']:
        raise ValueError('帧号超出范围。')
    if s.get('last_export') and index not in s['dirty_frames']:
        saved = OUT / s['last_export'] / f'overlay_{index:05d}.jpg'
        if saved.is_file():
            return send_file(saved, max_age=0)
    rgb = np.array(Image.open(s['folder'] / 'image.png')) if s['kind'] == 'image' else frame_image(s, index)
    stream = io.BytesIO()
    overlay(rgb, s['masks'].get(index, {})).save(stream, format='PNG')
    stream.seek(0)
    return send_file(stream, mimetype='image/png', max_age=0)


def save_frame(out, index, rgb, masks, budget=None):
    areas = {}
    for obj, mask in masks.items():
        target = out / f'object_{obj:03d}'
        target.mkdir(exist_ok=True)
        if budget:
            with budget.open(target / f'{index:05d}.png') as output:Image.fromarray(mask.astype(np.uint8) * 255).save(output, format='PNG')
        else:Image.fromarray(mask.astype(np.uint8) * 255).save(target / f'{index:05d}.png')
        areas[str(obj)] = int(mask.sum())
    if budget:
        with budget.open(out / f'overlay_{index:05d}.jpg') as output:overlay(rgb,masks).save(output, format='JPEG',quality=92)
    else:overlay(rgb, masks).save(out / f'overlay_{index:05d}.jpg', quality=92)
    return areas


class ExportCancelled(Exception):
    pass


def check_cancelled(jobid):
    with job_lock:
        if jobs[jobid].get('cancel_requested') or jobs[jobid]['status'] == 'cancelled':
            raise ExportCancelled()


def task_view(jobid, job):
    # position 是全局等待队列顺位；运行中为0，终态为null。
    position = None
    if job['status'] == 'queued':
        pending = [jid for _, jid in export_queue if jobs[jid]['status'] == 'queued']
        position = pending.index(jobid) + 1 if jobid in pending else 1
    elif job['status'] in ('running', 'cancelling'):
        position = 0
    value = {k: v for k, v in job.items() if k not in ('owner', 'path')}
    return dict(value, job=jobid, position=position)


@app.get('/local/tasks')
def tasks():
    with job_lock:
        return jsonify(tasks=[task_view(jid, job) for jid, job in jobs.items()
                              if not SHARED or job.get('owner') == actor()])


@app.post('/local/cancel')
def cancel():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        raise ValueError('取消请求须为JSON对象。')
    jid = data.get('job')
    if not isinstance(jid, str):
        raise ValueError('请提供任务编号。')
    with job_lock:
        job = jobs.get(jid)
        if not job or (SHARED and job.get('owner') != actor()):
            raise ValueError('任务不存在或不属于当前用户。')
        if job['status'] in ('queued', 'running', 'cancelling'):
            job['cancel_requested'] = True
            job['status'] = 'cancelled' if job['status'] == 'queued' else 'cancelling'
        return jsonify(task_view(jid, job))


def enqueue_export(sid, jobid):
    global export_thread
    with export_condition:
        export_queue.append((sid, jobid))
        if export_thread is None or not export_thread.is_alive():
            export_thread = threading.Thread(target=export_worker, daemon=True, name='sam2-export-fifo')
            export_thread.start()
        export_condition.notify()


def export_worker():
    while True:
        with export_condition:
            while not export_queue:
                export_condition.wait()
            sid, jobid = export_queue.popleft()
            if jobs[jobid]['status'] == 'cancelled':
                continue
            jobs[jobid]['status'] = 'running'
        run_export(sid, jobid)


def encode_export(command, destination, budget, jobid, timeout=1800):
    # 监视线程只持有本次 Popen 对象；取消不会触碰其他进程。
    check_cancelled(jobid)
    finished = threading.Event()
    expired = threading.Event()
    with tempfile.TemporaryFile() as errors:
        proc = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE if budget else subprocess.DEVNULL, stderr=errors)
        def watch():
            deadline = time.monotonic() + timeout
            while not finished.wait(.1):
                with job_lock:
                    cancelled = jobs[jobid].get('cancel_requested', False)
                if cancelled or time.monotonic() > deadline:
                    if not cancelled:expired.set()
                    if proc.poll() is None:proc.kill()
                    return
        monitor = threading.Thread(target=watch, daemon=True)
        monitor.start()
        try:
            if budget:
                with budget.open(destination) as output:
                    for block in iter(lambda: proc.stdout.read(256 * 1024), b''):
                        check_cancelled(jobid)
                        output.write(block)
            code = proc.wait()
            check_cancelled(jobid)
            if expired.is_set():raise RuntimeError('叠加视频编码超时。')
            if code:raise RuntimeError('叠加视频编码未完成，请重试。')
        finally:
            finished.set()
            monitor.join()
            if proc.poll() is None:proc.kill()
            proc.wait()
            if proc.stdout:proc.stdout.close()


def run_export(sid, jobid):
    job = jobs[jobid]
    out = OUT / jobid
    started = time.perf_counter()
    areas = {}
    try:
        check_cancelled(jobid)
        s = get_session(sid, job.get('owner'))
        out.mkdir()
        (out / '.incomplete').touch()
        if SHARED:
            (out / '.owner').write_text(s['owner'], encoding='ascii')
        budget = shared_state.budget(s['owner']) if SHARED else None
        prompt_snapshot = json.loads(json.dumps(list(s['prompts'].values())))
        with lock, torch.inference_mode(), inference_api.autocast_context():
            check_cancelled(jobid)
            if s['kind'] == 'video':
                # 从首帧向前；中途交互时只反向补齐交互帧以前的部分。
                latest_prompt=max(p['frame'] for p in s['prompts'].values())
                directions=[(False,0)]+([(True,latest_prompt)] if latest_prompt>0 else [])
                for reverse, start in directions:
                    for index, ids, logits in inference_api.predictor.propagate_in_video(s['state'], start_frame_idx=start, reverse=reverse):
                        check_cancelled(jobid)
                        masks = {int(obj): m[0].cpu().numpy() > 0 for obj, m in zip(ids, logits)}
                        areas[str(index)] = save_frame(out, index, frame_image(s, index), masks, budget)
                        job['done'] = len(areas)
                        if SHARED and len(areas) % 100 == 0:
                            shared_state.check_quota(s['owner'])
                        check_cancelled(jobid)
            else:
                check_cancelled(jobid)
                areas['0'] = save_frame(out, 0, np.array(Image.open(s['folder'] / 'image.png')), s['masks'][0], budget)
                job['done'] = 1
        check_cancelled(jobid)
        if s['kind'] == 'video':
            cmd = [str(FFMPEG), '-hide_banner', '-loglevel', 'error', '-y', '-framerate', str(s['fps']),
                   '-i', str(out / 'overlay_%05d.jpg'), '-c:v', 'libx264', '-vf', 'pad=ceil(iw/2)*2:ceil(ih/2)*2',
                   '-pix_fmt', 'yuv420p', '-movflags', '+faststart', str(out / 'overlay.mp4')]
            if SHARED:
                # 共享输出走管道和逐块预算；保留可独立播放的fragmented MP4封装。
                cmd=cmd[:-1]
                cmd[cmd.index('+faststart')]='frag_keyframe+empty_moov'
                cmd.extend(['-f','mp4','pipe:1'])
                encode_export(cmd,out/'overlay.mp4',budget,jobid)
            else:encode_export(cmd,out/'overlay.mp4',None,jobid)
        check_cancelled(jobid)
        meta = dict(source=s['name'], kind=s['kind'], model='sam2.1_hiera_large', config='configs/sam2.1/sam2.1_hiera_l.yaml',
                    device=str(next(inference_api.predictor.parameters()).device), frames=s['frames'], fps=s['fps'],
                    width=s['width'], height=s['height'], start_sec=s['start_sec'],source_fps=s.get('source_fps',s['fps']),
                    elapsed_sec=round(time.perf_counter() - started, 3), areas=areas, prompts=prompt_snapshot,
                    note='PNG 值 0 为背景，255 为目标；视频按所选时间与尺寸解码，输出不含音轨。')
        if SHARED:
            meta['owner'] = s['owner']
            shared_state.check_quota(s['owner'])
        if SHARED:
            with budget.open(out / 'metadata.json') as output:output.write(json.dumps(meta,ensure_ascii=False,indent=2).encode('utf-8'))
        else:(out / 'metadata.json').write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')
        archive = out / 'masks.zip'
        archive_stream = budget.open(archive) if SHARED else None
        try:
          with zipfile.ZipFile(archive_stream if SHARED else archive, 'w', zipfile.ZIP_DEFLATED) as z:
            for p in out.rglob('*'):
                check_cancelled(jobid)
                if p.is_file() and p != archive and p.name not in ('.owner', '.incomplete') and not p.name.startswith('overlay_'):
                    with p.open('rb') as source, z.open(p.relative_to(out).as_posix(), 'w', force_zip64=True) as target:
                        for block in iter(lambda:source.read(256 * 1024), b''):
                            check_cancelled(jobid)
                            target.write(block)
        finally:
            if archive_stream:archive_stream.close()
        with state_lock, job_lock:
            check_cancelled(jobid)
            if SHARED:shared_state.mark_complete(jobid,s['owner'],budget)
            (out / '.incomplete').unlink(missing_ok=True)
            s['last_export'] = jobid
            s['dirty_frames'].clear()
            job.update(status='done', result=meta, path=str(out), download=f'/local/results/{jobid}/masks.zip',
                       video=f'/local/results/{jobid}/overlay.mp4' if s['kind'] == 'video' else None,
                       preview=f'/local/results/{jobid}/overlay_00000.jpg')
    except Exception as e:
        with job_lock:
            cancelled = isinstance(e, ExportCancelled) or job.get('cancel_requested', False)
            job.update(status='cancelled' if cancelled else 'error', path=str(out))
            if not cancelled:job['error'] = str(e)
        if not cancelled:logging.exception('导出失败')


def replay_video_prompts(s):
    inference_api.predictor.reset_state(s['state'])
    s['masks'].clear()
    for p in s['prompts'].values():
        fi, ids, logits = add_local_video_prompt(s['state'], p['frame'], p['object'],
            points=p['points'] or None, labels=p['labels'] or None, box=p['box'], clear_old_points=True)
        s['masks'][fi] = {int(oid): m[0].cpu().numpy() > 0 for oid, m in zip(ids, logits)}


def add_local_video_prompt(*args, **kwargs):
    # 仅本地工作台将修正帧作为条件帧；调用方持有官方推理锁，官方网页行为不变。
    predictor = inference_api.predictor
    previous = predictor.add_all_frames_to_correct_as_cond
    predictor.add_all_frames_to_correct_as_cond = True
    try:
        return predictor.add_new_points_or_box(*args, **kwargs)
    finally:
        predictor.add_all_frames_to_correct_as_cond = previous


@app.post('/local/export')
def export():
    sid = request.get_json()['session']
    s = get_session(sid)
    if not s['prompts']:
        raise ValueError('请先提示并生成一次蒙版。')
    if any(j['status'] in ('queued','running','cancelling') and (not SHARED or j.get('owner')==actor()) for j in jobs.values()):
        raise ValueError('已有追踪任务正在运行。')
    jobid = time.strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:8]
    if SHARED:
        shared_state.check_quota(actor())
    with job_lock:
        jobs[jobid] = dict(status='queued', done=0, total=s['frames'], session=sid,
                           owner=actor() if SHARED else None, created=time.time(), cancel_requested=False)
        enqueue_export(sid, jobid)
    return jsonify(job=jobid)


@app.post('/local/reset')
def reset():
    s = get_session(request.get_json()['session'])
    with lock:
        if s['kind'] == 'video':
            inference_api.predictor.reset_state(s['state'])
        s['prompts'].clear()
        s['masks'].clear()
        s['dirty_frames'].clear()
        s.pop('last_export', None)
    return jsonify(success=True)


@app.post('/local/clear_prompt')
def clear_prompt():
    d = request.get_json()
    s = get_session(d['session'])
    index, obj = int(d.get('frame', 0)), int(d.get('object', 1))
    with lock, torch.inference_mode(), inference_api.autocast_context():
        s['prompts'].pop(f'{index}:{obj}', None)
        s.pop('last_export', None)
        if s['kind'] == 'image':
            s['masks'].get(index, {}).pop(obj, None)
        else:
            # 重放保留的提示，使最后一个提示被撤销的目标也完全退出追踪状态。
            replay_video_prompts(s)
    return jsonify(success=True)


@app.get('/local/job/<jobid>')
def job_status(jobid):
    if SHARED:
        if jobid not in jobs:
            shared_state.check_result(jobid, actor())
            meta = json.loads((OUT / jobid / 'metadata.json').read_text(encoding='utf-8'))
            return jsonify(status='done',done=meta['frames'],total=meta['frames'],result=meta,
                           download=f'/local/results/{jobid}/masks.zip',preview=f'/local/results/{jobid}/overlay_00000.jpg',
                           video=f'/local/results/{jobid}/overlay.mp4' if meta['kind']=='video' else None)
        value = dict(shared_state.check_job(jobid, actor()))
        value.pop('path', None)
        return jsonify(value)
    if jobid not in jobs:
        raise ValueError('任务不存在。')
    return jsonify(jobs[jobid])


@app.get('/local/results/<jobid>/<path:name>')
def result_file(jobid, name):
    if SHARED:
        shared_state.check_result(jobid, actor())
    if not re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{8}', jobid):
        raise ValueError('结果编号无效。')
    with state_lock:
        if jobid in jobs and jobs[jobid]['status'] != 'done':
            raise ValueError('结果尚未完整完成。')
    folder = (OUT / jobid).resolve()
    if folder.parent != OUT.resolve() or (folder / '.incomplete').exists() or not (folder / 'metadata.json').is_file():
        raise ValueError('结果不存在或尚未导出完成。')
    return send_from_directory(folder, name, as_attachment=name.endswith('.zip') or request.args.get('download')=='1')


frontend = Flask('official_frontend', static_folder=None)

@frontend.route('/', defaults={'path': ''})
@frontend.route('/<path:path>')
def official_frontend(path):
    dist = REPO / 'demo/frontend/dist'
    file = dist / path
    if path and file.is_file() and file.resolve().is_relative_to(dist.resolve()):
        return send_from_directory(dist, path)
    return send_from_directory(dist, 'index.html')


if __name__ == '__main__':
    # 会话不跨进程保存；启动时回收本项目生成的失效解码帧，results 始终保留。
    for cached in DATA.iterdir():
        if cached.is_dir() and re.fullmatch(r'[0-9a-f]{32}', cached.name):
            discard_frames(cached)
    threading.Thread(target=serve, kwargs=dict(app=frontend, host='127.0.0.1', port=7262, threads=4), daemon=True).start()
    logging.info('官方演示 http://localhost:7262；中文工作台 http://localhost:7263/local/')
    serve(app, host='127.0.0.1', port=7263, threads=8, max_request_body_size=8 * 1024**3+1024**2)
