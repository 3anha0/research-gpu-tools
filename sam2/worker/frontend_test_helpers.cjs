const fs=require('node:fs'),vm=require('node:vm');
const html=fs.readFileSync(__dirname+'/workbench.html','utf8');
const script=html.match(/<script>([\s\S]*?)<\/script>/)[1];
function setup(overrides={}){
  const nodes={},requests=[],forms=[];
  const makeNode=(id='')=>({id,value:'',textContent:'',style:{},dataset:{},files:[],children:[],hidden:false,
    getContext:()=>({clearRect(){},drawImage(){},beginPath(){},arc(){},fill(){},stroke(){},strokeRect(){}}),
    append(...items){this.children.push(...items)},replaceChildren(...items){this.children=items},
    getBoundingClientRect:()=>({left:0,top:0,width:640,height:360})});
  const node=id=>nodes[id]||(nodes[id]=makeNode(id));
  for(const m of html.matchAll(/<(input|select|button|p|span)[^>]*\bid="([^"]+)"[^>]*>/g)){
    const el=node(m[2]),value=m[0].match(/\bvalue="([^"]*)"/);if(value)el.value=value[1];
    if(m[1]==='select'){
      const options=html.slice(m.index+m[0].length).split('</select>')[0];
      const all=[...options.matchAll(/<option([^>]*)>([^<]*)<\/option>/g)];
      const selected=all.find(o=>/\bselected\b/.test(o[1]))||all[0];
      el.value=selected?.[1].match(/\bvalue="([^"]*)"/)?.[1]??selected?.[2]??'';
    }
  }
  class FakeImage{constructor(){this.complete=true;this.naturalWidth=640}set src(v){this._src=v;queueMicrotask(()=>this.onload?.())}}
  const description={session:'sample',kind:'video',name:'test.mp4',width:640,height:360,frames:50,fps:5,source_fps:30,processing_fps:5,estimated_frame_ram_mb:80,start_sec:0,prompts:[]};
  const context={document:{getElementById:node,querySelectorAll:()=>Object.values(nodes),createElement:()=>makeNode()},Image:FakeImage,
    history:{replaceState(){}},URLSearchParams,location:{search:''},console,setTimeout,queueMicrotask,
    FormData:class{constructor(){this.values={};forms.push(this.values)}append(k,v){this.values[k]=v}},
    fetch:async(url,opt)=>{requests.push({url,opt});if(overrides.fetch)return overrides.fetch(url,opt);return {ok:true,json:async()=>url==='/local/health'?{gpu:'test',device:'cuda:0',torch:'test'}:description}},
    ...overrides.context};
  context.window=context;
  vm.createContext(context);vm.runInContext(script,context);
  return {node,nodes,requests,forms,context,description,run:expr=>vm.runInContext(expr,context),ready:()=>new Promise(r=>setImmediate(r))};
}
module.exports={setup};
