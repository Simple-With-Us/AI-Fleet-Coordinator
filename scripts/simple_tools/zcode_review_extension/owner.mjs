import{spawn}from'node:child_process';
export function makeOwnerCheck({python,script,env}){
 if(!python.startsWith('/')||!script.startsWith('/'))throw Error('owner-paths-must-be-absolute');
 return event=>new Promise((resolve,reject)=>{
  const c=spawn(python,[script],{env,stdio:['pipe','pipe','ignore']});let size=0,chunks=[],done=false;
  const finish=x=>{if(done)return;done=true;clearTimeout(timer);if(x instanceof Error)reject(x);else resolve(x)};
  const timer=setTimeout(()=>{c.kill();finish(Error('owner-source-unavailable'))},20000);
  c.on('error',()=>finish(Error('owner-source-unavailable')));c.stdout.on('data',b=>{size+=b.length;if(size>1024){c.kill();finish(Error('owner-source-unavailable'))}else chunks.push(b)});
  c.on('close',code=>{if(code!==0){finish(Error('owner-source-unavailable'));return}try{const r=JSON.parse(Buffer.concat(chunks).toString());finish(r.allowed===true)}catch{finish(Error('owner-source-unavailable'))}});
  c.stdin.on('error',()=>finish(Error('owner-source-unavailable')));c.stdin.end(JSON.stringify(event));
 });
}
