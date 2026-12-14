// 验证默认只清当前帧，以及整段重置必须确认；不连接真实 GPU 或修改用户会话。
const assert=require('node:assert/strict');
const test=require('node:test');
const {setup}=require('./frontend_test_helpers.cjs');

async function prepared(context={},fetch){
 const t=setup({context,...(fetch?{fetch}: {})});await t.ready();
 t.context.saved={...t.description,prompts:[
  {frame:0,object:1,points:[[10,20]],labels:[1],box:null},
  {frame:5,object:1,points:[[30,40],[50,60]],labels:[1,0],box:null},
  {frame:5,object:2,points:[],labels:[],box:[10,20,80,100]},
  {frame:9,object:2,points:[[70,80]],labels:[1],box:null}
 ]};
 await t.run('useSession(saved)');await t.run('showFrame(5)');
 t.node('object').value='2';t.node('object').onchange();return t;
}
function keys(t){return JSON.parse(t.run('JSON.stringify(Object.entries(prompts).filter(([,p])=>p.points.length||p.box).map(([k])=>k).sort())'));}

test('一键清除本帧所有目标的点和框，保留其他帧与目标编号',async()=>{
 const t=await prepared();
 assert.equal(typeof t.node('clear-frame').onclick,'function','缺少清除本帧按钮');
 await t.node('clear-frame').onclick();
 assert.deepEqual(keys(t),['0:1','9:2']);
 const clears=t.requests.filter(r=>r.url==='/local/clear_prompt').map(r=>JSON.parse(r.opt.body));
 assert.deepEqual(clears,[{session:'sample',frame:5,object:1},{session:'sample',frame:5,object:2}]);
 assert.equal(t.requests.some(r=>r.url==='/local/reset'),false,'本帧操作不得重置整段');
 assert.equal(Number(t.node('object').value),2);assert.equal(t.run('frame'),5);
 assert.match(t.node('status').textContent,/其他帧.*保留/);
});

test('本帧无手动提示时不请求删除其他帧的提示',async()=>{
 const t=await prepared();await t.run('showFrame(7)');
 assert.equal(typeof t.node('clear-frame').onclick,'function');await t.node('clear-frame').onclick();
 assert.equal(t.requests.some(r=>r.url==='/local/clear_prompt'||r.url==='/local/reset'),false);
 assert.deepEqual(keys(t),['0:1','5:1','5:2','9:2']);assert.match(t.node('status').textContent,/没有.*提示/);
});

test('整段重置取消时不动标注，确认后才重置',async()=>{
 let consent=false;const warnings=[];
 const t=await prepared({confirm:text=>{warnings.push(text);return consent;}});
 await t.node('reset').onclick();
 assert.equal(t.requests.some(r=>r.url==='/local/reset'),false,'取消确认后仍发送了重置');
 assert.deepEqual(keys(t),['0:1','5:1','5:2','9:2']);
 consent=true;await t.node('reset').onclick();assert.equal(warnings.length,2);
 assert.match(warnings[0],/所有帧/);assert.deepEqual(keys(t),[]);
 assert.equal(t.requests.filter(r=>r.url==='/local/reset').length,1);
});

test('清除中途失败时保留未清除提示，允许继续重试',async()=>{
 let fail=true;
 const t=await prepared({},async(url,opt)=>{
  if(url==='/local/clear_prompt'&&JSON.parse(opt.body).object===2&&fail)return {ok:false,text:async()=>JSON.stringify({error:'连接中断'})};
  return {ok:true,json:async()=>({gpu:'test',device:'cuda:0',torch:'test'})};
 });
 assert.equal(typeof t.node('clear-frame').onclick,'function');await t.node('clear-frame').onclick();
 assert.deepEqual(keys(t),['0:1','5:2','9:2']);assert.match(t.node('status').textContent,/连接中断/);
 fail=false;await t.node('clear-frame').onclick();assert.deepEqual(keys(t),['0:1','9:2']);
});
