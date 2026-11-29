// Official extension entry composes this only after exact host qualification.
import path from'node:path';
import{openJournal}from'./journal.mjs';import{makeDelivery}from'./delivery.mjs';
import{startBridge}from'./bridge.mjs';import{makeOwnerCheck}from'./owner.mjs';
export async function startRuntime(ctx,{python,ownerScript,registryEnvironment,expected}){
 const sessionId=expected.sessionId;
 if(typeof ctx.sessions.listSessions!=='function')throw Error('host-reference-not-qualified');
 let cursor,target,seen=new Set(),matches=[];
 while(true){
  const r=await ctx.sessions.listSessions({archived:'include',limit:200,...(cursor?{cursor}:{})});
  if(!Array.isArray(r.sessions))throw Error('host-reference-not-qualified');
  matches.push(...r.sessions.filter(x=>x.session?.sessionId===sessionId).map(x=>x.session));
  if(r.nextCursor===undefined||r.nextCursor===null)break;
  if(typeof r.nextCursor!=='string'||!r.nextCursor)throw Error('host-reference-not-qualified');
  if(seen.has(r.nextCursor))throw Error('host-reference-not-qualified');
  seen.add(r.nextCursor);cursor=r.nextCursor;
 }
 if(matches.length!==1)throw Error('host-reference-not-qualified');
 target=matches[0];
 if(target.kind!=='app'||target.workspacePath!==expected.workspacePath||typeof target.sourceServerId!=='string'||!target.sourceServerId)throw Error('host-reference-not-qualified');
 const delivery=makeDelivery({sessions:ctx.sessions,pluginId:ctx.extension.id,target,journal:openJournal(path.join(ctx.extension.dataPath,'send-journal')),checkOwner:makeOwnerCheck({python,script:ownerScript,env:registryEnvironment,expected})});
 // Exact task-tree reference was just qualified above; only row readability remains.
 await ctx.sessions.readRows({sessionId,limit:1});
 const bridge=await startBridge({directory:path.join(registryEnvironment.HOME,'.local/state/fleet-review-alerts/bridge'),delivery});
 return {target,socket:bridge.socket,dispose:()=>bridge.dispose()};
}
