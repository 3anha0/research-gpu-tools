// 实际执行网页事件，覆盖目标编号恢复和文件流式另存为。
const assert=require('node:assert/strict');
const test=require('node:test');
const {setup}=require('./frontend_test_helpers.cjs');
async function targets(){
  const t=setup();await t.ready();
  t.context.saved={...t.description,prompts:[{frame:0,object:1,points:[[10,20]],labels:[1],box:null},{frame:5,object:3,points:[],labels:[],box:[0,0,30,30]}]};
  await t.run('useSession(saved)');
  assert.equal(typeof t.node('add-object').onclick,'function','新增目标按钮应可用');
  await t.node('add-object').onclick();assert.equal(+t.node('object').value,2);
  await t.node('add-object').onclick();assert.equal(+t.node('object').value,4);
  t.node('object').value='3';t.node('object').onchange();assert.match(t.node('object-note').textContent,/3/);
  t.node('frame').value='5';await t.node('frame').onchange();
  assert.deepEqual(JSON.parse(t.run('JSON.stringify(current().box)')),[0,0,30,30]);
  assert.match(t.node('meta').textContent,/30\.00.*5\.00/);
  t.node('object').value='1';t.node('object').onchange();t.node('frame').value='0';await t.node('frame').onchange();
  await t.node('undo').onclick();assert.match(t.node('object-note').textContent,/已提示目标：#3。/);
  t.node('object').value='0';await t.node('canvas').onpointerdown({clientX:20,clientY:30,button:0});
  assert.equal(t.requests.filter(r=>r.url==='/local/prompt').length,0);
  assert.match(t.node('status').textContent,/编号/);
}
async function exported(context={},fetchFile){
  const result={status:'done',total:50,done:50,result:{frames:50,elapsed_sec:4},download:'/local/download/sample/masks.zip',preview:'/preview.jpg',video:'/local/download/sample/overlay.mp4',path:'results/sample'};
  const t=setup({context,fetch:async(url,opt)=>{
    if(url==='/local/health')return {ok:true,json:async()=>({gpu:'test',device:'cuda',torch:'test'})};
    if(url==='/local/export')return {ok:true,json:async()=>({job:'job1'})};
    if(url==='/local/job/job1')return {ok:true,json:async()=>result};
    return fetchFile(url,opt);
  }});await t.ready();t.context.saved=t.description;await t.run('useSession(saved)');await t.node('export').onclick();return t;
}
async function saves(){
  const chunks=[new Uint8Array([1,2]),new Uint8Array([3])],written=[],picker=[];let closed=false;
  const t=await exported({showSaveFilePicker:async options=>{picker.push(options);return {createWritable:async()=>({write:async c=>written.push(...c),close:async()=>{closed=true},abort:async()=>{throw Error('不应中止成功保存')}})}}},async url=>({ok:true,body:new ReadableStream({start(c){chunks.forEach(v=>c.enqueue(v));c.close()}})}));
  const buttons=t.node('results').children.filter(n=>n.onclick);assert.equal(buttons.length,2);
  await buttons.find(n=>n.textContent.includes('视频')).onclick();
  assert.equal(picker[0].suggestedName,'overlay.mp4');assert.deepEqual(written,[1,2,3]);assert.equal(closed,true);
  assert.ok(t.node('results').children.some(n=>n.href==='/local/download/sample/overlay.mp4'));
  let fetched=false;
  const cancel=await exported({showSaveFilePicker:async()=>{throw Object.assign(Error('cancel'),{name:'AbortError'})}},async()=>{fetched=true});
  const previous=cancel.node('status').textContent;
  await cancel.node('results').children.find(n=>n.onclick&&n.textContent.includes('视频')).onclick();assert.equal(fetched,false);assert.equal(cancel.node('status').textContent,previous);
  let aborted=false;
  const fail=await exported({showSaveFilePicker:async()=>({createWritable:async()=>({write:async()=>{throw Error('磁盘已满')},abort:async()=>{aborted=true}})})},async()=>({ok:true,body:new ReadableStream({start(c){c.enqueue(new Uint8Array([1]));c.close()}})}));
  await fail.node('results').children.find(n=>n.onclick&&n.textContent.includes('ZIP')).onclick();assert.equal(aborted,true);assert.match(fail.node('status').textContent,/磁盘已满/);
  const fallback=await exported({},async()=>{throw Error('不应下载到内存')});
  await fallback.node('results').children.find(n=>n.onclick&&n.textContent.includes('视频')).onclick();
  assert.match(fallback.node('status').textContent,/右键.*另存为/);assert.match(fallback.node('status').textContent,/浏览器/);
}
test('多目标编号无重复、跨帧提示恢复、源与处理帧率显示',targets);
test('流式另存为、取消、失败中止和浏览器回退',saves);
