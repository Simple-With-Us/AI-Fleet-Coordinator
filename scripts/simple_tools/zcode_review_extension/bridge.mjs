// Same-user local transport only. No listener starts until startBridge is called.
import net from 'node:net';
import fs from 'node:fs/promises';
import path from 'node:path';
const LIMIT=16384;
export async function startBridge({directory,delivery}){
 const uid=process.getuid();
 await fs.mkdir(directory,{recursive:true,mode:0o700});
 const st=await fs.lstat(directory);
 if(!st.isDirectory()||st.isSymbolicLink()||st.uid!==uid||(st.mode&0o777)!==0o700)throw Error('bridge-directory-unsafe');
 const socket=path.join(directory,'delivery.sock');
 // Never unlink an existing listener, stale endpoint, or unknown filesystem node.
 // Host restarts need explicit endpoint reconciliation before enabling delivery.
 try{await fs.lstat(socket);throw Error('bridge-endpoint-exists')}catch(e){if(e.code!=='ENOENT')throw e}
 const active=new Set();let closing=false;
 const server=net.createServer(c=>{
  active.add(c);c.setTimeout(5000,()=>c.destroy());
  let bytes=0,chunks=[],done=false;
  const answer=x=>{if(!c.destroyed)c.end(JSON.stringify(x)+'\n')};
  c.on('error',()=>{});c.on('close',()=>active.delete(c));
  c.on('data',chunk=>{
   if(done){c.destroy();return}bytes+=chunk.length;
   if(bytes>LIMIT){done=true;answer({state:'rejected',code:'bridge-request-too-large'});return}
   chunks.push(chunk);let body=Buffer.concat(chunks);const i=body.indexOf(10);
   if(i<0)return;done=true;
   if(i!==body.length-1){answer({state:'rejected',code:'bridge-framing'});return}
   let r;try{r=JSON.parse(body.subarray(0,i).toString('utf8'))}catch{answer({state:'rejected',code:'bridge-json'});return}
   if(closing||!r||Object.getPrototypeOf(r)!==Object.prototype||Object.keys(r).sort().join(',')!=='event,version'||r.version!==1){answer({state:'rejected',code:'bridge-contract'});return}
   // No raw prompt, target override, arbitrary command or facade method is accepted.
   c.setTimeout(30000,()=>c.destroy());
   Promise.resolve().then(()=>delivery.deliver(r.event)).then(answer,e=>answer(e?.message==='owner-source-unavailable'?{state:'retry',code:'owner-source-unavailable'}:{state:'unknown',code:'bridge-delivery-failed'}));
  });
 });
 await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(socket,resolve)});
 await fs.chmod(socket,0o600);const original=await fs.lstat(socket);
 return {socket,async dispose(){
  closing=true;for(const c of active)c.destroy();
  await new Promise(resolve=>server.close(resolve));
  const now=await fs.lstat(socket).catch(e=>{if(e.code==='ENOENT')return null;throw e});
  if(now&&now.ino===original.ino&&now.dev===original.dev)await fs.unlink(socket);
 }};
}
