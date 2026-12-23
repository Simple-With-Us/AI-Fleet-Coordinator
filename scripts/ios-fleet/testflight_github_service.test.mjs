import test from 'node:test';
import assert from 'node:assert/strict';
import {generateKeyPairSync} from 'node:crypto';
import {makeServiceGitHub,serviceGitHubRefusalLabel,APP_ID,INSTALLATION_ID} from './testflight_github_service.mjs';
import {evaluateApp,makeDeps,renderTable,runCheck} from './ios_testflight_freshness.mjs';
const key=generateKeyPairSync('rsa',{modulusLength:2048}).privateKey;
function world(change={}) {
 const calls=[];const github=makeServiceGitHub({key:()=>key,fetchImpl:async(url,opts)=>{
  const route=new URL(url).pathname;calls.push({route,...opts});let result={ok:true},status=200;
  if(route==='/app')result=Object.hasOwn(change,'appResponse') ? change.appResponse : {id:APP_ID,...change.app};
  else if(route===`/app/installations/${INSTALLATION_ID}`){status=change.installFail||200;result=Object.hasOwn(change,'installationResponse') ? change.installationResponse : {app_id:APP_ID,account:{login:'Simple-With-Us'},repository_selection:'selected',suspended_at:null,...change.install};}
  else if(route.endsWith('/access_tokens')){status=change.mintFail||200;let b=JSON.parse(opts.body);result={token:'fixture',expires_at:new Date(Date.now()+60000).toISOString(),permissions:b.permissions,repositories:[{full_name:'Simple-With-Us/Example'}],...change.mint}}
  else if(route==='/installation/token')status=change.revokeFail?500:204;
  else if(change.dataFail)status=change.dataFail;
  else if(change.dispatchResponse)result=change.dispatchResponse;
  return {ok:status<400,status,json:async()=>result};
 }});return {github,calls};
}
test('missing key fails before network, never consults gh or environment',async()=>{
 let n=0;const f=makeServiceGitHub({key:()=>{throw Error('sensitive failure')},fetchImpl:()=>n++});
 await assert.rejects(()=>f('repos/Simple-With-Us/Example/commits/main'),/dedicated-testflight-service-auth-unavailable/);assert.equal(n,0);
});
test('authenticated read scoped to one repo, minimal read grant, revoked',async()=>{
 const w=world();await w.github('repos/Simple-With-Us/Example/compare/aaa...bbb');
 const m=w.calls.find(c=>c.route.endsWith('access_tokens'));assert.deepEqual(JSON.parse(m.body),{repositories:['Example'],permissions:{contents:'read',metadata:'read',checks:'read',actions_variables:'read',actions:'read'}});assert.equal(w.calls.at(-1).route,'/installation/token');assert.equal(w.calls.at(-1).method,'DELETE');
});
test('dispatch requests only actions write, revokes after execution',async()=>{
 const w=world();await w.github('repos/Simple-With-Us/Example/actions/workflows/ios-ship.yml/dispatches',{method:'POST',body:{ref:'main'}});
 assert.equal(JSON.parse(w.calls[2].body).permissions.actions,'write');assert.equal(w.calls.at(-1).method,'DELETE');
});
for(const [name,change] of Object.entries({wrongApp:{app:{id:1}},wrongInstallationApp:{install:{app_id:1}},wrongOwner:{install:{account:{login:'other'}}},suspended:{install:{suspended_at:'now'}},wrongRepo:{mint:{repositories:[{full_name:'Simple-With-Us/Other'}]}},broadPermission:{mint:{permissions:{contents:'write'}}},expired:{mint:{expires_at:'2000-01-01T00:00:00Z'}}}))test(name+' refuses data',async()=>{const w=world(change);await assert.rejects(()=>w.github('repos/Simple-With-Us/Example/commits/main'));assert.equal(w.calls.some(c=>c.route.startsWith('/repos/')),false)});
test('data failure still revokes without exposing upstream body',async()=>{const w=world({dataFail:503});await assert.rejects(()=>w.github('repos/Simple-With-Us/Example/commits/main'),/dedicated-testflight-service-auth-unavailable/);assert.equal(w.calls.at(-1).route,'/installation/token')});
test('revoke failure refuses success',async()=>{const w=world({revokeFail:true});await assert.rejects(()=>w.github('repos/Simple-With-Us/Example/commits/main'))});
test('foreign owner, traversal and unrelated writes refused before mint',async()=>{for(const route of ['repos/Other/Example/commits/main','repos/Simple-With-Us/Example/../Other']){const w=world();await assert.rejects(()=>w.github(route));assert.equal(w.calls.length,0)}const w=world();await assert.rejects(()=>w.github('repos/Simple-With-Us/Example/issues',{method:'POST'}));assert.equal(w.calls.length,0)});
test('consumer read and dispatch use dedicated adapter only',async()=>{const calls=[];const deps=makeDeps({GH_TOKEN:'synthetic-forbidden-agent-token'},{serviceGitHub:async(...a)=>{calls.push(a);return {sha:'test'}}});assert.deepEqual(await deps.gh('repos/Simple-With-Us/Example/commits/main'),{sha:'test'});await deps.ghDispatch('Simple-With-Us/Example','ios-ship.yml','main',{});assert.equal(calls.length,2);await assert.rejects(()=>deps.ghDispatch('Simple-With-Us/Example','ios-ship.yml','other',{}));assert.equal(calls.length,2)});

test('accepted dispatch survives revoke failure without throwing', async()=>{ const w=world({revokeFail:true});assert.deepEqual(await w.github('repos/Simple-With-Us/Example/actions/workflows/ios-ship.yml/dispatches',{method:'POST',body:{ref:'main'}}),{dispatchOutcome:'accepted',revocationFailed:true}); });
test('failed dispatch response is unknown and retains cleanup warning', async()=>{ const w=world({dataFail:503,revokeFail:true});await assert.rejects(()=>w.github('repos/Simple-With-Us/Example/actions/workflows/ios-ship.yml/dispatches',{method:'POST',body:{ref:'main'}}),e=>e.dispatchOutcome==='unknown'&&e.revocationFailed); });
test('auth refusal records not-attempted dispatch', async()=>{ const w=world({app:{id:0}});await assert.rejects(()=>w.github('repos/Simple-With-Us/Example/actions/workflows/ios-ship.yml/dispatches',{method:'POST',body:{ref:'main'}}),e=>e.dispatchOutcome==='not-attempted'); });
test('workflow primitive input values stringify like gh raw-field', async()=>{let got;const d=makeDeps({}, {serviceGitHub:async(...a)=>{got=a;return {dispatchOutcome:'accepted'}}});await d.ghDispatch('Simple-With-Us/Example','ios-ship.yml','main',{upload:true,count:3,label:'test'});assert.deepEqual(got[1].body.inputs,{upload:'true',count:'3',label:'test'});await assert.rejects(()=>d.ghDispatch('Simple-With-Us/Example','ios-ship.yml','main',{bad:{x:1}}));});

for(const status of [400,401,403,404,422])test(`dispatch HTTP ${status} is rejected not unknown`,async()=>{const w=world({dataFail:status});await assert.rejects(()=>w.github('repos/Simple-With-Us/Example/actions/workflows/ios-ship.yml/dispatches',{method:'POST',body:{ref:'main'}}),e=>e.dispatchOutcome==='rejected');});
test('current dispatch response retains exact run ID',async()=>{const w=world({dispatchResponse:{workflow_run_id:987}});const out=await w.github('repos/Simple-With-Us/Example/actions/workflows/ios-ship.yml/dispatches',{method:'POST',body:{ref:'main'}});assert.equal(out.runId,987);assert.equal(w.calls[0].headers['X-GitHub-Api-Version'],'2026-03-10');});
test('service deadline halts new API traffic',async()=>{let t=0,n=0;const g=makeServiceGitHub({key:()=>key,now:()=>t,budgetMs:100,fetchImpl:async()=>{n++;throw Error('unexpected')}});t=101;await assert.rejects(()=>g('repos/Simple-With-Us/Example/commits/main'));assert.equal(n,0);});
test('consumer deadline prevents dispatch network before POST',async()=>{let t=0,n=0;const d=makeDeps({}, {clock:()=>t,runtimeBudgetMs:100,serviceGitHub:async()=>n++});t=101;await assert.rejects(()=>d.ghDispatch('Simple-With-Us/Example','ios-ship.yml','main',{}),/deadline/);assert.equal(n,0);});

test('consumer preflight refusal marks definitely not-attempted',async()=>{let n=0;const d=makeDeps({}, {serviceGitHub:async()=>n++});await assert.rejects(()=>d.ghDispatch('Simple-With-Us/Example','ios-ship.yml','other',{}),e=>e.dispatchOutcome==='not-attempted');assert.equal(n,0);});

test('consumer explicitly requests dispatch run details',async()=>{let got;const d=makeDeps({}, {serviceGitHub:async(...a)=>{got=a}});await d.ghDispatch('Simple-With-Us/Example','ios-ship.yml','main',{});assert.equal(got[1].body.return_run_details,true);});
test('deadline before POST fetch is definitely not-attempted',async()=>{let t=0,posts=0;const g=makeServiceGitHub({key:()=>key,now:()=>t,budgetMs:100,fetchImpl:async(url,opts)=>{const r=new URL(url).pathname;let j={};if(r==='/app')j={id:APP_ID};else if(r.includes('/access_tokens')){j={token:'synthetic',expires_at:new Date(100000).toISOString(),permissions:JSON.parse(opts.body).permissions,repositories:[{full_name:'Simple-With-Us/Example'}]};t=101}else if(r.includes('/app/installations/'))j={app_id:APP_ID,account:{login:'Simple-With-Us'},repository_selection:'selected',suspended_at:null};if(r.endsWith('/dispatches'))posts++;return {ok:true,status:r==='/installation/token'?204:200,json:async()=>j}}});await assert.rejects(()=>g('repos/Simple-With-Us/Example/actions/workflows/ios-ship.yml/dispatches',{method:'POST',body:{ref:'main',return_run_details:true}}),e=>e.dispatchOutcome==='not-attempted'&&serviceGitHubRefusalLabel(e)==='service-budget-exhausted');assert.equal(posts,0);});

test('run-scoped key resolution is once even across concurrent calls',async()=>{
 let keys=0,mints=0,revokes=0;
 const g=makeServiceGitHub({key:async()=>{keys++;return key},fetchImpl:async(url,opts)=>{
  const r=new URL(url).pathname;let j={ok:true};
  if(r==='/app')j={id:APP_ID};
  else if(r.endsWith('/access_tokens')){mints++;j={token:'synthetic',expires_at:new Date(Date.now()+60000).toISOString(),permissions:JSON.parse(opts.body).permissions,repositories:[{full_name:'Simple-With-Us/Example'}]}}
  else if(r.startsWith('/app/installations/'))j={app_id:APP_ID,account:{login:'Simple-With-Us'},repository_selection:'selected',suspended_at:null};
  if(r==='/installation/token')revokes++;
  return {ok:true,status:r==='/installation/token'?204:200,json:async()=>j};
 }});
 await Promise.all([g('repos/Simple-With-Us/Example/commits/main'),g('repos/Simple-With-Us/Example/commits/main')]);
 await g('repos/Simple-With-Us/Example/commits/main');assert.equal(keys,1);assert.equal(mints,3);assert.equal(revokes,3);
});
test('failed resolver promise is not retried in the same run and never emits upstream',async()=>{
 let keys=0,network=0;const g=makeServiceGitHub({key:async()=>{keys++;throw Error('synthetic-upstream-sensitive')},fetchImpl:()=>network++});
 for(let i=0;i<3;i++)await assert.rejects(()=>g('repos/Simple-With-Us/Example/commits/main'),e=>e.message==='dedicated-testflight-service-auth-unavailable');
 assert.equal(keys,1);assert.equal(network,0);
});
test('new run-scoped adapter resolves anew, not a process-global private key cache',async()=>{
 let keys=0;for(let i=0;i<2;i++){const g=makeServiceGitHub({key:()=>{keys++;throw Error('synthetic-refusal')}});await assert.rejects(()=>g('repos/Simple-With-Us/Example/commits/main'))}assert.equal(keys,2);
});

test('encoded path traversal and separators refuse before any network',async()=>{for(const suffix of ['%2e%2e/Other','a/%2e%2e/%2e%2e/Other','a%2fb','a%5Cb','a%23b','%252e%252e/Other']){const w=world();await assert.rejects(()=>w.github('repos/Simple-With-Us/Example/'+suffix),/dedicated-testflight-service-auth-unavailable/);assert.equal(w.calls.length,0);}});
test('deadline before alert spawn is definitely unsent and cleans temporary body',async()=>{let t=0,n=0;const d=makeDeps({}, {clock:()=>t,runtimeBudgetMs:100,runCmd:async()=>n++,serviceGitHub:async()=>{}});t=101;await assert.rejects(()=>d.post('fixture alert'),e=>/deadline/.test(e.message)&&e.deliveryUnknown!==true);assert.equal(n,0);});
test('alert child delivery uncertainty remains protective but preflight is unsent',async()=>{for(const code of [2,3,1]){const d=makeDeps({}, {runCmd:async()=>{const e=Error('fixture refusal');e.code=code;throw e;},serviceGitHub:async()=>{}});await assert.rejects(()=>d.post('fixture alert'),e=>e.deliveryUnknown===(code===1));}});

const readRoute = 'repos/Simple-With-Us/Example/commits/main';
const fixtureOwner = 'fixture-owner';
const fixtureRead = (adapter) => (route) => adapter(route.replace(/^repos\/fixture-owner\//, 'repos/Simple-With-Us/'));
for (const [label, change, reads] of [
 ['app-identity-mismatch', {app:{id:1}}, 1],
 ['installation-identity-mismatch', {install:{account:{login:'fixture'},repository_selection:'all'}}, 2],
 ['installation-suspended', {install:{suspended_at:'2026-08-07T18:15:00Z',repository_selection:'all'}}, 2],
 ['installation-metadata-unavailable', {installFail:503}, 2],
]) test(`reports ${label} without additional GitHub traffic`, async () => {
 const w=world(change);
 await assert.rejects(() => w.github(readRoute), e =>
   e.message==='dedicated-testflight-service-auth-unavailable' && serviceGitHubRefusalLabel(e)===label && !e.cause);
 assert.equal(w.calls.length,reads);
 assert.ok(w.calls.every(c=>c.method==='GET' && !c.route.includes('access_tokens')));
});
test('freshness row reports only finite adapter-owned GitHub labels', async () => {
 const app={repo:'Example',appleId:'1',platform:'IOS'};
 const w=world({install:{repository_selection:'all'},mintFail:403});
 const ctx={registry:{owner:fixtureOwner},asc:async()=>({data:[]}),gh:fixtureRead(w.github)};
 const report=await evaluateApp(ctx,'demo',app,new Date());
 assert.equal(report.status,'error');
 assert.equal(report.reason,'dedicated-testflight-service-auth-unavailable (repository-token-request-failed)');
 assert.equal(report.githubRefusal,'repository-token-request-failed');
 assert.match(renderTable({apps:[report],summary:{error:1},exitCode:2,generatedAt:new Date().toISOString()}), /repository-token-request-failed/);
 assert.equal(w.calls.length,3);
 const foreign=Object.assign(new Error('dedicated-testflight-service-auth-unavailable'),{githubRefusal:'repository-token-request-failed'});
 const other=await evaluateApp({...ctx,gh:async()=>{throw foreign}},'demo',app,new Date());
 assert.equal(Object.hasOwn(other,'githubRefusal'),false);
});

for (const selection of ['all','selected',undefined]) test(`installation selection ${selection} does not replace the per-repo proof`, async () => {
 const w=world({install:{repository_selection:selection}});
 assert.deepEqual(await w.github(readRoute),{ok:true});
 assert.deepEqual(JSON.parse(w.calls[2].body),{repositories:['Example'],permissions:{contents:'read',metadata:'read',checks:'read',actions_variables:'read',actions:'read'}});
 assert.equal(w.calls.at(-1).method,'DELETE');
});
for (const [label, change] of [
 ['repository-token-request-failed', {mintFail:403}],
 ['repository-token-request-failed', {mintFail:422}],
 ['repository-token-request-failed', {mintFail:503}],
 ['repository-token-scope-unverified', {mint:{repositories:[{full_name:'Simple-With-Us/Example'},{full_name:'Simple-With-Us/Other'}]}}],
 ['repository-token-scope-unverified', {mint:{repositories:undefined}}],
 ['repository-token-scope-unverified', {mint:{permissions:{contents:'write'}}}],
].map(([label, change], i) => [`${label} fixture ${i + 1}`, change])) test(label, async () => {
 const w=world({...change,install:{repository_selection:'all'}});
 await assert.rejects(() => w.github('repos/Simple-With-Us/Example/actions/workflows/ios-ship.yml/dispatches',{method:'POST'}),e =>
   e.dispatchOutcome==='not-attempted' && serviceGitHubRefusalLabel(e)===label.split(' ')[0]);
 assert.ok(!w.calls.some(c => c.route.startsWith('/repos/')));
 assert.equal(w.calls.some(c => c.route==='/installation/token'),!change.mintFail);
});
test('repository endpoint failure names the request stage and revokes',async()=>{
 const w=world({install:{repository_selection:'all'},dataFail:403});
 await assert.rejects(()=>w.github(readRoute),e=>serviceGitHubRefusalLabel(e)==='repository-request-failed'&&e.status===403);
 assert.equal(w.calls.at(-1).method,'DELETE');
});

for (const [label, change, reachesRepository] of [
 ['repository-token-scope-unverified', {mint:{permissions:{contents:'write'}}}, false],
 ['repository-request-failed', {dataFail:403}, true],
 ['repository-request-failed', {dataFail:404}, true],
]) test(`freshness report keeps ${label} and the failed revocation (${change.dataFail ?? 'scope'})`, async () => {
 const w = world({...change, revokeFail:true});
 const app = {repo:'Example',appleId:'1',platform:'IOS'};
 const ctx = {registry:{owner:fixtureOwner},asc:async()=>({data:[]}),gh:fixtureRead(w.github)};
 const row = await evaluateApp(ctx,'demo',app,new Date());
 assert.equal(row.status,'error');
 assert.equal(row.githubRefusal,label);
 assert.equal(row.githubRevocationFailed,true);
 assert.equal(row.reason,`dedicated-testflight-service-auth-unavailable (${label}; repository-token-revoke-failed)`);
 assert.match(renderTable({apps:[row],summary:{error:1},exitCode:2,generatedAt:new Date().toISOString()}), /repository-token-revoke-failed/);
 assert.equal(w.calls.some(c=>c.route.startsWith('/repos/')),reachesRepository);
 assert.equal(w.calls.at(-1).method,'DELETE');
 assert.ok(!row.reason.includes('fixture'));
 const replayed = Object.assign(new Error('fixture failure'),{githubRevocationFailed:true,revocationFailed:true});
 const other = await evaluateApp({...ctx,gh:async()=>{throw replayed}},'demo',app,new Date());
 assert.equal(Object.hasOwn(other,'githubRevocationFailed'),false);
});

test('cleanup failure prevents treating a GitHub 404 as an ordinary missing optional endpoint',async()=>{
 const failed = world({dataFail:404,revokeFail:true});
 await assert.rejects(()=>failed.github(readRoute),e=>e.status===404 && e.notFound===false && serviceGitHubRefusalLabel(e)==='repository-request-failed');
 const ordinary = world({dataFail:404});
 await assert.rejects(()=>ordinary.github(readRoute),e=>e.status===404 && e.notFound===true);
});

for (const suspended_at of [undefined, false, 0, '', 'not a GitHub timestamp']) {
 test(`malformed ${String(suspended_at)} suspension state stops before mint`,async()=>{
  const w = world({install:{suspended_at}});
  await assert.rejects(()=>w.github(readRoute), e=>serviceGitHubRefusalLabel(e)==='installation-suspension-state-invalid');
  assert.deepEqual(w.calls.map(c=>c.route), ['/app', `/app/installations/${INSTALLATION_ID}`]);
 });
}

test('budget exhausted before token issuance does not call or blame GitHub mint',async()=>{
 let tick = 0;
 const sent = [];
 const github = makeServiceGitHub({key:()=>key,now:()=>tick,budgetMs:100,fetchImpl:async(url)=>{
  const route = new URL(url).pathname; sent.push(route);
  const json = route === '/app' ? {id:APP_ID} : {app_id:APP_ID,account:{login:'Simple-With-Us'},suspended_at:null};
  if (route !== '/app') tick = 101;
  return {status:200,ok:true,json:async()=>json};
 }});
 await assert.rejects(()=>github(readRoute),e=>serviceGitHubRefusalLabel(e)==='service-budget-exhausted');
 assert.deepEqual(sent,['/app',`/app/installations/${INSTALLATION_ID}`]);
});

for (const [name, dataFail, diagnostic] of [
 ['cleanup alone', undefined, 'repository-token-revoke-failed'],
 ['request and cleanup', 403, 'repository-request-failed; repository-token-revoke-failed'],
 ['not found and cleanup', 404, 'repository-request-failed; repository-token-revoke-failed'],
]) test(`narrowed run reports other-app ${name}`, async () => {
 const w = world({dataFail,revokeFail:true});
 const registry = {owner:fixtureOwner,apps:{demo:{skip:true},other:{repo:'Example',ship:{workflow:'ship.yml'}}}};
 const report = await runCheck({apps:['demo'],shipBehind:true,dryRun:true},{
  now:()=>new Date(),readState:()=>({apps:{}}),gh:fixtureRead(w.github),
  ghDispatch:async()=>assert.fail('no dispatch allowed'),
 },registry);
 assert.deepEqual(report.errors,[`other: ${diagnostic}`]);
 assert.equal(report.exitCode,2);
 assert.match(w.calls.at(-2).route,/actions\/workflows\/ship\.yml\/runs$/);
 assert.equal(w.calls.at(-1).method,'DELETE');
});

for (const [change,label] of [
 [{installFail:404},'installation-metadata-unavailable'],
 [{mintFail:404},'repository-token-request-failed'],
]) test(`narrowed overlap identifies setup 404 at ${label}, not at the workflow`, async () => {
 const w=world(change);
 const registry={owner:fixtureOwner,apps:{demo:{skip:true},other:{repo:'Example',ship:{workflow:'ship.yml'}}}};
 const report=await runCheck({apps:['demo'],shipBehind:true,dryRun:true},{now:()=>new Date(),readState:()=>({apps:{}}),gh:fixtureRead(w.github)},registry);
 assert.deepEqual(report.overlapWarnings,[`other: ${label}`]);
 assert.deepEqual(report.errors,[]);
 assert.equal(report.exitCode,0);
 assert.ok(w.calls.every(c=>!c.route.startsWith('/repos/')));
 await assert.rejects(()=>w.github(readRoute),e=>e.notFound===false && e.status===404 && serviceGitHubRefusalLabel(e)===label);
});

test('narrowed workflow 404 is an unproven overlap warning after successful cleanup', async () => {
 const w=world({dataFail:404});
 const registry={owner:fixtureOwner,apps:{demo:{skip:true},other:{repo:'Example',ship:{workflow:'ship.yml'}}}};
 const report=await runCheck({apps:['demo'],shipBehind:true,dryRun:true},{now:()=>new Date(),readState:()=>({apps:{}}),gh:fixtureRead(w.github)},registry);
 assert.deepEqual(report.overlapWarnings,['other: workflow-runs-not-found']);
 assert.deepEqual(report.errors,[]);
 assert.equal(report.exitCode,0);
 assert.equal(w.calls.at(-1).method,'DELETE');
});

for (const [name, change, label, calls] of [
 ['null app', {appResponse:null}, 'app-metadata-invalid', 1],
 ['array app', {appResponse:[]}, 'app-metadata-invalid', 1],
 ['string app ID', {app:{id:String(APP_ID)}}, 'app-metadata-invalid', 1],
 ['null installation', {installationResponse:null}, 'installation-metadata-invalid', 2],
 ['array installation', {installationResponse:[]}, 'installation-metadata-invalid', 2],
 ['non-object account', {install:{account:['fixture-owner']}}, 'installation-metadata-invalid', 2],
 ['non-string account login', {install:{account:{login:true}}}, 'installation-metadata-invalid', 2],
]) test(`malformed GitHub ${name} never mints or dispatches`, async () => {
 const w=world(change);
 await assert.rejects(()=>w.github('repos/Simple-With-Us/Example/actions/workflows/ios-ship.yml/dispatches',{method:'POST'}),e=>
   serviceGitHubRefusalLabel(e)===label && e.dispatchOutcome==='not-attempted' && !e.cause);
 assert.equal(w.calls.length,calls);
 assert.ok(w.calls.every(c=>c.method==='GET'));
});
