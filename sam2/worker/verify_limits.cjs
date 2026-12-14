// 验证网页在上传前校验时长，并提交用户选择的处理帧率。
const assert=require('node:assert/strict');
const {setup}=require('./frontend_test_helpers.cjs');
async function check(seconds,expected){
  const t=setup();await t.ready();
  t.node('file').files=[{name:'test.mp4'}];t.node('seconds').value=String(seconds);
  await t.node('load').onclick();
  const uploads=t.requests.filter(r=>r.opt?.method==='POST');
  if(expected){assert.match(t.node('status').textContent,expected);assert.equal(uploads.length,0);assert.equal(t.forms.length,0);}
  else {assert.equal(uploads.length,1);assert.equal(t.forms[0].seconds,1200);assert.equal(t.forms[0].processing_fps,5);}
}
(async()=>{
  await check(1200.1,/1200/);
  await check(0,/大于 0/);
  await check('',/填写/);
  await check('Infinity',/大于 0/);
  await check(1200,null);
  for(const size of [8*1024**3+1,8*1024**3]){
    const upload=setup();await upload.ready();upload.node('file').files=[{name:'large.mp4',size}];
    await upload.node('load').onclick();
    if(size>8*1024**3){
      assert.equal(upload.forms.length,0,'超出8GiB的源文件不应创建FormData');
      assert.equal(upload.requests.filter(r=>r.opt?.method==='POST').length,0,'超限源文件不应发起上传');
      assert.match(upload.node('status').textContent,/8\s*GiB/);
    }else{
      assert.equal(upload.forms.length,1,'刚好8GiB的源文件应允许上传');
      assert.equal(upload.requests.filter(r=>r.opt?.method==='POST').length,1);
    }
  }
  for(const fps of ['5','10','15','0']){
    const t=setup();await t.ready();t.node('file').files=[{name:'test.mp4'}];t.node('processing-fps').value=fps;
    await t.node('load').onclick();assert.equal(t.forms[0].seconds,10);assert.equal(t.forms[0].processing_fps,Number(fps));
  }
  const t=setup();await t.ready();t.node('file').files=[{name:'test.mp4'}];t.node('processing-fps').value='-1';
  await t.node('load').onclick();assert.equal(t.forms.length,0);assert.match(t.node('status').textContent,/帧率/);
  console.log('通过：超限/零/空值/非有限时长提前拒绝，1200秒允许，默认10秒，帧率选项按约定提交；8GiB允许，8GiB+1字节在创建FormData及上传前拒绝。');
})().catch(e=>{console.error(e);process.exitCode=1});
