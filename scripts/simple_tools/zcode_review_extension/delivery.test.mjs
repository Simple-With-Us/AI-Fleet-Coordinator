import{test}from'node:test';import assert from'node:assert/strict';
import{makeDelivery,expectedCommandId}from'./delivery.mjs';
const target={sessionId:'s',workspacePath:'/w',sourceServerId:'host'};
const event={wakeId:'ra-fresh',repo:'Org/Repo',number:1,kind:'findings_added'};
function fixture(){let sent=0,owner=true,wrong=false,crash=false;const records=new Map(),rows=[];
 const pluginId='fleet-review-alerts@local';const commandId=expectedCommandId(target.sourceServerId,pluginId,event.wakeId);
 const sessions={readSession:async()=>({view:'summary',summary:{session:wrong?{...target,sessionId:'other'}:target}}),readRows:async()=>({rows,hasMore:false}),sendToSession:async arg=>{sent++;if(crash)throw Error('lost');rows.push({kind:'userInput',rowId:1,sourceCommandId:commandId,text:arg.prompt,source:{kind:'extension',pluginId}});return{requestId:arg.requestId,session:target,operation:{session:target,sessionId:'s',commandId},admission:'accepted'}}};
 const journal={get:async id=>records.get(id),reserve:async(id,r)=>{if(records.has(id))return false;records.set(id,r);return true}};
 const d=makeDelivery({sessions,pluginId,target,journal,checkOwner:async()=>owner});return{d,records,rows,count:()=>sent,revoke:()=>owner=false,wrong:()=>wrong=true,crash:()=>crash=true,sessions};}
 test('exact facade send and canonical readback',async()=>{const f=fixture();assert.equal((await f.d.deliver(event)).state,'persisted');assert.equal(f.count(),1)});
 test('same identity reconciles without another send',async()=>{const f=fixture();await f.d.deliver(event);assert.equal((await f.d.deliver(event)).state,'persisted');assert.equal(f.count(),1)});
 test('lost result never replays',async()=>{const f=fixture();f.crash();assert.equal((await f.d.deliver(event)).state,'unknown');assert.equal((await f.d.deliver(event)).state,'unknown');assert.equal(f.count(),1)});
 test('changed event under same id conflicts',async()=>{const f=fixture();await f.d.deliver(event);await assert.rejects(f.d.deliver({...event,number:2}),/request-conflict/);assert.equal(f.count(),1)});
 test('wrong reference cannot send',async()=>{const f=fixture();f.wrong();await assert.rejects(f.d.deliver(event),/target-reference/);assert.equal(f.count(),0)});
 test('final owner failure cannot send',async()=>{const f=fixture();f.revoke();assert.equal((await f.d.deliver(event)).state,'rejected');assert.equal(f.count(),0);assert.equal(f.records.size,0)});
 test('grant denial cannot send',async()=>{const f=fixture();f.sessions.readSession=async()=>{throw Error('not-granted')};await assert.rejects(f.d.deliver(event),/not-granted/);assert.equal(f.count(),0)});
 test('text alone cannot prove receipt',async()=>{const f=fixture();await f.d.deliver(event);delete f.rows[0].sourceCommandId;assert.equal((await f.d.deliver(event)).state,'unknown');assert.equal(f.count(),1)});
 test('wrong plugin attribution cannot prove receipt',async()=>{const f=fixture();await f.d.deliver(event);f.rows[0].source.pluginId='other';assert.equal((await f.d.deliver(event)).state,'unknown')});
 test('read-only qualification makes no send',async()=>{const f=fixture();assert.equal((await f.d.qualify()).sendTested,false);assert.equal(f.count(),0)});

test('nested project mismatch refuses before send',async()=>{const f=fixture();f.sessions.readSession=async()=>({summary:{session:{...target,project:{kind:'app',projectId:'unexpected'}}}});await assert.rejects(f.d.deliver(event),/target-reference/);assert.equal(f.count(),0)});
test('reference kind mismatch refuses before send',async()=>{const f=fixture();f.sessions.readSession=async()=>({summary:{session:{...target,kind:'cli'}}});await assert.rejects(f.d.deliver(event),/target-reference/);assert.equal(f.count(),0)});
test('definite rejection remains explicit without replay under same command identity',async()=>{const f=fixture();let outcome='unknown';f.d=makeDelivery({sessions:{...f.sessions,sendToSession:async arg=>({requestId:arg.requestId,session:target,operation:{session:target,sessionId:'s',commandId:expectedCommandId(target.sourceServerId,'fleet-review-alerts@local',arg.requestId)},admission:'rejected'})},pluginId:'fleet-review-alerts@local',target,journal:{get:async id=>f.records.get(id),reserve:async(id,v)=>{f.records.set(id,v);return true},settle:async(id,s)=>outcome=s,outcome:async()=>outcome},checkOwner:async()=>true});assert.equal((await f.d.deliver(event)).state,'rejected');assert.equal((await f.d.deliver(event)).state,'rejected')});
