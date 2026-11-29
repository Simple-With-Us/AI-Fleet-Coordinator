// Official extension entry composes this only after exact host qualification.
import path from'node:path';
import{openJournal}from'./journal.mjs';import{makeDelivery}from'./delivery.mjs';
import{startBridge}from'./bridge.mjs';import{makeOwnerCheck}from'./owner.mjs';
export async function startRuntime(ctx,{python,ownerScript,registryEnvironment}){
 const sessionId='sess_0c411062-620e-4acf-8b5d-e55d5e246af1';
 const r=await ctx.sessions.readSession({sessionId,view:'summary'});const target=r.summary?.session;
 if(!target||target.kind!=='app'||target.sessionId!==sessionId||target.workspacePath!=='/Users/jay/Code/BotFleet'||typeof target.sourceServerId!=='string'||!target.sourceServerId)throw Error('host-reference-not-qualified');
 const delivery=makeDelivery({sessions:ctx.sessions,pluginId:ctx.extension.id,target,journal:openJournal(path.join(ctx.extension.dataPath,'send-journal')),checkOwner:makeOwnerCheck({python,script:ownerScript,env:registryEnvironment})});
 await delivery.qualify();
 const bridge=await startBridge({directory:path.join(registryEnvironment.HOME,'.local/state/fleet-review-alerts/bridge'),delivery});
 return {target,socket:bridge.socket,dispose:()=>bridge.dispose()};
}
