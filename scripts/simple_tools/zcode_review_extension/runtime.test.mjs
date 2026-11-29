import{test}from'node:test';import assert from'node:assert/strict';
import fs from'node:fs';import os from'node:os';import path from'node:path';
import{startRuntime}from'./runtime.mjs';
const expected={sessionId:'sess_target',workspacePath:'/w'};
const good={kind:'app',sessionId:'sess_target',workspacePath:'/w',sourceServerId:'local'};
function ctx(pages){let calls=0;const requests=[];return{requests,sessions:{listSessions:async req=>{requests.push(req);return pages[calls++]},readSession:async()=>{throw Error('legacy parser must not run')},readRows:async()=>{throw Error('row-read-marker')}},extension:{id:'plugin',dataPath:'/not-written'}}}
const opts={expected,registryEnvironment:{HOME:'/not-written'},python:'/usr/bin/python',ownerScript:'/owner.py'};
test('activation uses supported task-tree exact reference, never legacy summary',async()=>{const dir=fs.mkdtempSync(path.join(os.tmpdir(),'runtime-test-'));try{const c=ctx([{sessions:[{session:good}]}]);c.extension.dataPath=dir;await assert.rejects(startRuntime(c,opts),/row-read-marker/)}finally{fs.rmSync(dir,{recursive:true,force:true})}});
test('activation rejects duplicate target refs before journal opens',async()=>{await assert.rejects(startRuntime(ctx([{sessions:[{session:good},{session:good}]}]),opts),/host-reference/)});
test('activation refuses workspace mismatch and cursor cycle',async()=>{await assert.rejects(startRuntime(ctx([{sessions:[{session:{...good,workspacePath:'/other'}}]}]),opts),/host-reference/);await assert.rejects(startRuntime(ctx([{sessions:[],nextCursor:'x'},{sessions:[],nextCursor:'x'}]),opts),/host-reference/)});

test('activation rejects malformed cursors and missing capability',async()=>{for(const nextCursor of ['',false,0,{},[]])await assert.rejects(startRuntime(ctx([{sessions:[{session:good}],nextCursor}]),opts),/host-reference/);const c=ctx([]);delete c.sessions.listSessions;await assert.rejects(startRuntime(c,opts),/host-reference/)});

test('activation carries exact supported cursor settings until target on later page',async()=>{
 const dir=fs.mkdtempSync(path.join(os.tmpdir(),'runtime-page-test-'));
 try{
  const c=ctx([{sessions:[],nextCursor:'page-two'},{sessions:[{session:good}]}]);c.extension.dataPath=dir;
  await assert.rejects(startRuntime(c,opts),/row-read-marker/);
  assert.deepEqual(c.requests,[{archived:'include',limit:200},{archived:'include',limit:200,cursor:'page-two'}]);
 }finally{fs.rmSync(dir,{recursive:true,force:true})}
});
