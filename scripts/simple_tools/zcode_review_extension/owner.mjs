import{spawn}from'node:child_process';
export function makeOwnerCheck({python,script,env}){
 if(!python.startsWith('/')||!script.startsWith('/'))throw Error('owner-paths-must-be-absolute');
 return event=>new Promise(resolve=>{
  const c=spawn(python,[script],{env,stdio:['pipe','pipe','ignore']});let size=0,chunks=[],done=false;
  const finish=x=>{if(done)return;done=true;clearTimeout(timer);resolve(x)};
  const timer=setTimeout(()=>{c.kill();finish(false)},20000);
  c.on('error',()=>finish(false));c.stdout.on('data',b=>{size+=b.length;if(size>1024){c.kill();finish(false)}else chunks.push(b)});
  c.on('close',code=>{if(code!==0){finish(false);return}try{const r=JSON.parse(Buffer.concat(chunks).toString());finish(r.allowed===true)}catch{finish(false)}});
  c.stdin.on('error',()=>finish(false));c.stdin.end(JSON.stringify(event));
 });
}
