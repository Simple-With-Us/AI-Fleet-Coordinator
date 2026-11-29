import {createHash} from 'node:crypto';
export function expectedCommandId(sourceServerId,pluginId,requestId){
 return 'app-control-'+createHash('sha256').update(JSON.stringify([
  `${sourceServerId}:client:extension:${pluginId}`,requestId,
 ])).digest('hex');
}
function sameRef(a,b){return !!a&&!!b&&['kind','sessionId','workspacePath','sourceServerId','workspaceIdentity'].every(k=>a[k]===b[k])&&((!a.project&&!b.project)||(!!a.project&&!!b.project&&['kind','sourceServerId','projectId'].every(k=>a.project[k]===b.project[k])))}
export function makeDelivery({sessions,pluginId,target,journal,checkOwner}){
 const id=()=>target.sessionId;
 const digest=x=>createHash('sha256').update(JSON.stringify(x)).digest('hex');
 async function find(text,commandId){
  let before,seen=new Set();
  for(let page=0;page<10;page++){
   const r=await sessions.readRows({sessionId:id(),limit:200,...(before===undefined?{}:{beforeRowId:before})});
   if(!Array.isArray(r.rows))return false;
   const matches=r.rows.filter(row=>row.kind==='userInput'&&row.sourceCommandId===commandId);
   if(matches.length)return matches.length===1&&matches[0].text===text&&matches[0].source?.kind==='extension'&&matches[0].source.pluginId===pluginId;
   if(!r.hasMore)return false;
   const nums=r.rows.map(x=>x.rowId).filter(Number.isSafeInteger);
   if(!nums.length)return false;
   const next=Math.min(...nums);if(seen.has(next)||(before!==undefined&&next>=before))return false;
   seen.add(next);before=next;
  }
  return false;
 }
 async function qualify(){
  if(typeof sessions.listSessions!=='function')throw Error('target-capability-missing');
  // Discovery reads the task tree, avoiding the host's legacy event-page parser.
  // Replay the host-qualified project and require one complete exact reference.
  let cursor,found=[],seen=new Set();
  while(true){
   let r;try{r=await sessions.listSessions({...(target.project?{project:{...target.project}}:{}),archived:'include',limit:200,...(cursor?{cursor}:{})});}catch(e){if(/grant|permission|denied|forbidden/i.test(String(e?.message)))throw Error('target-grant-denied');throw Error('target-source-unavailable');}
   if(!r||typeof r!=='object')throw Error('target-source-unavailable');
   if(!Array.isArray(r.sessions))throw Error('target-discovery-shape-invalid');
   found.push(...r.sessions.filter(x=>x.session?.sessionId===id()).map(x=>x.session));
   if(r.nextCursor===undefined||r.nextCursor===null){if(found.length!==1||!sameRef(found[0],target))throw Error('target-reference-mismatch');break;}
   if(typeof r.nextCursor!=='string'||!r.nextCursor)throw Error('target-cursor-invalid');
   if(seen.has(r.nextCursor))throw Error('target-cursor-loop');
   seen.add(r.nextCursor);cursor=r.nextCursor;
  }
  try{await sessions.readRows({sessionId:id(),limit:1});}catch(e){if(/grant|permission|denied|forbidden/i.test(String(e?.message)))throw Error('target-grant-denied');throw Error('target-rows-unavailable');}
  return {target:{...target},readable:true,sendTested:false};
 }
 return {qualify,async deliver(event){
  if(!event||!/^ra-[a-zA-Z0-9._:-]{1,124}$/.test(event.wakeId)||
    !/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(event.repo)||!Number.isSafeInteger(event.number)||event.number<=0||
    !['review_submitted','review_completed','findings_added','merge_conflict','check_failure','changes_requested','ci_failed','merge_blocked'].includes(event.kind))throw Error('event-invalid');
  const requestId=event.wakeId,commandId=expectedCommandId(target.sourceServerId,pluginId,requestId);
  const text=`[review alert ${requestId}] ${event.repo}#${event.number}: ${event.kind}. Read current PR state and ownership before acting. The notification was addressed to this chat before dispatch. https://github.com/${event.repo}/pull/${event.number}`;
  const key={requestId,commandId,target,textHash:digest(text)},keyHash=digest(key);
  const old=await journal.get(requestId);
  if(old){
   if(old.keyHash!==keyHash)throw Error('request-conflict');
   if(await find(text,commandId)){await journal.settle?.(requestId,'persisted');return {state:'persisted',commandId,replayed:false,sourceServerId:target.sourceServerId,pluginId,wakeId:requestId,sessionId:id()};}
   return {state:(await journal.outcome?.(requestId))==='rejected'?'rejected':'unknown',commandId,replayed:false};
  }
  try{await qualify();}catch(e){
   // Only this branch is known to precede reservation and send. Never attach
   // counted failure semantics to journal/readback/send failures or an existing record.
   // A schema or read fault is not a registry outage: the bridge spends a bounded attempt.
   const stage=e?.message==='target-rows-unavailable'?'target-readability':e?.message==='target-source-unavailable'?'target-discovery':null;
   if(stage)return {state:'retry',code:'native-preflight-failed',stage};
   throw e;
  }
  // Final remote authority check. Later retirement can leave one stale alert here,
  // never redirects the operation or recalls an already dispatched notification.
  if(!await checkOwner(event,target))return {state:'rejected',commandId,replayed:false};
  // Exclusive durable create before send. Crashes, exceptions and absent readback
  // never release this marker or authorize another send.
  if(!await journal.reserve(requestId,{keyHash,...key}))return {state:'unknown',commandId,replayed:false};
  try{
   const result=await sessions.sendToSession({session:{...target},requestId,prompt:text});
   if(result.requestId!==requestId||!sameRef(result.session,target)||
      result.operation?.commandId!==commandId||result.operation?.sessionId!==id()||
      !sameRef(result.operation?.session,target))return {state:'unknown',commandId,replayed:false};
   if(await find(text,commandId)){await journal.settle?.(requestId,'persisted');return {state:'persisted',commandId,replayed:false,sourceServerId:target.sourceServerId,pluginId,wakeId:requestId,sessionId:id()};}
   if(result.admission==='rejected')await journal.settle?.(requestId,'rejected');
   return {state:result.admission==='rejected'?'rejected':'unknown',commandId,replayed:false};
  }catch{return {state:'unknown',commandId,replayed:false}}
 }};
}
