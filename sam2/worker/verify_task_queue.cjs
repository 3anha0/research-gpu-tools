const assert=require('node:assert/strict');
const test=require('node:test');
const {setup}=require('./frontend_test_helpers.cjs');
const reply=(value,status=200)=>({ok:status<400,status,json:async()=>value,text:async()=>JSON.stringify(value)});
const job='20261112-120000-abcdef12';
function fixture(shared=false,handler=()=>({})){return setup({context:{sam2Shared:shared,setTimeout:fn=>{queueMicrotask(fn);return 1}},fetch:async(url,opt)=>{if(url==='/local/health')return reply({gpu:'test',worker_ready:true});if(url==='/shared/me')return reply({});return handler(url,opt);}})}

test('本人列表刷新，busy期间取消仍可点击并保留完成任务下载',async()=>{
 let cancelled=false,reads=0;
 const t=fixture(false,(url,opt)=>{if(url==='/local/tasks'){reads++;return reply({tasks:[{job,status:cancelled?'cancelled':'queued',position:2},{job:'20261112-120001-abcdef13',status:'done',download:'/local/results/old/masks.zip'}]})}if(url==='/local/cancel'){assert.equal(JSON.parse(opt.body).job,job);cancelled=true;return reply({job,status:'cancelled'});}throw Error(url)});
 await t.ready();await t.node('refresh-tasks').onclick();
 const findCancel=()=>t.node('my-tasks').children.flatMap(n=>n.children).find(n=>n.textContent==='取消追踪');
 const button=findCancel();assert.ok(button);t.run('setBusy(true)');assert.equal(button.disabled,false);assert.equal(t.node('refresh-tasks').disabled,false);
 await button.onclick();assert.ok(cancelled);assert.match(t.node('my-tasks').children[0].children[0].textContent,/已取消/);
 assert.ok(t.node('my-tasks').children.flatMap(n=>n.children).some(n=>n.href==='/local/results/old/masks.zip'));
 assert.equal(t.requests.some(r=>r.url.startsWith('/shared/')),false);assert.ok(reads<=3);
});

test('watchJob识别cancelling并在cancelled结束，保留旧下载',async()=>{
 let polls=0;const t=fixture(false,url=>url==='/local/tasks'?reply({tasks:[]}):reply({job,status:++polls===1?'cancelling':'cancelled',done:2,total:9}));
 await t.ready();const old={textContent:'旧下载'};t.node('results').append(old);await t.run(`watchJob('${job}')`);
 assert.equal(polls,2);assert.match(t.node('status').textContent,/已取消/);assert.equal(t.node('progress').hidden,true);assert.ok(t.node('results').children.includes(old));
});

test('共享排队取消直接请求入口；执行中409有明确提示；cancelled停止operation轮询',async()=>{
 const id='a'.repeat(32);let state='queued',polls=0;
 const t=fixture(true,(url,opt)=>{if(url==='/shared/queue')return reply({operations:[{id,path:'/local/load',state,position:2,cancellable:state==='queued'}]});if(url==='/local/tasks')return reply({tasks:[]});if(url==='/shared/cancel'){assert.equal(JSON.parse(opt.body).operation,id);return reply({error:'running'},409)}if(url.startsWith('/shared/operations/')){polls++;return reply({state:'cancelled'})}throw Error(url)});
 await t.ready();await t.node('refresh-tasks').onclick();const cancel=t.node('my-operations').children[0].children.find(n=>n.textContent==='取消排队');assert.ok(cancel);t.run('setBusy(true)');assert.equal(cancel.disabled,false);await cancel.onclick();assert.match(t.node('task-note').textContent,/追踪取消|当前操作结束/);
 await assert.rejects(t.run(`finishOperation({operation:'${id}'})`),/已取消/);assert.equal(polls,1);
 state='running';await t.node('refresh-tasks').onclick();assert.equal(t.node('my-operations').children[0].children.some(n=>n.textContent==='取消排队'),false);
});

test('共享api的504 operation继续轮询，避免重复提交；非法operation拒绝',async()=>{
 let polls=0,submits=0;const id='b'.repeat(32);
 const t=fixture(true,url=>{if(url==='/local/export'){submits++;return reply({operation:id},504)}if(url==='/local/reset')return reply({operation:'bad'},504);if(url==='/shared/operations/'+id){polls++;return reply({state:polls===1?'queued':'done',response_json:{job}})}throw Error(url)});
 await t.ready();assert.equal((await t.run('api("export",{session:"sample"})')).job,job);assert.equal(polls,2);assert.equal(submits,1);
 await assert.rejects(t.run('api("reset",{session:"sample"})'),/编号无效/);
});

test('完成任务不可取消，切换会话后任务列表仍保留下载',async()=>{
 const t=fixture(false,url=>reply({tasks:[{job,status:'done',download:'/local/results/'+job+'/masks.zip'}]}));await t.ready();await t.node('refresh-tasks').onclick();
 t.context.saved=t.description;await t.run('useSession(saved)');const nodes=t.node('my-tasks').children.flatMap(n=>n.children);assert.equal(nodes.some(n=>n.textContent==='取消追踪'),false);assert.ok(nodes.some(n=>n.href?.endsWith('/masks.zip')));
});
