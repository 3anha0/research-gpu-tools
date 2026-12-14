(() => {
 'use strict';
 if(location.pathname!=='/local/'||location.origin!==__SAM2_SHARED_ORIGIN__)return;
 window.sam2Shared=true;
 const waiting=new Map();let sequence=0;
 const invoke=(action,args={})=>new Promise((resolve,reject)=>{
   const id=Date.now().toString(36)+'_'+(++sequence);waiting.set(id,{resolve,reject});
   window.chrome.webview.postMessage(JSON.stringify({action,id,...args}));
 });
 window.sam2DesktopSave=path=>invoke('save',{path});
 window.sam2DesktopUpload=options=>invoke('upload',{options}).then(reply=>reply.result);
 window.chrome.webview.addEventListener('message',event=>{
   const value=event.data,item=waiting.get(value.id);if(!item)return;waiting.delete(value.id);
   if(value.error)item.reject(new Error(value.error));else item.resolve(value);
 });
 window.addEventListener('DOMContentLoaded',()=>{
   const input=document.getElementById('file');
   if(input){
     input.hidden=true;
     const button=document.createElement('button'),name=document.createElement('p');
     button.id='native-file';button.type='button';button.textContent='选择图片或视频…';name.className='muted';name.textContent='尚未选择文件';
     input.after(button,name);
     button.onclick=async()=>{try{const reply=await invoke('choose');if(!reply.cancelled){window.sam2DesktopFile=reply.result;name.textContent=reply.result.name+'（'+(reply.result.size/1024/1024).toFixed(1)+' MiB）';}}catch(e){window.sam2DesktopFile=null;name.textContent=e.message;}};
   }
   const official=document.querySelector('header a');if(official)official.hidden=true;
   const heading=document.querySelector('h1');if(heading)heading.textContent='SAM2对象跟踪';
   document.title='SAM2对象跟踪';
   const note=document.getElementById('session-note');
   if(note)note.textContent='关闭窗口后追踪继续；重开可恢复任务。载入新文件会替换当前会话，已生成结果保留。';
 });
})();
