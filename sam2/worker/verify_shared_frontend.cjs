const assert=require('node:assert/strict');
const test=require('node:test');
const {setup}=require('./frontend_test_helpers.cjs');

test('分享模式限制8目标，普通模式保持255',async()=>{
 const t=setup({context:{sam2Shared:true}});await t.ready();
 t.context.saved=t.description;await t.run('useSession(saved)');
 assert.equal(Number(t.node('object').max),8);
 t.node('object').value='9';assert.throws(()=>t.run('objectId()'),/8/);
 t.node('object').value='1';for(let i=0;i<7;i++)await t.node('add-object').onclick();
 await t.node('add-object').onclick();assert.match(t.node('status').textContent,/8/);
 const personal=setup();await personal.ready();personal.node('object').value='255';assert.equal(personal.run('objectId()'),255);
});
test('202操作轮询，恢复本人会话和已完成任务',async()=>{
 let polls=0;const job='20260101-120000-abcdef01';
 const t=setup({context:{sam2Shared:true,setTimeout:fn=>{queueMicrotask(fn);return 1}},fetch:async(url,opt)=>{
   let value;
   if(url==='/local/health')value={gpu:'test',device:'cuda:0',torch:'test',worker_ready:true,max_objects:8};
   else if(url==='/shared/me')value={session:{session:'restored',kind:'image',name:'mine.png',width:640,height:360,frames:1,fps:1,start_sec:0,prompts:[]},job};
   else if(url==='/local/session/restored')value={session:'restored',kind:'image',name:'mine.png',width:640,height:360,frames:1,fps:1,start_sec:0,prompts:[{frame:0,object:3,points:[[10,20]],labels:[1],box:null}]};
   else if(url==='/local/job/'+job)value={status:'done',total:1,done:1,result:{frames:1,elapsed_sec:1},download:`/local/results/${job}/masks.zip`,preview:`/local/results/${job}/overlay_00000.jpg`};
   else if(url==='/local/reset')return {ok:true,status:202,json:async()=>({operation:'a'.repeat(32)})};
   else if(url==='/shared/operations/'+'a'.repeat(32)){polls++;value=polls===1?{state:'queued',position:2}:{state:'done',response_status:200,response_json:{ok:true}};}
   else throw Error('unexpected '+url);
   return {ok:true,status:200,json:async()=>value};
 }});await t.ready();await t.ready();
 assert.equal(t.run('session.session'),'restored');
 assert.equal(Number(t.node('object').value),3,'应重新读取会话，恢复最后保存的提示');
 assert.ok(t.node('results').children.some(n=>n.href===`/local/results/${job}/masks.zip`));
 const preview=t.node('results').children.find(n=>n.textContent==='查看首帧叠加图');
 assert.equal(typeof preview.onclick,'function','分享版预览应留在工作台中');
 let prevented=false;await preview.onclick({preventDefault(){prevented=true}});assert.equal(prevented,true);
 await t.run('api("reset",{session:"restored"})');assert.equal(polls,2);
 assert.ok(t.requests.some(r=>r.url==='/shared/me'));
});
test('worker离线可以重试且不使用管理员操作',async()=>{
 const t=setup({context:{sam2Shared:true},fetch:async()=>({ok:true,json:async()=>({worker_ready:false})})});await t.ready();
 assert.match(t.node('status').textContent,/离线|未就绪|重试/);
});
test('桌面选择的文件走原生上传并轮询，网页不重建空的文件表单',async()=>{
 let uploads=0;
 const t=setup({context:{sam2Shared:true,sam2DesktopFile:{name:'example.mp4',size:11433864},sam2DesktopUpload:async options=>{uploads++;assert.equal(options.seconds,10);return {operation:'b'.repeat(32)}}},fetch:async url=>({ok:true,status:200,json:async()=>url.startsWith('/shared/operations/')?{state:'done',response_json:{session:'native',kind:'video',name:'example.mp4',width:720,height:469,frames:10,fps:1,start_sec:0,prompts:[]}}:{worker_ready:true}})});
 await t.ready();await t.node('load').onclick();
 assert.equal(uploads,1);assert.equal(t.forms.length,0);assert.equal(t.run('session.session'),'native');
 assert.equal(t.requests.some(r=>r.url==='/local/load'),false);
});
