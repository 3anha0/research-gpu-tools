"""真实目录与状态验证；不加载模型、不访问真实服务器。"""
import json
from pathlib import Path
import sys
import zipfile

import pytest


def controller(tmp_path, **kw):
    import importlib
    assert (Path(__file__).parent/'isolation.py').is_file(), '尚未实现分享会话隔离'
    mod = importlib.import_module('isolation')
    sessions, jobs = {}, {}
    workspace, results = tmp_path/'workspace', tmp_path/'results'
    workspace.mkdir(); results.mkdir()
    return mod.SharedState(sessions, jobs, workspace, results, min_free_bytes=0, **kw), sessions, jobs


def entry(state, sid, owner):
    folder=state.workspace/sid
    folder.mkdir()
    return {'folder':folder,'owner':owner,'last_access':0}


def test_loading_one_owner_does_not_remove_another_owner(tmp_path):
    state, sessions, _ = controller(tmp_path)
    a,b='a'*32,'b'*32
    state.replace(a,'1'*32,entry(state,'1'*32,a))
    state.replace(b,'2'*32,entry(state,'2'*32,b))
    state.replace(a,'3'*32,entry(state,'3'*32,a))
    assert set(sessions)=={'2'*32,'3'*32}
    assert (state.workspace/('2'*32)).is_dir()
    with pytest.raises(ValueError): state.lookup('2'*32,a)
    assert state.lookup('2'*32,b)['owner']==b


def test_capacity_does_not_evict_active_user(tmp_path):
    state, sessions, jobs = controller(tmp_path,max_sessions=1)
    a,b='a'*32,'b'*32
    state.replace(a,'1'*32,entry(state,'1'*32,a))
    jobs['job']={'owner':a,'session':'1'*32,'status':'queued'}
    with pytest.raises(ValueError,match='容量'): state.check_capacity(b)
    assert list(sessions)==['1'*32]


def test_disk_results_cannot_be_read_by_other_owner_after_restart(tmp_path):
    state,_,_=controller(tmp_path)
    folder=state.results/'20261025-200000-1234abcd'
    folder.mkdir();(folder/'metadata.json').write_text(json.dumps({'owner':'a'*32}))
    with zipfile.ZipFile(folder/'masks.zip','w') as z:z.writestr('metadata.json','{}')
    with pytest.raises(ValueError,match='完成'):
        state.check_result(folder.name,'a'*32)
    state.mark_complete(folder.name,'a'*32)
    state.check_result(folder.name,'a'*32)
    with pytest.raises(ValueError):state.check_result(folder.name,'b'*32)
    with pytest.raises(ValueError):state.check_result('../../x','a'*32)


def test_incomplete_archive_never_becomes_downloadable_after_restart(tmp_path):
    state,_,_=controller(tmp_path)
    folder=state.results/'20261025-210000-aabbccdd'
    folder.mkdir();(folder/'metadata.json').write_text(json.dumps({'owner':'a'*32,'frames':1200}))
    (folder/'masks.zip').write_bytes(b'partial zip')
    with pytest.raises(ValueError,match='完成'):state.check_result(folder.name,'a'*32)
    with pytest.raises(ValueError):state.mark_complete(folder.name,'a'*32)
    assert not (folder/'.complete').exists()


def test_export_writes_cannot_pass_quota_then_grow_an_archive(tmp_path):
    state,_,_=controller(tmp_path,user_quota_bytes=128)
    owner='a'*32
    folder=state.results/'20261025-210000-aabbccdd';folder.mkdir()
    (folder/'.owner').write_text(owner)
    budget=state.budget(owner)
    with budget.open(folder/'output.bin') as stream:
        stream.write(b'a'*80)
        with pytest.raises(ValueError,match='额度'):stream.write(b'b'*32)
    assert (folder/'output.bin').stat().st_size==80
    assert not (folder/'.complete').exists()


def test_jpeg_encoder_cannot_bypass_write_budget_with_native_fd(tmp_path):
    import os
    from PIL import Image
    state,_,_=controller(tmp_path,user_quota_bytes=1024)
    owner='a'*32
    folder=state.results/'20261025-210000-aabbccdd';folder.mkdir()
    (folder/'.owner').write_text(owner)
    image=Image.frombytes('RGB',(128,128),os.urandom(128*128*3))
    with pytest.raises(ValueError,match='额度'):
        with state.budget(owner).open(folder/'overlay.jpg') as output:image.save(output,format='JPEG',quality=95)
    assert (folder/'overlay.jpg').stat().st_size<=1024


def test_decoder_reservation_protects_other_users_writes(tmp_path,monkeypatch):
    state,_,_=controller(tmp_path,user_quota_bytes=1024**2)
    import isolation
    from types import SimpleNamespace
    state.min_free_bytes=300_000
    monkeypatch.setattr(isolation.shutil,'disk_usage',lambda path:SimpleNamespace(free=1_000_000))
    folder=state.results/'20261025-210000-aabbccdd';folder.mkdir();(folder/'.owner').write_text('a'*32)
    budget=state.budget('a'*32)
    with state.external_space(400_000):
        with budget.open(folder/'encoded.mp4') as stream:
            with pytest.raises(ValueError,match='空间'):stream.write(b'x'*400_000)
    with budget.open(folder/'encoded.mp4') as stream:stream.write(b'x'*400_000)


def test_quota_and_object_limit_reject_before_computation(tmp_path):
    state,_,_=controller(tmp_path,user_quota_bytes=5)
    a='a'*32
    item=entry(state,'1'*32,a);state.replace(a,'1'*32,item)
    (item['folder']/'frame.jpg').write_bytes(b'123456')
    with pytest.raises(ValueError,match='额度'):state.check_quota(a)
    state.check_object({'prompts':{'0:1':{'object':1}}},8)
    with pytest.raises(ValueError,match='8'):state.check_object({'prompts':{}},9)
