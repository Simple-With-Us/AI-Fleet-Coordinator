// Local send-idempotency journal only. Not an ownership registry or pending queue.
import fs from 'node:fs';import path from 'node:path';import{createHash}from'node:crypto';
export function openJournal(dir){
 fs.mkdirSync(dir,{recursive:true,mode:0o700});
 function guard(){const s=fs.lstatSync(dir);if(!s.isDirectory()||s.isSymbolicLink()||s.uid!==process.getuid()||(s.mode&0o077))throw Error('journal-custody');}
 guard();
 const file=id=>path.join(dir,createHash('sha256').update(id).digest('hex')+'.json');
 return{async outcome(id){guard();const p=file(id)+'.outcome';try{const fd=fs.openSync(p,fs.constants.O_RDONLY|fs.constants.O_NOFOLLOW);try{const st=fs.fstatSync(fd);if(!st.isFile()||st.uid!==process.getuid()||(st.mode&0o077)||st.nlink!==1)throw Error('outcome-custody');return JSON.parse(fs.readFileSync(fd,'utf8')).state;}finally{fs.closeSync(fd)}}catch(e){if(e.code==='ENOENT')return 'unknown';throw e}},async settle(id,state){guard();if(!['persisted','rejected'].includes(state))throw Error('outcome-invalid');let fd;try{fd=fs.openSync(file(id)+'.outcome',fs.constants.O_WRONLY|fs.constants.O_CREAT|fs.constants.O_EXCL|fs.constants.O_NOFOLLOW,0o600);fs.writeFileSync(fd,JSON.stringify({state}));fs.fsyncSync(fd);}catch(e){if(e.code!=='EEXIST')throw e;}finally{if(fd!==undefined)fs.closeSync(fd)}const parent=fs.openSync(dir,fs.constants.O_RDONLY);try{fs.fsyncSync(parent)}finally{fs.closeSync(parent)}},async get(id){guard();let fd;
  try{fd=fs.openSync(file(id),fs.constants.O_RDONLY|fs.constants.O_NOFOLLOW);const s=fs.fstatSync(fd);if(!s.isFile()||s.uid!==process.getuid()||(s.mode&0o077)||s.nlink!==1||s.size>32768)throw Error('journal-record-custody');return JSON.parse(fs.readFileSync(fd,'utf8'));}
  catch(e){if(e.code==='ENOENT')return null;throw e;}finally{if(fd!==undefined)fs.closeSync(fd)}
 },async reserve(id,record){guard();let fd;
  try{fd=fs.openSync(file(id),fs.constants.O_WRONLY|fs.constants.O_CREAT|fs.constants.O_EXCL|fs.constants.O_NOFOLLOW,0o600);fs.writeFileSync(fd,JSON.stringify(record));fs.fsyncSync(fd);fs.closeSync(fd);fd=undefined;
   const parent=fs.openSync(dir,fs.constants.O_RDONLY);try{fs.fsyncSync(parent)}finally{fs.closeSync(parent)}return true;
  }catch(e){if(e.code==='EEXIST')return false;throw e;}finally{if(fd!==undefined)fs.closeSync(fd)}
 }};
}
