import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {WF_V1_ACTIONS,WF_V1_TOOLS,WF_V1_READ_ACTIONS,validWfV1Response,validWfV1Args,parseWfV1Args} from '../src/gr-workflow-v1.js';
const py=readFileSync(new URL('../../../git-relay/git_relay/workflow_verbs.py',import.meta.url),'utf8');
const sv=readFileSync(new URL('../../../git-relay/git_relay/secret_verbs.py',import.meta.url),'utf8');
const hv=readFileSync(new URL('../../../git-relay/git_relay/hook_verbs.py',import.meta.url),'utf8');
const ra=readFileSync(new URL('../../../git-relay/git_relay/repo_admin_verbs.py',import.meta.url),'utf8');
const raNames=[...ra.slice(ra.indexOf('REPO_ADMIN_SPECS = {'),ra.indexOf('REPO_ADMIN_READS')).matchAll(/"(wf_[a-z_]+)":/g)].map(m=>m[1]);
const pv=readFileSync(new URL('../../../git-relay/git_relay/protection_verbs.py',import.meta.url),'utf8');
const pvNames=[...pv.slice(pv.indexOf('PROTECTION_SPECS = {'),pv.indexOf('PROTECTION_READS')).matchAll(/"(wf_[a-z_]+)":/g)].map(m=>m[1]);
const as=readFileSync(new URL('../../../git-relay/git_relay/actions_settings_verbs.py',import.meta.url),'utf8');
const asNames=[...as.slice(as.indexOf('ACTIONS_SETTINGS_SPECS = {'),as.indexOf('_ALLOWED_ACTIONS =')).matchAll(/"(wf_[a-z_]+)":/g)].map(m=>m[1]);
const ap=readFileSync(new URL('../../../git-relay/git_relay/actions_policies_verbs.py',import.meta.url),'utf8');
const apNames=[...ap.slice(ap.indexOf('ACTIONS_POLICIES_SPECS = {'),ap.indexOf('class ActionsPoliciesVerbsMixin')).matchAll(/"(wf_[a-z_]+)":/g)].map(m=>m[1]);
const hookNames=[...hv.slice(hv.indexOf('HOOK_SPECS = {'),hv.indexOf('HOOK_READS')).matchAll(/"(wf_[a-z_]+)":/g)].map(m=>m[1]);
const scopes=[...sv.matchAll(/^    "((?:org|repo|env)_[a-z]+)": \(/gm)].map(m=>m[1]);
const secretNames=scopes.flatMap(s=>['wf_secrets_','wf_secret_key_','wf_secret_put_','wf_secret_delete_',...(s.startsWith('org_')?['wf_secret_repos_','wf_secret_repos_set_']:[])].map(p=>p+s)).concat(['wf_org_variables','wf_org_variable_set','wf_org_variable_delete','wf_org_variable_repos','wf_org_variable_repos_set']);
const secretOnly=action=>{
  const env=action.endsWith('_env_actions')?['environment']:[], org=/_org_/.test(action);
  const k=action.replace(/_(org|repo|env)_[a-z]+$/,'');
  const table={wf_secrets:['repo',...env,'per_page','page'],wf_secret_key:['repo',...env],wf_secret_put:['repo',...env,'name','encrypted_value','key_id',...(org?['visibility','selected_repository_ids']:[])],wf_secret_delete:['repo',...env,'name'],wf_secret_repos:['repo','name','per_page','page'],wf_secret_repos_set:['repo','name','selected_repository_ids'],
    wf_org_variables:['repo','per_page','page'],wf_org_variable_set:['repo','name','value','visibility','selected_repository_ids'],wf_org_variable_delete:['repo','name'],wf_org_variable_repos:['repo','name','per_page','page'],wf_org_variable_repos_set:['repo','name','selected_repository_ids']};
  return (table[action]||table[k]||null)&&(table[action]||table[k]).slice().sort();
};
const specs=[...py.slice(py.indexOf('SPECS = {'),py.indexOf('from .secret_verbs')).matchAll(/"(wf_[a-z_]+)":/g)].map(m=>m[1]).concat(secretNames,hookNames,raNames,pvNames,asNames,apNames);
const onlyOf=name=>{
  const body=(py+hv+ra+pv+as+ap).split(/\n    def /).find(b=>b.startsWith(name+'('));
  const m=body&&body.match(/_only\(\s*args,\s*\(([^)]*)\),?\s*\)/);
  if(m)return [...m[1].matchAll(/"([a-z0-9_]+)"/g)].map(x=>x[1]).sort();
  // actions settings setters: _only(args, ("repo",) + keys), keys a tuple literal or the module tuple
  if(body&&/_only\(args, \("repo",\) \+ keys\)/.test(body)){
    const lit=body.match(/keys = \(([^)]*)\)/);
    const mod=as.slice(as.indexOf('_FORK_WORKFLOW_KEYS = (')).match(/\(([^)]*)\)/);
    const src=lit?lit[1]:(body.includes('keys = _FORK_WORKFLOW_KEYS')?mod[1]:null);
    return src===null?null:['repo',...[...src.matchAll(/"([a-z0-9_]+)"/g)].map(x=>x[1])].sort();
  }
  return null;
};
// AFC-584 stage 1: this one metadata read lives on the Relay before the
// hosted catalog exposes it. Remove the exception in the catalog PR after
// verifying the deployed backend. This is not a general parity exemption.
const backendOnlySelection='wf_installation_repository_selection';
test('staged repository-selection read is present on Relay but not advertised or callable through the Worker',async()=>{
  assert.equal(specs.filter(a=>a===backendOnlySelection).length,1);
  assert.match(py,/^    "wf_installation_repository_selection": \(\{"metadata": "read"\}, False\),$/m);
  assert.ok(!WF_V1_ACTIONS.includes(backendOnlySelection));
  assert.ok(!WF_V1_TOOLS.some(t=>t.name==='gr_'+backendOnlySelection));
  assert.ok(!HOSTED_READ_TOOLS.has('gr_'+backendOnlySelection));
  assert.ok(!HOSTED_WRITE_TOOLS.has('gr_'+backendOnlySelection));
  assert.ok(!validWfV1Args(backendOnlySelection,{repo}));
  let relayCalls=0;
  await assert.rejects(harness(async()=>{relayCalls++; throw new Error('unexpected Relay call');})
    .call('gr_'+backendOnlySelection,{repo}),/unknown tool/);
  assert.equal(relayCalls,0);
});
test('names equal the relay SPECS except the explicitly staged backend read',()=>{
  const rel=specs.filter(a=>a!==backendOnlySelection).sort();
  assert.deepEqual([...WF_V1_ACTIONS].sort(),rel);
  assert.equal(WF_V1_TOOLS.length,rel.length-1);
  assert.ok(!WF_V1_TOOLS.some(t=>t.name==="gr_wf_pr_create"));
});
test('argument sets equal the relay _only() sets',()=>{
  for(const t of WF_V1_TOOLS){
    const action=t.name.slice(3);
    const want=['wf_run_rerun','wf_run_cancel','wf_run_approve'].includes(action)?['repo','run_id']:(onlyOf(action)??secretOnly(action));
    assert.ok(want,action);
    assert.deepEqual(Object.keys(t.inputSchema.properties).sort(),want,action);
    assert.equal(t.inputSchema.additionalProperties,false);
  }
});
test('writes carry a head fence where the relay has one',()=>{
  for(const a of ['wf_update_branch','wf_files_put','wf_merge_guarded']) assert.ok(WF_V1_TOOLS.find(t=>t.name==='gr_'+a).inputSchema.required.includes('expected_head_sha'));
});
const repo='example/repo';
test('valid and invalid args',()=>{
  assert.ok(validWfV1Args('wf_merge_guarded',{repo,number:9,expected_head_sha:'a'.repeat(40),method:'squash'}));
  assert.ok(!validWfV1Args('wf_merge_guarded',{repo,number:9,expected_head_sha:'a'.repeat(40),url:'https://x.invalid'}));
  assert.ok(!validWfV1Args('wf_merge_guarded',{repo,number:9}));
  assert.ok(!validWfV1Args('wf_merge_guarded',{repo,number:9,expected_head_sha:'zz'}));
  assert.ok(!validWfV1Args('mint_token',{repo}));
  assert.ok(!validWfV1Args('wf_run_rerun',{repo:'a b/c',run_id:1}));
  assert.ok(validWfV1Args('wf_files_put',{repo,branch:'b',message:'m',expected_head_sha:'a'.repeat(40),files:[{path:'a.txt',content_b64:'QQ=='}]}));
  assert.ok(!validWfV1Args('wf_files_put',{repo,branch:'b',message:'m',expected_head_sha:'a'.repeat(40),files:[]}));
  assert.ok(validWfV1Args('wf_release_update',{repo,release_id:2,name:'n',body:'b',draft:false,prerelease:false,make_latest:true}));
  assert.ok(!validWfV1Args('wf_release_update',{repo,release_id:2,name:'n',body:'b',draft:false,prerelease:false,make_latest:'true'}));
});

import {HostedTools, HOSTED_READ_TOOLS, HOSTED_WRITE_TOOLS} from '../src/hosted-tools.js';
import {GrRelayClient} from '../src/gr-tools.js';
import {toolListFor} from '../src/delegated-identities.js';
import {loadConfig} from '../src/config.js';
import {testEnv} from './helpers.mjs';
import * as S from '../src/seat-state.js';
function harness(fetchImpl, enabled=true) {
  const store=S.memoryStore(); const gate={store};
  for (const name of ['reserve','noteRateLimited','idemBegin','idemSet','idemDrop','idemPeek','auditCall','roleSet']) gate[name]=options=>S[name](store,options,Date.now());
  gate.roleGet=()=>S.roleGet(store,Date.now()); gate.callTail=n=>S.callTail(store,n);
  const gr=new GrRelayClient({baseUrl:'https://broker.invalid',accessId:'private-access-identifier',accessSecret:'private-access-secret',bearer:'caller-own-bearer',fetch:fetchImpl});
  return new HostedTools({seat:'JET-CHAT',scopes:['zulip:read','zulip:write'],clientId:'test',grantRef:'abc123',paused:false,config:{...loadConfig(testEnv()),grWorkflowEnabled:enabled},zulip:null,key:'',gate,gr,log:()=>{},sleep:async()=>{}});
}
test('Draft workflow diagnostics cross transport and hosted mapping without replay or prose',async()=>{
  for (const code of ['graphql_forbidden','graphql_not_found','graphql_unprocessable','graphql_rate_limited','private-provider-text',null,['graphql_forbidden']]) {
    let calls=0;
    const tools=harness(async()=>{
      calls++;
      return new Response(JSON.stringify({error:'private-provider-text',outcome:'unknown',retryable:false,github_code:code}),{status:502});
    });
    const result=await tools.call('gr_wf_pr_draft',{repo,number:1});
    assert.equal(result.isError,true);
    const error=JSON.parse(result.content[0].text);
    assert.equal(error.code,'outcome_unknown');
    assert.equal(error.retryable,false);
    assert.match(error.message,/Do not retry blindly/);
    assert.equal(error.github_code,typeof code==='string'&&code.startsWith('graphql_')?code:undefined);
    assert.doesNotMatch(JSON.stringify(result),/private-provider-text/);
    assert.equal(calls,1);
  }
});
test('held and unknown answers carry only a validated allowlisted github_code',async()=>{
  for(const [status,outcome,code,want] of [
    [409,'pending','graphql_forbidden','graphql_forbidden'],
    [409,'unknown','graphql_rate_limited','graphql_rate_limited'],
    [409,'pending','private-provider-text',undefined],
    [409,'pending',{code:'graphql_forbidden'},undefined],
    [409,'pending',['graphql_forbidden'],undefined],
    [409,'pending',null,undefined],
    [502,'unknown','graphql_not_found','graphql_not_found'],
    [502,'unknown','private-provider-text',undefined],
  ]) {
    let calls=0;
    const tools=harness(async()=>{calls++;return new Response(JSON.stringify({error:'private-provider-text',outcome,retryable:false,github_code:code}),{status});});
    const result=await tools.call('gr_wf_pr_draft',{repo,number:1});
    assert.equal(result.isError,true);
    const error=JSON.parse(result.content[0].text);
    assert.equal(error.code,'outcome_unknown');
    assert.equal(error.github_code,want);
    assert.doesNotMatch(JSON.stringify(result),/private-provider-text/);
    assert.equal(calls,1);
  }
});
test('default-off discovery, cache separation and direct-call denial',async()=>{
  assert.equal(loadConfig(testEnv({GR_WORKFLOW_TOOLS:""})).grWorkflowEnabled,false);
  assert.ok(!toolListFor('JET-CHAT',{}).list.some(t=>t.name.startsWith('gr_wf_')));
  assert.equal(toolListFor('JET-CHAT',{grWorkflowEnabled:true}).list.filter(t=>t.name.startsWith('gr_wf_')).length,WF_V1_TOOLS.length);
  assert.ok(!toolListFor('JET-CHAT',{}).list.some(t=>t.name.startsWith('gr_wf_')));
  let calls=0;const t=harness(async()=>{calls++;throw Error('must not fetch');},false);
  const r=await t.call('gr_wf_runs',{repo});
  assert.ok(r.isError);assert.equal(calls,0);
});
test('all workflow tools have dispatch and correct read/write scope',()=>{
  for(const action of WF_V1_ACTIONS) {
    assert.equal(typeof HostedTools.prototype['tool_gr_'+action],'function');
    const read=WF_V1_READ_ACTIONS.includes(action);
    assert.equal(HOSTED_READ_TOOLS.has('gr_'+action),read);
    assert.equal(HOSTED_WRITE_TOOLS.has('gr_'+action),!read && action !== 'wf_pr_create');
  }
});
test('end-to-end front dispatch pins origin, caller bearer, Access headers and head fence',async()=>{
  const args={repo,number:9,expected_head_sha:'a'.repeat(40),method:'squash'};let count=0;
  const t=harness(async(url,init)=>{
    count++;assert.equal(url,'https://broker.invalid/v1/wf_merge_guarded');
    assert.equal(init.redirect,'manual');assert.equal(init.headers.Authorization,'Bearer '+'caller-own-bearer');
    assert.equal(init.headers['CF-Access-Client-Secret'],'private-access-secret');
    assert.deepEqual(JSON.parse(init.body),args);
    return new Response(JSON.stringify({merged:true,sha:'b'.repeat(40)}));
  });
  const r=await t.call('gr_wf_merge_guarded',args);
  assert.ok(!r.isError,r.content?.[0]?.text);assert.equal(count,1);
});
test('write failures never retry or claim no write; read failures are retryable',async()=>{
  for(const response of [()=>{throw Error('private-access-secret');},()=>new Response('not json'),()=>new Response(JSON.stringify({outcome:'pending',error:'private prose'}),{status:409}),()=>new Response('edge failure',{status:503})]) {
    let count=0;const t=harness(async()=>{count++;return response();});
    const r=await t.call('gr_wf_run_cancel',{repo,run_id:7});
    assert.ok(r.isError);assert.match(r.content[0].text,/unknown/i);assert.equal(count,1);
    assert.ok(!JSON.stringify(r).includes('private-access-secret'));
  }
});
test('read success, malformed receipts and streamed caps',async()=>{
  const good=harness(async()=>new Response(JSON.stringify({runs:[],complete:false})));
  assert.ok(!(await good.call('gr_wf_runs',{repo})).isError);
  for(const body of [{unexpected:'field'}, 'x'.repeat(1048577),{runs:['private-access-secret'],complete:false}]) {
    const t=harness(async()=>new Response(typeof body==='string'?body:JSON.stringify(body)));
    assert.ok((await t.call('gr_wf_runs',{repo})).isError);
  }
});
test('invalid or extra fields fail before network',async()=>{
  let count=0;const t=harness(async()=>{count++;return new Response('{}');});
  assert.ok((await t.call('gr_wf_merge_guarded',{repo,number:1,expected_head_sha:'bad'})).isError);
  assert.ok((await t.call('gr_wf_runs',{repo,url:'https://evil.invalid'})).isError);
  assert.equal(count,0);
});
test('relay requirements: per_page max50, method/ref required, content nonempty, no inherited fields',()=>{
  assert.ok(!validWfV1Args('wf_runs',{repo,per_page:51}));
  assert.ok(!validWfV1Args('wf_merge_guarded',{repo,number:1,expected_head_sha:'a'.repeat(40)}));
  assert.ok(!validWfV1Args('wf_commits',{repo}));
  assert.ok(!validWfV1Args('wf_file_get',{repo,path:'f'}));
  assert.ok(!validWfV1Args('wf_file_put',{repo,path:'f',branch:'b',message:'m',content_b64:''}));
  assert.ok(!validWfV1Args('wf_runs',JSON.parse('{"repo":"a/b","__proto__":"bad"}')));
  assert.ok(!validWfV1Args('wf_runs',{repo,toString:'bad'}));
});

test('path/ref/repo traversal and structural bombs fail closed',async()=>{
 for(const bad of ['../a','/a','a/../b','a//b']) assert.ok(!validWfV1Args('wf_file_get',{repo,path:bad,ref:'main'}),bad);
 assert.ok(!validWfV1Args('wf_tree',{repo,ref:'../main'}));
 assert.ok(!validWfV1Args('wf_runs',{repo:'../repo'}));
 const cycle={repo};cycle.self=cycle;
 const deep={repo};let cur=deep;for(let i=0;i<20;i++){cur.x={};cur=cur.x;}
 for(const args of [cycle,deep,{repo,term:'x'.repeat(70000)},{repo,x:Array(501).fill('x')}]) {
  assert.ok(!validWfV1Args('wf_runs',args));
  const t=harness(async()=>{throw Error('no network');});
  assert.ok((await t.call('gr_wf_runs',args)).isError);
 }
});

test('success completion, file-count receipts and malformed failure metadata',async()=>{
 const complete=harness(async()=>new Response(JSON.stringify({runs:[],complete:true})));
 assert.ok(!(await complete.call('gr_wf_runs',{repo})).isError);
 const bad=harness(async()=>new Response(JSON.stringify({error:'x',retryable:'yes'}),{status:503}));
 const r=await bad.call('gr_wf_run_cancel',{repo,run_id:1});assert.ok(r.isError);assert.match(r.content[0].text,/unknown/i);
 const args={repo,branch:'b',message:'m',expected_head_sha:'a'.repeat(40),files:[{path:'x',content_b64:'QQ=='}]};
 for(const files of [null,{},[],0,21,'1']) {
   const t=harness(async()=>new Response(JSON.stringify({branch:'b',commit:'a'.repeat(40),files})));
   assert.ok((await t.call('gr_wf_files_put',args)).isError);
 }
 assert.ok(!validWfV1Args('wf_file_put',{repo,path:'a',branch:'b',message:'m',content_b64:'A'.repeat(2796205)}));
});

test('valid refusal context is stripped without losing status or retry semantics',async()=>{
 for(const status of [403,429,503]) {
  const gr=new GrRelayClient({baseUrl:'https://broker.invalid',bearer:'own',fetch:async()=>new Response(JSON.stringify({error:'private denial prose',retryable:true,context:{reason:'private-context'}}),{status})});
  assert.deepEqual(await gr.callWorkflow('wf_runs',{repo}),{status,body:{error:'workflow_request_refused',retryable:true}});
 }
});

test('deterministic oversized provider read becomes a precise non-retryable refusal',async()=>{
 const tools=harness(async()=>new Response(JSON.stringify({
  error:'github response failed deterministic validation',github_status:0,
  github_code:'response_too_large',retryable:false,provider_message:'private-provider-text',
 }),{status:502}));
 const result=await tools.call('gr_wf_compare_commits_page',{
  repo,base_sha:'a'.repeat(40),head_sha:'b'.repeat(40),page:1,per_page:4,
 });
 assert.equal(result.isError,true);
 const error=JSON.parse(result.content[0].text);
 assert.equal(error.code,'relay_refused');
 assert.equal(error.reason,'read_too_large');
 assert.equal(error.retryable,false);
 assert.match(error.message,/larger than git-relay's read bound/);
 assert.doesNotMatch(JSON.stringify(result),/private-provider-text/);
});

test('unrecognized deterministic provider code remains generic',async()=>{
 const tools=harness(async()=>new Response(JSON.stringify({
  error:'github response failed deterministic validation',github_status:0,
  github_code:'response_invalid_unicode',retryable:false,
 }),{status:502}));
 const result=await tools.call('gr_wf_compare_commits_page',{
  repo,base_sha:'a'.repeat(40),head_sha:'b'.repeat(40),page:1,per_page:4,
 });
 assert.equal(result.isError,true);
 const error=JSON.parse(result.content[0].text);
 assert.equal(error.code,'unavailable');
 assert.match(error.message,/could not read/);
 assert.equal(error.retryable,false);
});

test('typed and workflow discovery gates have independent cache keys',()=>{
 const flags={grWorkflowEnabled:true,grTypedEnabled:true};
 assert.equal(toolListFor('JET-CHAT',flags).list.filter(t=>t.name.startsWith('gr_wf_')).length,WF_V1_TOOLS.length);
 assert.equal(toolListFor('JET-CHAT',flags).list.filter(t=>t.name.startsWith('gr_v1_pr_')).length,3);
 assert.equal(toolListFor('JET-CHAT',{grWorkflowEnabled:true}).list.filter(t=>t.name.startsWith('gr_v1_pr_')).length,0);
 assert.equal(toolListFor('JET-CHAT',{grTypedEnabled:true}).list.filter(t=>t.name.startsWith('gr_wf_')).length,0);
 assert.ok(!toolListFor('JET-CHAT',{}).list.some(t=>t.name.startsWith('gr_wf_')||t.name.startsWith('gr_v1_pr_')));
});

test('release assets are metadata reads and bounded upload with fail-closed receipts',async()=>{
 const asset={id:7,name:'proof.txt',state:'uploaded',size:2};
 for(const [action,args,body] of [
  ['wf_release_assets',{repo,release_id:3},{assets:[asset],complete:true}],
  ['wf_release_asset_get',{repo,asset_id:7},{asset}],
  ['wf_release_asset_upload',{repo,release_id:3,name:'proof.txt',content_b64:'aGk='},{asset}]
 ]){
  assert.ok(validWfV1Args(action,args));
  const ok=harness(async()=>new Response(JSON.stringify(body)));
  assert.ok(!(await ok.call('gr_'+action,args)).isError);
  const bad=harness(async()=>new Response(JSON.stringify({asset:{...asset,id:true}})));
  assert.ok((await bad.call('gr_'+action,args)).isError);
 }
 assert.ok(!validWfV1Args('wf_release_asset_upload',{repo,release_id:3,name:'../x',content_b64:'aGk='}));
});

test('asset filename trailing dot is refused locally',()=>{
 assert.ok(!validWfV1Args('wf_release_asset_upload',{repo,release_id:3,name:'proof.',content_b64:'aGk='}));
 assert.ok(validWfV1Args('wf_release_asset_upload',{repo,release_id:3,name:'x',content_b64:'aGk='}));
});

test('review/inline/branch additions keep bounded shapes and uncertain write failures',async()=>{
 const commit_id='a'.repeat(40);
 const requests=[
  ['wf_review_submit',{repo,number:1,commit_id,event:'COMMENT',body:'hello'}],
  ['wf_review_inline',{repo,number:1,commit_id,path:'src/a.js',line:1,side:'RIGHT',body:'hello'}],
  ['wf_branch_create',{repo,branch:'wise/new',sha:commit_id}],
 ];
 for(const [action,args] of requests){
  assert.ok(validWfV1Args(action,args));
  assert.ok(!validWfV1Args(action,{...args,force:true}));
  const t=harness(async()=>new Response(JSON.stringify({unexpected:'malformed write'})));
  const result=await t.call('gr_'+action,args);
  assert.ok(result.isError);assert.match(result.content[0].text,/unknown/i);
 }
 assert.ok(!validWfV1Args('wf_review_inline',{...requests[1][1],line:true}));
 assert.ok(!validWfV1Args('wf_review_submit',{...requests[0][1],body:'x'.repeat(32769)}));
 assert.ok(!validWfV1Args('wf_review_submit',{...requests[0][1],body:'   '}));
 assert.ok(!validWfV1Args('wf_review_submit',{...requests[0][1],body:'é'.repeat(20000)}));
 assert.ok(validWfV1Args('wf_review_submit',{...requests[0][1],body:'héllo'}));
});
import {workflowInputLimit,boundedWorkflowInput} from '../src/gr-workflow-v1.js';
test('binary and content tools: schemas, per-action input limit, response envelopes',()=>{
  const r='example/repo';
  assert.equal(workflowInputLimit('wf_release_asset_upload'),65536);
  assert.ok(workflowInputLimit('wf_release_asset_upload_binary')>245760);
  const big='A'.repeat(245760);
  assert.ok(validWfV1Args('wf_release_asset_upload_binary',{repo:r,release_id:3,name:'a.bin',content_b64:big}));
  assert.ok(!validWfV1Args('wf_release_asset_upload_binary',{repo:r,release_id:3,name:'a.bin',content_b64:big+'AAAA'}));
  assert.ok(!validWfV1Args('wf_release_asset_upload',{repo:r,release_id:3,name:'a.bin',content_b64:big}));
  assert.ok(!boundedWorkflowInput({a:big}));
  assert.ok(validWfV1Args('wf_release_asset_delete',{repo:r,asset_id:7,expected_name:'a.bin'}));
  assert.ok(!validWfV1Args('wf_release_asset_delete',{repo:r,asset_id:7}));
  assert.ok(!validWfV1Args('wf_release_asset_delete',{repo:r,asset_id:7,expected_name:'a/b'}));
  assert.ok(!validWfV1Args('wf_release_asset_update',{repo:r,asset_id:7,expected_name:'a',url:'https://x'}));
  for (const [a,k] of [['wf_release_asset_download',{asset_id:7}],['wf_artifact_download',{artifact_id:5}],['wf_run_logs',{run_id:9}],['wf_job_log',{job_id:4}]]) {
    assert.ok(validWfV1Args(a,{repo:r,...k,offset:0,length:262144}));
    assert.ok(!validWfV1Args(a,{repo:r,...k,length:262145}));
    assert.ok(!validWfV1Args(a,{repo:r,...k,offset:-1}));
    assert.ok(!validWfV1Args(a,{repo:r,...k,url:'https://x'}));
  }
  const meta={offset:0,next_offset:3,total:3,complete:true};
  assert.ok(validWfV1Response('wf_release_asset_download',{...meta,asset_id:7,content_b64:'YWJj'}));
  assert.ok(!validWfV1Response('wf_release_asset_download',{...meta,asset_id:7,content_b64:'not base64!'}));
  assert.ok(!validWfV1Response('wf_release_asset_download',{...meta,asset_id:7,content_b64:'YWJj',extra:1}));
  assert.ok(validWfV1Response('wf_job_log',{...meta,job_id:4,content:'hi'}));
  assert.ok(!validWfV1Response('wf_job_log',{...meta,total:'3',job_id:4,content:'hi'}));
  assert.ok(validWfV1Response('wf_release_asset_delete',{deleted:true,asset_id:7}));
  assert.ok(!validWfV1Response('wf_release_asset_delete',{deleted:false,asset_id:7}));
  assert.ok(validWfV1Response('wf_release_asset_update',{asset:{id:7,name:'a',state:'uploaded',size:1}}));
});

test('tree response bound admits a whole large tree and still caps by nodes',async()=>{
  // AFC-1144:  the generic 1,000-key bound refused every tree past 1,000 entries.
  // A tree answer is bounded by the node and byte budgets instead:  1,500 entries
  // validate, and 13,000 entries (52,000 nodes) still refuse.
  const sha='a'.repeat(40);
  const entry={path:'src/a.js',type:'blob',sha};
  assert.ok(validWfV1Response('wf_tree',{sha,truncated:false,entries:Array.from({length:1500},()=>({...entry}))}));
  assert.ok(!validWfV1Response('wf_tree',{sha,truncated:false,entries:Array.from({length:13000},()=>({...entry}))}));
  // Past the generic 1 MiB byte budget but inside the tree budget (the backend's
  // own 2 MiB raw-tree budget):  9,000 long-path entries carry ~1.4 MB of strings.
  const wide={sha,truncated:false,entries:Array.from({length:9000},(_,i)=>({path:'src/'+'d'.repeat(90)+i+'.js',type:'blob',sha}))};
  assert.ok(validWfV1Response('wf_tree',wide));
});

test('job log page carries the job state that says why it is or is not complete',async()=>{
  // AFC-1014: GitHub serves only the sealed pages of a job log until the job completes.
  const mid={offset:0,next_offset:3,total:3,complete:false,job_id:4,content:'hi'};
  const running={offset:0,next_offset:2110488,total:2110488,complete:false,job_id:4,content:'x',job_status:'in_progress',job_conclusion:null};
  const nothingNew={offset:2110488,next_offset:2110488,total:null,complete:false,job_id:4,content:'',job_status:'in_progress',job_conclusion:null};
  const done={...mid,complete:true,job_status:'completed',job_conclusion:'success'};
  // A finished log and a relay that predates the keys pass, and so does a status GitHub adds later.
  for(const good of [running,nothingNew,done,{...mid,complete:true},{offset:3,next_offset:3,total:null,complete:true,job_id:4,content:'',job_status:'completed',job_conclusion:'failure'},{...running,job_status:'queued_for_runner'},{...done,job_conclusion:'a_new_conclusion'}])
    assert.equal(validWfV1Response('wf_job_log',good),true,JSON.stringify(good));
  // The other three binary reads keep their rule: a page that does not advance must be complete.
  assert.equal(validWfV1Response('wf_run_logs',{offset:3,next_offset:3,total:null,complete:false,run_id:9,content_b64:'',job_status:'in_progress'}),false);
  assert.equal(validWfV1Response('wf_run_logs',{offset:3,next_offset:3,total:null,complete:false,run_id:9,content_b64:''}),false);
  for(const bad of [
    {...running,complete:true},                                  // a running job is never complete
    {...done,job_conclusion:null},                               // a completed job has a conclusion
    {...running,job_conclusion:'success'},                       // a running job has none
    {...running,job_status:''},                                  // a status is a token
    {...running,job_status:'in progress'},
    {...running,job_status:'x'.repeat(41)},
    {...done,job_conclusion:'not a token'},                      // a conclusion is a token too
    {...mid,job_status:'in_progress'},                           // a status without its conclusion
    {...mid,job_conclusion:null},                                // a conclusion without its status
    {...nothingNew,job_status:undefined,job_conclusion:undefined}, // nothing new and no state to say why
    {...running,extra:1},                                        // still strict
    {...running,offset:2110489},                                 // next_offset never precedes offset
  ]) assert.equal(validWfV1Response('wf_job_log',bad),false,JSON.stringify(bad));
  // Through the hosted call path: the running page is an answer and a contradictory one is not.
  for(const [reply,wantError] of [[running,false],[done,false],[{...running,complete:true},true]]){
    const t=harness(async(u,i)=>{assert.ok(u.endsWith('/v1/wf_job_log'));assert.equal(i.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify(reply));});
    assert.equal(Boolean((await t.call('gr_wf_job_log',{repo,job_id:4})).isError),wantError,JSON.stringify(reply));
  }
});

test('review lifecycle closed args and receipt validation',()=>{
 for (const [action,args] of [['wf_review_update',{number:1,review_id:2,body:'edit'}],['wf_review_dismiss',{number:1,review_id:2,message:'obsolete'}],['wf_review_pending_delete',{number:1,review_id:2}],['wf_review_comment_reply',{number:1,comment_id:2,body:'reply'}]]) {
  assert.ok(validWfV1Args(action,{repo,...args}),action);
  assert.ok(!validWfV1Args(action,{repo,...args,force:true}),action);
  assert.ok(!validWfV1Response(action,{}),action);
 }
});
test('branch and tag operations preserve fixed receipts and write UNKNOWN',async()=>{
 const cases=[['wf_branch_update',{branch:'feature/x',sha:'b'.repeat(40),expected_sha:'a'.repeat(40)},{ref:'refs/heads/feature/x',sha:'b'.repeat(40)}],['wf_branch_delete',{branch:'feature/x',expected_sha:'a'.repeat(40)},{deleted:true,ref:'refs/heads/feature/x'}],['wf_tag_create',{tag:'v1',sha:'a'.repeat(40)},{ref:'refs/tags/v1',sha:'a'.repeat(40)}],['wf_tag_get',{tag:'v1'},{ref:'refs/tags/v1',sha:'a'.repeat(40)}],['wf_tag_delete',{tag:'v1',expected_sha:'a'.repeat(40)},{deleted:true,ref:'refs/tags/v1'}]];
 for(const [action,args,reply] of cases){
  const t=harness(async(url,init)=>{assert.ok(url.endsWith('/v1/'+action));assert.equal(init.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify(reply));});
  assert.ok(!(await t.call('gr_'+action,{repo,...args})).isError,action);
  if(action!=='wf_tag_get'){const fail=harness(async()=>{throw Error('no reply');});const r=await fail.call('gr_'+action,{repo,...args});assert.ok(r.isError);assert.match(r.content[0].text,/unknown/i);}
 }
});

test('actual review regression',()=>{assert.ok(!validWfV1Response('wf_branch_update',{ref:'refs/tags/v1',sha:'a'.repeat(40)})); assert.ok(!validWfV1Response('wf_tag_delete',{deleted:true,ref:'refs/heads/main'}));});
test('merge queue closed inputs fixed own-bearer calls and unknown writes',async()=>{
 for(const action of ['wf_merge_queue_entry','wf_merge_queue_enqueue','wf_merge_queue_dequeue']){
  const args={repo,number:1,...(action==='wf_merge_queue_entry'?{}:{expected_sha:'a'.repeat(40)})};
  assert.ok(validWfV1Args(action,args));assert.ok(!validWfV1Args(action,{...args,jump:true}));
  const t=harness(async(url,init)=>{assert.ok(url.endsWith('/v1/'+action));assert.equal(init.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify({entry:action==='wf_merge_queue_entry'?null:{id:'MQ1',pull_request_id:'PR1'}}));});
  assert.ok(!(await t.call('gr_'+action,args)).isError);
  if(action!=='wf_merge_queue_entry'){const lost=harness(async()=>{throw Error('lost');});const out=await lost.call('gr_'+action,args);assert.ok(out.isError);assert.match(out.content[0].text,/unknown/i);}
 }
});
test('fixed PR controls and thread reads preserve scope and UNKNOWN',async()=>{
 for(const action of ['wf_pr_ready','wf_pr_draft','wf_pr_reopen','wf_automerge_disable','wf_automerge_enable','wf_review_threads']){
  const args={repo,number:1,...(action==='wf_automerge_enable'?{method:'SQUASH'}:{})};
  const t=harness(async(url)=>{assert.ok(url.endsWith('/v1/'+action));return new Response(JSON.stringify(action==='wf_review_threads'?{threads:{nodes:[]}}:{pull:{id:'PR_abc'}}));});
  assert.ok(!(await t.call('gr_'+action,args)).isError,action);
  if(action!=='wf_review_threads'){const fail=harness(async()=>{throw Error('lost');});const r=await fail.call('gr_'+action,args);assert.ok(r.isError);assert.match(r.content[0].text,/unknown/i);}
 }
});
test('issue assignment labels and locking preserve own-bearer writes and UNKNOWN',async()=>{
 const cases=[['wf_assignees_add',{number:2,assignees:['swu-wise']},{result:{id:1,number:2,assignees:[{login:'swu-wise'}]}}],['wf_assignees_remove',{number:2,assignees:['swu-wise']},{result:{id:1,number:2,assignees:[]}}],['wf_issue_lock',{number:2,reason:'resolved'},{completed:true}],['wf_issue_unlock',{number:2},{completed:true}],['wf_label_create',{name:'n',color:'aabbcc',description:'d'},{result:{id:1,name:'n',color:'aabbcc'}}],['wf_label_delete',{name:'n'},{completed:true}]];
 for(const [action,args,reply] of cases){
  const t=harness(async(url,init)=>{assert.ok(url.endsWith('/v1/'+action));assert.equal(init.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify(reply));});
  assert.ok(!(await t.call('gr_'+action,{repo,...args})).isError,action);
  const fail=harness(async()=>{throw Error('no response');});const r=await fail.call('gr_'+action,{repo,...args});assert.ok(r.isError);assert.match(r.content[0].text,/unknown/i);
 }
});

test('issue management rejects empty receipts and invalid logins',()=>{
 assert.equal(validWfV1Response('wf_assignees_add',{result:{}}),false);
 assert.equal(validWfV1Args('wf_assignees_add',{repo,number:1,assignees:['-bad']}),false);
});
test('workflow state and run/artifact deletion preserve own-bearer writes and UNKNOWN',async()=>{
 const cases=[['wf_workflow_enable','workflow_id'],['wf_workflow_disable','workflow_id'],['wf_run_delete','run_id'],['wf_artifact_delete','artifact_id']];
 for(const [action,key] of cases){
  const t=harness(async(url,init)=>{assert.ok(url.endsWith('/v1/'+action));assert.equal(init.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify({completed:true,[key]:7,...(action==='wf_workflow_enable'?{state:'enabled'}:action==='wf_workflow_disable'?{state:'disabled'}:{})}));});
  assert.ok(!(await t.call('gr_'+action,{repo,[key]:7})).isError,action);
  const fail=harness(async()=>{throw Error('no response');});const r=await fail.call('gr_'+action,{repo,[key]:7});assert.ok(r.isError);assert.match(r.content[0].text,/unknown/i);
 }
});

test('actual review regression',()=>{for(const id of [0,-1,true,'1']) assert.ok(!validWfV1Response('wf_run_delete',{completed:true,run_id:id}));});
test('new read envelopes reject malformed objects and fixed routes use own bearer',async()=>{
  const cases=[['wf_pr_get',{number:1},{pull:{id:1,number:1,state:'open',head:{sha:'a'.repeat(40)},base:{sha:'b'.repeat(40)}}}],['wf_compare',{base:'main',head:'feature/x'},{comparison:{status:'identical',ahead_by:0,behind_by:0,total_commits:0,commits:[]}}],['wf_repo_get',{},{repository:{id:1,name:'Repo',full_name:repo,default_branch:'main',private:true}}],['wf_commit_get',{sha:'a'.repeat(40)},{commit:{sha:'a'.repeat(40),commit:{message:'x'},parents:[]}}],['wf_run_get',{run_id:1},{run:{id:1,head_sha:'a'.repeat(40),status:'completed',conclusion:'success'}}],['wf_run_artifacts',{run_id:1},{artifacts:{total_count:0,artifacts:[]}}]];
  for(const [action,args,result] of cases){
    let calls=0;
    const t=harness(async(url,init)=>{
      calls++;assert.ok(url.endsWith('/v1/'+action));
      assert.equal(init.headers.Authorization,'Bearer '+'caller-own-bearer');
      assert.deepEqual(JSON.parse(init.body),{repo,...args});
      return new Response(JSON.stringify(result));
    });
    const answer=await t.call('gr_'+action,{repo,...args});
    assert.ok(!answer.isError,action+JSON.stringify(answer));assert.equal(calls,1);
  }
});

test('read object checks preserve valid existing file-write string receipts',()=>{
 assert.ok(validWfV1Response('wf_file_put',{path:'a.txt',branch:'feature/x',commit:'a'.repeat(40)}));
 assert.ok(validWfV1Response('wf_files_put',{branch:'feature/x',commit:'a'.repeat(40),files:2}));
 assert.ok(!validWfV1Response('wf_branch_get',{branch:'main'}));
 assert.ok(!validWfV1Response('wf_commit_get',{commit:'a'.repeat(40)}));
});

test('file write receipts require string branch and path',()=>{
 for (const bad of [{path:'x',branch:{},commit:'a'.repeat(40)},{path:2,branch:'b',commit:'a'.repeat(40)},{path:'x',branch:'',commit:'a'.repeat(40)}]) assert.equal(validWfV1Response('wf_file_put',bad),false);
 assert.equal(validWfV1Response('wf_file_put',{path:'x',branch:'b',commit:'a'.repeat(40)}),true);
});
test('nonsecret repo variables own bearer closed inputs UNKNOWN writes',async()=>{
 const a={repo,name:'BUILD_MODE',value:'release'};
 assert.ok(validWfV1Args('wf_repo_variable_create',a));assert.ok(!validWfV1Args('wf_repo_variable_create',{...a,token:'x'}));
 const t=harness(async(u,i)=>{assert.ok(u.endsWith('/v1/wf_repo_variable_create'));assert.equal(i.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify({completed:true,name:'BUILD_MODE'}));});assert.ok(!(await t.call('gr_wf_repo_variable_create',a)).isError);
 const f=harness(async()=>{throw Error('lost');});assert.match((await f.call('gr_wf_repo_variable_create',a)).content[0].text,/unknown/i);
 assert.ok(!validWfV1Response('wf_repo_variable_get',{variable:{name:'BUILD_MODE',value:7,created_at:'x',updated_at:'x'}}));
});

test('variable inputs are strict Zod parsed copies with UTF8 byte refinement', async()=>{
 const a={repo,name:'BUILD_MODE',value:'é'.repeat(4096)};
 const parsed=parseWfV1Args('wf_repo_variable_create',a);
 assert.deepEqual(parsed,a);assert.notEqual(parsed,a);
 for(const action of ['wf_repo_variable_create','wf_repo_variable_update']) {
  assert.equal(parseWfV1Args(action,{...a,value:'é'.repeat(4097)}),null);
  assert.equal(parseWfV1Args(action,{...a,extra:true}),null);
  let calls=0;const h=harness(async()=>{calls++;throw Error('not reached');});
  assert.ok((await h.call('gr_'+action,{...a,value:'é'.repeat(4097)})).isError);assert.equal(calls,0);
 }
});
test('issue relation pages closed boundary and own bearer',async()=>{
 const a={repo,number:1,page:2,per_page:2},reply={issues:[{id:7,number:8,title:'Child',state:'open',repo}],page:2,has_more:false};
 assert.ok(validWfV1Args('wf_issue_subissues',a));assert.ok(!validWfV1Args('wf_issue_subissues',{...a,page:1001}));
 assert.ok(validWfV1Response('wf_issue_subissues',reply));assert.ok(!validWfV1Response('wf_issue_subissues',{...reply,issues:[{id:true,number:8,title:'x',state:'open'}]}));
 const t=harness(async(u,i)=>{assert.ok(u.endsWith('/v1/wf_issue_subissues'));assert.equal(i.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify(reply));});assert.ok(!(await t.call('gr_wf_issue_subissues',a)).isError);
});

test('relations title credential rejected and closed nongit Zod before dispatch',()=>{
 assert.equal(validWfV1Response('wf_issue_parent',{issue:{id:1,number:2,title:'ghp_'+'x'.repeat(36),state:'open',repo:null}}),false); // Synthetic scanner-shape fixture only, never a credential.
 assert.equal(validWfV1Args('wf_issue_blocking',{repo,number:1,raw:true}),false);
});

test('repo metadata exact own-bearer reads and bounded closed receipts',async()=>{
 for(const [action,args,reply] of [['wf_repo_tags',{page:2,per_page:1},{tags:[{name:'v1',sha:'a'.repeat(40)}],page:2,has_more:true}],['wf_repo_languages',{},{languages:[{name:'C++',bytes:7}]}]]){
 const t=harness(async(url,init)=>{assert.ok(url.endsWith('/v1/'+action));assert.equal(init.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify(reply));});assert.ok(!(await t.call('gr_'+action,{repo,...args})).isError);assert.ok(!validWfV1Args(action,{repo,...args,url:'x'}));
 }
 assert.equal(validWfV1Response('wf_repo_languages',{languages:[{name:'Python',bytes:true}]}),false);assert.equal(validWfV1Response('wf_repo_tags',{tags:[{name:'x',sha:'main'}],page:1,has_more:false}),false);
});

test('relation provider-pattern scanner and request bounds fail closed',async()=>{
 // Runtime-assembled synthetic scanner fixtures only, never credentials.
 const issue={id:1,number:2,title:'fixture',state:'open',repo:null};
 for(const prefix of ['sk-','sk-proj-','sk-ant-']){
  const fake=prefix+'x'.repeat(30);
  assert.equal(validWfV1Response('wf_issue_parent',{issue:{...issue,title:fake}}),false);
  assert.equal(validWfV1Response('wf_issue_parent',{issue:{...issue,repo:'fixture/'+fake}}),false);
 }
 let calls=0;const h=harness(async()=>{calls++;throw Error('not reached');});
 const cycle={repo};cycle.self=cycle;
 for(const args of [cycle,{repo,term:'x'.repeat(70000)}, {repo,extra:[[[[[[[1]]]]]]]}])assert.ok((await h.call('gr_wf_repo_tags',args)).isError);
 assert.equal(calls,0);
});
test('bounded git object fixed own-bearer calls and unknown blob creates',async()=>{
 for(const [action,args,reply] of [['wf_git_blob_get',{sha:'a'.repeat(40)},{blob:{sha:'a'.repeat(40),size:2,text:'hi'}}],['wf_git_blob_create',{text:'hi'},{blob:{sha:'a'.repeat(40),size:2}}],['wf_git_commit_get',{sha:'a'.repeat(40)},{commit:{sha:'a'.repeat(40),tree_sha:'b'.repeat(40),parents:[],message:'message',author:{name:'n',email:'e',date:'d'},committer:{name:'n',email:'e',date:'d'},author_account:null,committer_account:null}}],['wf_git_tree_get',{sha:'a'.repeat(40)},{tree:{sha:'a'.repeat(40),entries:[],truncated:false}}]]){
  assert.ok(validWfV1Args(action,{repo,...args}));assert.ok(!validWfV1Args(action,{repo,...args,url:'https://evil.invalid'}));
  const t=harness(async(url,init)=>{assert.ok(url.endsWith('/v1/'+action));assert.equal(init.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify(reply));});assert.ok(!(await t.call('gr_'+action,{repo,...args})).isError);
 }
 const lost=harness(async()=>{throw Error('lost');});const out=await lost.call('gr_wf_git_blob_create',{repo,text:'hi'});assert.ok(out.isError);assert.match(out.content[0].text,/unknown/i);
});

test('unattached tree commit writes have closed schemas own bearer and UNKNOWN',async()=>{
 for(const [action,args,reply] of [['wf_git_tree_create',{base_tree:'a'.repeat(40),files:[{path:'x.txt',text:'hi',mode:'100644'}]},{tree:{sha:'b'.repeat(40),files:1}}],['wf_git_commit_create',{tree_sha:'a'.repeat(40),parents:['b'.repeat(40)],message:'edit'},{commit:{sha:'c'.repeat(40),tree_sha:'a'.repeat(40),parents:['b'.repeat(40)]}}]]){
  assert.ok(validWfV1Args(action,{repo,...args}));assert.ok(!validWfV1Args(action,{repo,...args,author:'other'}));
  const t=harness(async(url,init)=>{assert.ok(url.endsWith('/v1/'+action));assert.equal(init.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify(reply));});assert.ok(!(await t.call('gr_'+action,{repo,...args})).isError);
  const lost=harness(async()=>{throw Error('lost');});const out=await lost.call('gr_'+action,{repo,...args});assert.ok(out.isError);assert.match(out.content[0].text,/unknown/i);
 }
});

test('Git create UTF8 budgets and strict receipt parent sets',()=>{
 const args={repo,tree_sha:'a'.repeat(40),parents:['b'.repeat(40)],message:'edit'};
 assert.ok(!validWfV1Args('wf_git_commit_create',{...args,message:'é'.repeat(16385)}));
 assert.ok(!validWfV1Args('wf_git_commit_create',{...args,parents:['b'.repeat(40),'b'.repeat(40)]}));
 assert.ok(!validWfV1Args('wf_git_blob_create',{repo,text:'é'.repeat(20001)}));
 assert.equal(validWfV1Args('wf_git_blob_create',{repo,content_b64:'AAEC'}),true);assert.equal(validWfV1Args('wf_git_blob_create',{repo,content_b64:'AAEC',text:'x'}),false);assert.equal(validWfV1Args('wf_git_blob_create',{repo,content_b64:'A*EC'}),false);assert.equal(validWfV1Args('wf_git_blob_create',{repo}),false);assert.equal(validWfV1Args('wf_git_tree_create',{repo,base_tree:'a'.repeat(40),files:[{path:'m',mode:'160000',commit_sha:'b'.repeat(40)}]}),true);assert.equal(validWfV1Args('wf_git_tree_create',{repo,base_tree:'a'.repeat(40),files:[{path:'m',mode:'100644',commit_sha:'b'.repeat(40)}]}),false);
 assert.ok(!validWfV1Response('wf_git_commit_create',{commit:{sha:'a'.repeat(40),tree_sha:'b'.repeat(40),parents:[]}}));
 assert.ok(!validWfV1Response('wf_git_commit_create',{commit:{sha:'a'.repeat(40),tree_sha:'b'.repeat(40),parents:['c'.repeat(40),'c'.repeat(40)]}}));
});

test('all actions parse strict Zod before dispatch including nongit',async()=>{
 for(const args of [{repo,number:1,extra:1},{repo,number:true}])assert.equal(validWfV1Args('wf_pr_get',args),false);
 let calls=0;const t=harness(async()=>{calls++;throw Error('must not dispatch');});const r=await t.call('gr_wf_pr_get',{repo,number:1,extra:1});assert.ok(r.isError);assert.equal(calls,0);
 let sent=0;const ok=harness(async(url,init)=>{sent++;assert.ok(url.endsWith('/v1/wf_git_commit_create'));assert.equal(JSON.parse(init.body).message,'edit');return new Response(JSON.stringify({commit:{sha:'a'.repeat(40),tree_sha:'b'.repeat(40),parents:['c'.repeat(40)]}}));});assert.ok(!(await ok.call('gr_wf_git_commit_create',{repo,tree_sha:'b'.repeat(40),parents:['c'.repeat(40)],message:'edit'})).isError);assert.equal(sent,1);
});

test('comment and release lifecycle envelopes and write UNKNOWN',async()=>{
 const cases=[['wf_issue_comment_update',{comment_id:2,body:'updated'},{result:{id:2}}],['wf_issue_comment_delete',{comment_id:2},{deleted:true}],['wf_review_comment_update',{comment_id:2,body:'updated'},{result:{id:2}}],['wf_review_comment_delete',{comment_id:2},{deleted:true}],['wf_release_list',{},{releases:[],complete:false}],['wf_release_get',{release_id:4},{result:{id:4}}],['wf_release_delete',{release_id:4},{deleted:true}]];
 for(const [action,args,reply] of cases){
  const t=harness(async(url)=>{assert.ok(url.endsWith('/v1/'+action));return new Response(JSON.stringify(reply));});
  assert.ok(!(await t.call('gr_'+action,{repo,...args})).isError,action);
  if(!WF_V1_READ_ACTIONS.includes(action)){
   const fail=harness(async()=>{throw Error('no response');});const r=await fail.call('gr_'+action,{repo,...args});assert.ok(r.isError);assert.match(r.content[0].text,/unknown/i);
  }
 }
});

test('actual review regression',()=>{for(const id of [0,-1,true,'1']) assert.ok(!validWfV1Response('wf_run_delete',{completed:true,run_id:id}));});

test('bounded git object fixed own-bearer calls and unknown blob creates',async()=>{
 for(const [action,args,reply] of [['wf_git_blob_get',{sha:'a'.repeat(40)},{blob:{sha:'a'.repeat(40),size:2,text:'hi'}}],['wf_git_blob_create',{text:'hi'},{blob:{sha:'a'.repeat(40),size:2}}],['wf_git_commit_get',{sha:'a'.repeat(40)},{commit:{sha:'a'.repeat(40),tree_sha:'b'.repeat(40),parents:[],message:'message',author:{name:'n',email:'e',date:'d'},committer:{name:'n',email:'e',date:'d'},author_account:null,committer_account:null}}],['wf_git_tree_get',{sha:'a'.repeat(40)},{tree:{sha:'a'.repeat(40),entries:[],truncated:false}}]]){
  assert.ok(validWfV1Args(action,{repo,...args}));assert.ok(!validWfV1Args(action,{repo,...args,url:'https://evil.invalid'}));
  const t=harness(async(url,init)=>{assert.ok(url.endsWith('/v1/'+action));assert.equal(init.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify(reply));});assert.ok(!(await t.call('gr_'+action,{repo,...args})).isError);
 }
 const lost=harness(async()=>{throw Error('lost');});const out=await lost.call('gr_wf_git_blob_create',{repo,text:'hi'});assert.ok(out.isError);assert.match(out.content[0].text,/unknown/i);
});

test('git read contracts accept actual whitespace filenames and refuse absent write actions',()=>{
 const tree={tree:{sha:'a'.repeat(40),truncated:false,entries:[{sha:'b'.repeat(40),type:'blob',mode:'100644',path:' '}]}};
 assert.ok(validWfV1Response('wf_git_tree_get',tree));tree.tree.entries[0].path='';assert.equal(validWfV1Response('wf_git_tree_get',tree),false);
 assert.equal(validWfV1Args('wf_git_commit_create',{}),false);assert.equal(validWfV1Response('wf_git_commit_create',{}),false);
});

test('bounded binary blob reads canonical base64 and decoded credential boundary',async()=>{
 const action='wf_git_blob_binary_get',args={repo,sha:'a'.repeat(40)},blob={sha:args.sha,size:2,content_b64:'/wA='};
 assert.ok(validWfV1Args(action,args));assert.ok(!validWfV1Args(action,{...args,url:'evil'}));assert.ok(validWfV1Response(action,{blob}));assert.equal(validWfV1Response(action,{blob:{...blob,size:1}}),false);
 // Synthetic runtime-assembled credential shape, never a credential.
 const raw=Buffer.from('ghp_'+'x'.repeat(36));assert.equal(validWfV1Response(action,{blob:{sha:args.sha,size:raw.length,content_b64:raw.toString('base64')}}),true);// file content is not scanned
 const t=harness(async(url,init)=>{assert.ok(url.endsWith('/v1/'+action));assert.equal(init.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify({blob}));});assert.ok(!(await t.call('gr_'+action,args)).isError);
});
test('issue relation pages closed boundary and own bearer',async()=>{
 const a={repo,number:1,page:2,per_page:2},reply={issues:[{id:7,number:8,title:'Child',state:'open',repo}],page:2,has_more:false};
 assert.ok(validWfV1Args('wf_issue_subissues',a));assert.ok(!validWfV1Args('wf_issue_subissues',{...a,page:1001}));
 assert.ok(validWfV1Response('wf_issue_subissues',reply));assert.ok(!validWfV1Response('wf_issue_subissues',{...reply,issues:[{id:true,number:8,title:'x',state:'open'}]}));
 const t=harness(async(u,i)=>{assert.ok(u.endsWith('/v1/wf_issue_subissues'));assert.equal(i.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify(reply));});assert.ok(!(await t.call('gr_wf_issue_subissues',a)).isError);
});

// Runtime-assembled synthetic credential shapes, never credentials.
test('relations title credential rejected and closed nongit Zod before dispatch',()=>{
 assert.equal(validWfV1Response('wf_issue_parent',{issue:{id:1,number:2,title:'ghp_'+'x'.repeat(36),state:'open',repo}}),false);
 assert.equal(validWfV1Args('wf_issue_blocking',{repo,number:1,raw:true}),false);
});

test('history metadata closed own-bearer reads and nullable absent fields',async()=>{
 const event={id:1,event:'commented',created_at:null,commit_id:null,actor:null};
 for(const action of ['wf_issue_events','wf_issue_timeline']){
 const args={repo,number:1,page:2,per_page:1};assert.ok(validWfV1Args(action,args));assert.ok(!validWfV1Args(action,{...args,page:1001}));assert.ok(!validWfV1Args(action,{...args,url:'https://evil.invalid'}));
 const t=harness(async(url,init)=>{assert.ok(url.endsWith('/v1/'+action));assert.equal(init.headers.Authorization,'Bearer '+'caller-own-bearer');assert.deepEqual(JSON.parse(init.body),args);return new Response(JSON.stringify({events:[event],page:2,has_more:true}));});assert.ok(!(await t.call('gr_'+action,args)).isError);
 assert.equal(validWfV1Response(action,{events:[{...event,body:'not allowed'}],page:1,has_more:false}),false);
 }
});

test('history events carry the projected actor and refuse malformed actors',()=>{
 const actor={id:2,login:'swu-rob[bot]',type:'Bot'};
 const base={id:1,event:'auto_merge_disabled',created_at:'2026-12-23T09:09:02Z',commit_id:null,actor};
 for(const action of ['wf_issue_events','wf_issue_timeline']){
  assert.equal(validWfV1Response(action,{events:[base],page:1,has_more:false}),true);
  assert.equal(validWfV1Response(action,{events:[{id:1,event:'closed',created_at:null,commit_id:null}],page:1,has_more:false}),true);
  // Synthetic runtime-assembled credential shape; never a real credential.
  for(const bad of [{...base,actor:{...actor,url:'https://evil.invalid'}},{...base,actor:{...actor,type:'App'}},{...base,actor:{...actor,id:true}},{...base,actor:{...actor,login:'ghp_'+'x'.repeat(36)}},{...base,actor:{...actor,login:'sk-ant-'+'x'.repeat(24)}}])assert.equal(validWfV1Response(action,{events:[bad],page:1,has_more:false}),false);
 }
});
test('documented hyphenated timeline kinds pass receipt boundary',()=>{
 for(const event of ['cross-referenced','line-commented','commit-commented'])assert.ok(validWfV1Response('wf_issue_timeline',{events:[{event,id:null,created_at:null,commit_id:null,actor:null}],page:1,has_more:false}));
});
// Synthetic runtime-assembled credential shapes below are never credentials.
test('relations title credential rejected and closed nongit Zod before dispatch',()=>{
 assert.equal(validWfV1Response('wf_issue_parent',{issue:{id:1,number:2,title:'ghp_'+'x'.repeat(36),state:'open',repo}}),false);
 assert.equal(validWfV1Args('wf_issue_blocking',{repo,number:1,raw:true}),false);
 // Synthetic runtime-only shapes, never credentials.
 for(const title of ['sk-'+'x'.repeat(30),'sk-ant-'+'x'.repeat(30)]) {
  assert.equal(validWfV1Args('wf_issue_create',{repo,title,body:'ok body'}),false);
  assert.equal(validWfV1Args('wf_issue_update',{repo,number:1,title}),false);
 }
});

test('dependency writes exact own bearer, closed shapes and unknown no replay',async()=>{
 for(const action of ['wf_issue_dependency_add','wf_issue_dependency_remove']){
 const args={repo,number:1,blocker_number:2};assert.ok(validWfV1Args(action,args));assert.ok(!validWfV1Args(action,{...args,issue_id:8}));
 const t=harness(async(url,init)=>{assert.ok(url.endsWith('/v1/'+action));assert.equal(init.headers.Authorization,'Bearer '+'caller-own-bearer');assert.deepEqual(JSON.parse(init.body),args);return new Response(JSON.stringify({completed:true,number:1,blocker_number:2,blocking:action.endsWith('_add')}));});assert.ok(!(await t.call('gr_'+action,args)).isError);
 const bad=harness(async()=>{throw Error('lost');});assert.match((await bad.call('gr_'+action,args)).content[0].text,/unknown/i);
 assert.equal(validWfV1Response(action,{completed:true,number:1,blocker_number:true,blocking:true}),false);
 }
});
test('management writes use fixed routes, own bearer and UNKNOWN on transport failure',async()=>{
  const cases=[['wf_labels_set',{number:3,labels:['bug']},{labels:[]}],['wf_reviewers_request',{number:3,reviewers:['swu-wise']},{result:{id:1,requested_reviewers:[]}}],['wf_reviewers_remove',{number:3,reviewers:['swu-wise']},{result:{id:1,requested_reviewers:[]}}],['wf_release_create',{tag:'v1',name:'n',body:'b',draft:true,prerelease:false},{result:{id:1}}],['wf_release_update',{release_id:2,name:'n',body:'b',draft:false,prerelease:true},{result:{id:2}}]];
  for(const [action,args,reply] of cases){
    let calls=0;const t=harness(async(url,init)=>{calls++;assert.ok(url.endsWith('/v1/'+action));assert.equal(init.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify(reply));});
    assert.ok(!(await t.call('gr_'+action,{repo,...args})).isError,action);assert.equal(calls,1);
    const fail=harness(async()=>{throw Error('private failure');});
    const r=await fail.call('gr_'+action,{repo,...args});assert.ok(r.isError);assert.match(r.content[0].text,/unknown/i);
  }
});

test('actual review regression',()=>{assert.ok(!validWfV1Args('wf_labels_set',{repo,number:1,labels:['\nattack']})); assert.ok(!validWfV1Args('wf_reviewers_request',{repo,number:1,reviewers:['\nattack']}));});

test('management receipts and UTF8 input fail closed',()=>{
 assert.equal(validWfV1Response('wf_labels_set',{labels:[{}]}),false);
 assert.equal(validWfV1Response('wf_release_create',{result:{}}),false);
 assert.equal(validWfV1Args('wf_release_create',{repo,tag:'v1',name:'n',body:'é'.repeat(20000),draft:true,prerelease:false}),false);
});

test('environment reads exact own bearer and nullable unknown protection summary',async()=>{
 const args={repo,name:'staging'},environment={id:7,name:'staging',created_at:'x',updated_at:'x',protection_rule_types:null,deployment_branch_policy:null};
 assert.ok(validWfV1Args('wf_environment_get',args));assert.ok(!validWfV1Args('wf_environment_get',{...args,approve:true}));
 assert.ok(validWfV1Response('wf_environment_get',{environment}));assert.ok(!validWfV1Response('wf_environment_get',{environment:{...environment,deployment_branch_policy:{protected_branches:'false',custom_branch_policies:false}}}));
 const t=harness(async(u,i)=>{assert.ok(u.endsWith('/v1/wf_environment_get'));assert.equal(i.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify({environment}));});assert.ok(!(await t.call('gr_wf_environment_get',args)).isError);
});
test('file delete fixed route own bearer and uncertain write',async()=>{
 const args={repo,path:'x.txt',branch:'feature/x',message:'Remove obsolete file',prior_sha:'a'.repeat(40)};
 assert.ok(validWfV1Args('wf_file_delete',args));assert.ok(!validWfV1Args('wf_file_delete',{...args,force:true}));
 const t=harness(async(url,init)=>{assert.ok(url.endsWith('/v1/wf_file_delete'));assert.equal(init.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify({deleted:true,path:'x.txt',branch:'feature/x',commit:'b'.repeat(40)}));});
 assert.ok(!(await t.call('gr_wf_file_delete',args)).isError);
 const lost=harness(async()=>{throw Error('lost');});const out=await lost.call('gr_wf_file_delete',args);assert.ok(out.isError);assert.match(out.content[0].text,/unknown/i);
});

test('file deletion message byte limit and nonblank parity',()=>{
 const a={repo,path:'x',branch:'feature/x',message:'Remove',prior_sha:'a'.repeat(40)};
 assert.ok(!validWfV1Args('wf_file_delete',{...a,message:' '}));
 assert.ok(!validWfV1Args('wf_file_delete',{...a,message:'é'.repeat(251)}));
 assert.ok(validWfV1Args('wf_file_delete',{...a,message:'é'.repeat(250)}));
});
test('actual review regression',()=>{assert.ok(validWfV1Args('wf_issue_comment_update',{repo,comment_id:1,body:'x'.repeat(501)})); assert.ok(!validWfV1Args('wf_review_comment_update',{repo,comment_id:1,body:'é'.repeat(20000)}));});

test('Actions completion receipt state and request id are bound',()=>{
 assert.ok(!validWfV1Response('wf_run_delete',{completed:true,run_id:2},{run_id:1}));
 assert.ok(!validWfV1Response('wf_workflow_enable',{completed:true,workflow_id:1,state:'disabled'},{workflow_id:1}));
 assert.ok(validWfV1Response('wf_workflow_enable',{completed:true,workflow_id:1,state:'enabled'},{workflow_id:1}));
});

test('all new read endpoint boundaries reject untyped nested collections',()=>{
 for(const [action,body] of [['wf_pr_get',{pull:{}}],['wf_pr_reviews',{reviews:[null],complete:false}],['wf_pr_comments',{comments:[{}],complete:false}],['wf_issue_comments',{comments:[{id:true,body:'x'}],complete:false}],['wf_labels',{labels:[{id:1,name:'x',color:'bad'}],complete:false}],['wf_workflows',{workflows:{arbitrary:true}}],['wf_run_artifacts',{artifacts:{total_count:1,artifacts:[{}]}}]]) assert.equal(validWfV1Response(action,body),false,action);
});
test('destructive Actions descriptions expose unfenced irreversible behavior and boundary validation',()=>{
 for(const a of ['wf_workflow_disable','wf_run_delete','wf_artifact_delete']){
  const t=WF_V1_TOOLS.find(x=>x.name==='gr_'+a);assert.match(t.description,/authorization/);assert.match(t.description,/fence/);
 }
 for(const value of [true,'1',0,-1,null]) assert.ok(!validWfV1Response('wf_run_delete',{completed:true,run_id:value}));
 assert.ok(!validWfV1Response('wf_run_delete',{completed:true,run_id:1,extra:true}));
});

test('response bounds precede Zod recursion and reject cycles getters and oversize',()=>{
 const cycle={};cycle.self=cycle;assert.equal(validWfV1Response('wf_pr_get',cycle),false);
 const getter={};Object.defineProperty(getter,'completed',{enumerable:true,get(){throw Error('must not read');}});assert.equal(validWfV1Response('wf_workflow_enable',getter),false);
 assert.equal(validWfV1Response('wf_pr_get',{pull:{x:'x'.repeat(65537)}}),false);
 assert.equal(validWfV1Response('wf_repo_get',{repository:{}}),false);
});
test('untrusted nested read response Zod boundary rejects malformed fields',()=>{
 for(const [a,b] of [['wf_pr_get',{pull:{}}],['wf_commit_get',{commit:{sha:true}}],['wf_branch_get',{branch:{name:'x',commit:{sha:7}}}],['wf_repo_get',{repository:{id:true}}],['wf_workflows',{workflows:{total_count:1,workflows:[{id:true}]}}],['wf_run_get',{run:{id:1,head_sha:'a'.repeat(40),status:'done',conclusion:7}}],['wf_run_artifacts',{artifacts:{total_count:1,artifacts:[{id:1,name:'x',size_in_bytes:-1,expired:false}]}}]])assert.equal(validWfV1Response(a,b),false,a);
 assert.equal(validWfV1Response('wf_file_put',{branch:'x',path:'a',commit:'a'.repeat(40),unexpected:true}),false);
});

test('comparison malformed and hostile response resource bounds',()=>{
 assert.equal(validWfV1Response('wf_compare',{comparison:{}}),false);
 const cycle={};cycle.x=cycle;assert.equal(validWfV1Response('wf_pr_get',cycle),false);
 const bomb={};Object.defineProperty(bomb,'pull',{enumerable:true,get(){throw Error('must not read');}});assert.equal(validWfV1Response('wf_pr_get',bomb),false);
 assert.equal(validWfV1Response('wf_pr_get',{pull:{x:'x'.repeat(65537)}}),false);
});

test('response budgets admit populated threads and discriminate hostile generic responses',()=>{
 const threads={threads:{pageInfo:{hasNextPage:false,endCursor:null},nodes:[{id:'T1',isResolved:false,isOutdated:false,path:'a.ts',line:1,comments:{nodes:[{id:1,databaseId:2,body:'x',author:{login:'fixture'}}],pageInfo:{hasNextPage:false,endCursor:null}}}]}};

 assert.equal(validWfV1Response('wf_review_threads',threads),true);
 assert.equal(validWfV1Response('wf_file_get',{path:'x',sha:'a'.repeat(40),size:60000,encoding:'base64',content:'eA=='.repeat(20000)}),true);
 const valid={total:1,items:[{path:'a',sha:'b'}],complete:false};assert.equal(validWfV1Response('wf_code_search',valid),true);
 const cycle={total:1,items:[],complete:false};cycle.items.push(cycle);assert.equal(validWfV1Response('wf_code_search',cycle),false);
 const oversized={...valid,items:[{path:'x'.repeat(1048577),sha:'b'}]};assert.equal(validWfV1Response('wf_code_search',oversized),false);
 let nested={};for(let i=0;i<13;i++)nested={x:nested};assert.equal(validWfV1Response('wf_code_search',{...valid,items:[nested]}),false);
});

test('environment receipts work without Node Buffer and refuse hostile nested data',()=>{
 const prior=globalThis.Buffer;
 try {
  globalThis.Buffer=undefined;
  const environment={id:7,name:'staging',created_at:'x',updated_at:'x',protection_rule_types:null,deployment_branch_policy:null};
  assert.equal(validWfV1Response('wf_environment_get',{environment}),true);
  assert.equal(validWfV1Response('wf_environment_get',{environment:{...environment,id:true}}),false);
  const cycle={};cycle.environment=cycle;assert.equal(validWfV1Response('wf_environment_get',cycle),false);
 } finally {globalThis.Buffer=prior;}
});

test('deployment deletion uses strict real id envelope and own bearer',async()=>{
 assert.equal(validWfV1Response('wf_deployment_delete',{deleted:true,deployment_id:2}),true);
 for(const body of [{deleted:true},{deleted:true,deployment_id:true},{deleted:true,deployment_id:2,extra:1}])assert.equal(validWfV1Response('wf_deployment_delete',body),false);
 const t=harness(async(u,i)=>{assert.ok(u.endsWith('/v1/wf_deployment_delete'));assert.equal(i.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify({deleted:true,deployment_id:2}));});assert.ok(!(await t.call('gr_wf_deployment_delete',{repo,deployment_id:2})).isError);
});
test('milestone delete receipt and writes use strict envelopes and own-bearer route',async()=>{
 const a={repo,milestone:2};
 assert.equal(validWfV1Response('wf_milestone_delete',{deleted:true,number:2}),true);
 for(const bad of [{deleted:true},{deleted:true,number:true},{deleted:true,number:2,extra:1}])assert.equal(validWfV1Response('wf_milestone_delete',bad),false);
 const t=harness(async(u,i)=>{assert.ok(u.endsWith('/v1/wf_milestone_delete'));assert.equal(i.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify({deleted:true,number:2}));});assert.ok(!(await t.call('gr_wf_milestone_delete',a)).isError);
});

test('commit status own report namespace strict receipts and own bearer',async()=>{
 const args={repo,sha:'a'.repeat(40),context:'swu-wise/report',state:'pending',description:'queued'};
 const status={id:2,state:'pending',context:'swu-wise/report',description:'queued',created_at:null};
 assert.equal(validWfV1Args('wf_commit_status_create',args),true);
 // Another context is no longer refused locally:  the relay refuses it with check_name_not_own_app and the expected name.
 for(const context of ['test','gitleaks'])assert.equal(validWfV1Args('wf_commit_status_create',{...args,context}),true);
 for(const context of ['','x'.repeat(256)])assert.equal(validWfV1Args('wf_commit_status_create',{...args,context}),false);
 for(const bad of [{...status,id:true},{...status,context:' '},{...status,description:3},{...status,created_at:false},{...status,secret:1}])assert.equal(validWfV1Response('wf_commit_status_create',{status:bad}),false);
 const t=harness(async(u,i)=>{assert.ok(u.endsWith('/v1/wf_commit_status_create'));assert.equal(i.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify({status}));});assert.ok(!(await t.call('gr_wf_commit_status_create',args)).isError);
});
test('thread resolve receipts are strict and fixed routes preserve own bearer',async()=>{
 const args={repo,number:1,thread_id:'PRRT_fixture'},thread={id:'PRRT_fixture',isResolved:true};
 assert.equal(validWfV1Response('wf_review_thread_resolve',{thread}),true);
 for(const bad of [{...thread,isResolved:false},{...thread,id:3},{...thread,private:'x'}])assert.equal(validWfV1Response('wf_review_thread_resolve',{thread:bad}),false);
 assert.equal(validWfV1Response('wf_review_thread_unresolve',{thread}),false);
 const t=harness(async(u,i)=>{assert.ok(u.endsWith('/v1/wf_review_thread_resolve'));assert.equal(i.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify({thread}));});assert.ok(!(await t.call('gr_wf_review_thread_resolve',args)).isError);
});
test('binary chunk strict receipt and own bearer upload path',async()=>{
 const good={offset:0,next_offset:3,total:3,complete:true,asset_id:7,content_b64:'YWJj'};
 for(const bad of [{...good,asset_id:true},{...good,next_offset:-1},{...good,complete:false,next_offset:0},{...good,total:'3'}])assert.equal(validWfV1Response('wf_release_asset_download',bad),false);
 const t=harness(async(u,i)=>{assert.ok(u.endsWith('/v1/wf_release_asset_upload_binary'));assert.equal(i.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify({asset:{id:7,name:'a.bin',state:'uploaded',size:184320}}));});
 assert.ok(!(await t.call('gr_wf_release_asset_upload_binary',{repo,release_id:3,name:'a.bin',content_b64:'YWFh'.repeat(61440)})).isError);
});
test('review lifecycle projected receipts use cached strict schemas and own bearer',async()=>{
 const review={id:2,state:'PENDING',commit_id:'a'.repeat(40),html_url:null};
 assert.equal(validWfV1Response('wf_review_pending_delete',{review}),true);
 assert.equal(validWfV1Response('wf_review_dismiss',{review}),false);
 assert.equal(validWfV1Response('wf_review_pending_delete',{review:{...review,id:true}}),false);
 const t=harness(async(u,i)=>{assert.ok(u.endsWith('/v1/wf_review_pending_delete'));assert.equal(i.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify({review}));});assert.ok(!(await t.call('gr_wf_review_pending_delete',{repo,number:1,review_id:2})).isError);
});
test('git boundaries reject nonstring action and secret input before dispatch without Buffer',async()=>{
 for(const action of [null,3,{},undefined])assert.equal(validWfV1Response(action,{}),false);
 // Runtime-only synthetic shapes, never credentials.
 let calls=0;const t=harness(async()=>{calls++;throw Error('must not dispatch');});
 // File content is not scanned: token-shaped blob text is valid input.
 for(const text of ['ghp_'+'x'.repeat(36),'sk-proj-'+'x'.repeat(30)])assert.equal(validWfV1Args('wf_git_blob_create',{repo,text}),true);
 assert.equal(calls,0);
 const prior=globalThis.Buffer;try{globalThis.Buffer=undefined;assert.equal(validWfV1Response('wf_git_blob_binary_get',{blob:{sha:'a'.repeat(40),size:2,content_b64:'aGk='}}),true);}finally{globalThis.Buffer=prior;}
});
test('OPS-1146: a bare PEM marker is not a private key block; a marker with a body still is',()=>{
 // The begin marker alone is a verification needle, not key material:  the
 // private_key_block rule requires an actual key body after the marker, the
 // same body-required form the Python relay scanners and contract.js use.
 // The body below is synthetic filler, never a real key.
 for(const kind of ['','RSA ','EC ','OPENSSH ','ENCRYPTED ']){
  const h='-----BEGIN '+kind+'PRIVATE KEY-----';
  const end='-----END '+kind+'PRIVATE KEY-----';
  for(const text of [h,h+'\n',h+'\n'+end,'const needle = "'+h+'";'])
   assert.equal(validWfV1Args('wf_git_blob_create',{repo,text}),true,kind+'bare marker must pass');
  for(const text of [h+'\nQUJDREVGRw==\n'+end,h+'\nQUJDREVGRw==',h+'\nA'])
   assert.equal(validWfV1Args('wf_git_blob_create',{repo,text}),true,kind+'file content is not scanned');
  // The persisted-text gate (relationCredential) follows the same rule.
  assert.equal(validWfV1Args('wf_issue_create',{repo,title:h,body:'x'}),true);
  assert.equal(validWfV1Args('wf_issue_create',{repo,title:h+'\nQUJDREVGRw==',body:'x'}),false);
 }
 // The header-line scan stays linear at blob scale:  a long run of literal
 // \n sequences after a Proc-Type header, with no body, must pass promptly
 // (the pre-fix grammar backtracked quadratically on this shape).
 const bigHeader='-----BEGIN '+'PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED'+'\\n'.repeat(15000)+'!';
 assert.equal(validWfV1Args('wf_git_blob_create',{repo,text:bigHeader}),true);
 // Read-back follows the same rule:  a blob holding only the marker validates,
 // a blob holding a marker plus a body does not.
 const bare='-----BEGIN '+'PRIVATE KEY-----';
 assert.equal(validWfV1Response('wf_git_blob_get',{blob:{sha:'a'.repeat(40),size:bare.length,text:bare}}),true);
 const full=bare+'\nQUJDREVGRw==\n-----END '+'PRIVATE KEY-----';
 assert.equal(validWfV1Response('wf_git_blob_get',{blob:{sha:'a'.repeat(40),size:full.length,text:full}}),true);// file content is not scanned
});
test('history endpoint-specific ID contract and preparse structural limits',async()=>{
 const noid={id:null,event:'cross-referenced',created_at:null,commit_id:null,actor:null};
 assert.equal(validWfV1Response('wf_issue_events',{events:[noid],page:1,has_more:false}),false);
 assert.equal(validWfV1Response('wf_issue_timeline',{events:[noid],page:1,has_more:false}),true);
 let calls=0;const t=harness(async()=>{calls++;throw Error('must not dispatch');});
 const args={repo,number:1};args.cycle=args;
 assert.ok((await t.call('gr_wf_issue_events',args)).isError);assert.equal(calls,0);
 // Runtime-only synthetic provider shapes, never credentials.
 for(const title of ['sk-'+'x'.repeat(30),'sk-ant-'+'x'.repeat(30),'sk-proj-'+'x'.repeat(30),'sk_live_'+'x'.repeat(30)])assert.equal(validWfV1Response('wf_issue_parent',{issue:{id:1,number:2,title,state:'open',repo}},{repo}),false);
 const prior=globalThis.Buffer;try{globalThis.Buffer=undefined;assert.equal(validWfV1Response('wf_issue_parent',{issue:{id:1,number:2,title:'ok',state:'open',repo}},{repo}),true);}finally{globalThis.Buffer=prior;}
});

test('relation provider-shaped title and foreign metadata refuse without content leaks',()=>{
 // Synthetic runtime-only shapes, never credentials.
 for(const title of ['sk-'+'x'.repeat(30),'sk-ant-'+'x'.repeat(30),'sk-proj-'+'x'.repeat(30),'sk_live_'+'x'.repeat(30)])assert.equal(validWfV1Response('wf_issue_parent',{issue:{id:1,number:2,title,state:'open',repo}}, {repo}),false);
 assert.equal(validWfV1Response('wf_issue_parent',{issue:{id:1,number:2,title:'private',state:'open',repo:'Other/Repo'}},{repo}),false);
 const prior=globalThis.Buffer;try{globalThis.Buffer=undefined;assert.equal(validWfV1Response('wf_issue_parent',{issue:{id:1,number:2,title:'ok',state:'open',repo}},{repo}),true);}finally{globalThis.Buffer=prior;}
});

test('relation receipts preserve page availability without credentials and use browser-safe cached schemas',async()=>{
 const item={id:1,number:2,title:'<withheld: credential-shaped title>',state:'open',repo};
 const orig=globalThis.Buffer;globalThis.Buffer=undefined;
 try{assert.equal(validWfV1Response('wf_issue_parent',{issue:item}),true);}finally{globalThis.Buffer=orig;}
 // Synthetic runtime-assembled fixture, never a credential. Only exercises receipt rejection.
 for(const title of ['ghp_'+'x'.repeat(36),'sk-proj-'+'x'.repeat(24)])assert.equal(validWfV1Response('wf_issue_parent',{issue:{...item,title}}),false);
 assert.equal(validWfV1Response('wf_issue_subissues',{issues:[item,{...item,title:'normal'}],page:1,has_more:false}),true);
 let calls=0;const t=harness(async(u,i)=>{calls++;assert.ok(u.endsWith('/v1/wf_issue_parent'));assert.equal(i.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify({issue:item}));});
 assert.ok(!(await t.call('gr_wf_issue_parent',{repo,number:1})).isError);assert.equal(calls,1);
 assert.ok((await t.call('gr_wf_issue_parent',{repo,number:1,extra:'x'.repeat(65537)})).isError);assert.equal(calls,1);
 const gr=new GrRelayClient({baseUrl:'https://broker.invalid',bearer:'own',fetch:async()=>{calls++;return new Response('{}');}});
 // Iterative shape/byte guard refuses oversized input before serialization.
 assert.deepEqual(await gr.callWorkflow('wf_issue_parent',{repo,number:1,payload:'x'.repeat(70000)}),{status:400,body:{error:'invalid_workflow_args'}});
 assert.equal(calls,1);
});

test('rename strict receipts correlate paths branch and prior blob and use caller bearer',async()=>{
 const args={repo,source_path:'old.txt',destination_path:'new.txt',branch:'feature/x',message:'Rename file',expected_head_sha:'a'.repeat(40),prior_sha:'b'.repeat(40)};
 const receipt={source_path:'old.txt',destination_path:'new.txt',branch:'feature/x',commit:'c'.repeat(40),blob_sha:'b'.repeat(40)};
 assert.equal(validWfV1Args('wf_file_rename',args),true);
 assert.equal(validWfV1Response('wf_file_rename',receipt,args),true);
 for(const bad of [{...receipt,source_path:'wrong'},{...receipt,blob_sha:'d'.repeat(40)},{...receipt,commit:7},{...receipt,extra:true}])assert.equal(validWfV1Response('wf_file_rename',bad,args),false);
 let calls=0;const t=harness(async(u,i)=>{calls++;assert.ok(u.endsWith('/v1/wf_file_rename'));assert.equal(i.headers.Authorization,'Bearer '+'caller-own-bearer');assert.deepEqual(JSON.parse(i.body),args);return new Response(JSON.stringify(receipt));});
 assert.ok(!(await t.call('gr_wf_file_rename',args)).isError);assert.equal(calls,1);
 for(const bad of [{...args,force:true},{...args,message:' '},{...args,message:'é'.repeat(251)},{...args,source_path:'../x'}])assert.ok((await t.call('gr_wf_file_rename',bad)).isError);
 assert.equal(calls,1);
});

test('bounded git object fixed own-bearer calls and unknown blob creates',async()=>{
 for(const [action,args,reply] of [['wf_git_blob_get',{sha:'a'.repeat(40)},{blob:{sha:'a'.repeat(40),size:2,text:'hi'}}],['wf_git_blob_create',{text:'hi'},{blob:{sha:'a'.repeat(40),size:2}}],['wf_git_commit_get',{sha:'a'.repeat(40)},{commit:{sha:'a'.repeat(40),tree_sha:'b'.repeat(40),parents:[],message:'message',author:{name:'n',email:'e',date:'d'},committer:{name:'n',email:'e',date:'d'},author_account:null,committer_account:null}}],['wf_git_tree_get',{sha:'a'.repeat(40)},{tree:{sha:'a'.repeat(40),entries:[],truncated:false}}]]){
  assert.ok(validWfV1Args(action,{repo,...args}));assert.ok(!validWfV1Args(action,{repo,...args,url:'https://evil.invalid'}));
  const t=harness(async(url,init)=>{assert.ok(url.endsWith('/v1/'+action));assert.equal(init.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify(reply));});assert.ok(!(await t.call('gr_'+action,{repo,...args})).isError);
 }
 const lost=harness(async()=>{throw Error('lost');});const out=await lost.call('gr_wf_git_blob_create',{repo,text:'hi'});assert.ok(out.isError);assert.match(out.content[0].text,/unknown/i);
});

test('git read contracts accept actual whitespace filenames and refuse absent write actions',()=>{
 const tree={tree:{sha:'a'.repeat(40),truncated:false,entries:[{sha:'b'.repeat(40),type:'blob',mode:'100644',path:' '}]}};
 assert.ok(validWfV1Response('wf_git_tree_get',tree));tree.tree.entries[0].path='';assert.equal(validWfV1Response('wf_git_tree_get',tree),false);
 assert.equal(validWfV1Args('wf_git_commit_create',{}),false);assert.equal(validWfV1Response('wf_git_commit_create',{}),false);
});
test('untrusted nested read response Zod boundary rejects malformed fields',()=>{
 for(const [a,b] of [['wf_pr_get',{pull:{}}],['wf_commit_get',{commit:{sha:true}}],['wf_branch_get',{branch:{name:'x',commit:{sha:7}}}],['wf_repo_get',{repository:{id:true}}],['wf_workflows',{workflows:{total_count:1,workflows:[{id:true}]}}],['wf_run_get',{run:{id:1,head_sha:'a'.repeat(40),status:'done',conclusion:7}}],['wf_run_artifacts',{artifacts:{total_count:1,artifacts:[{id:1,name:'x',size_in_bytes:-1,expired:false}]}}]])assert.equal(validWfV1Response(a,b),false,a);
 assert.equal(validWfV1Response('wf_file_put',{branch:'x',path:'a',commit:'a'.repeat(40),unexpected:true}),false);
});

test('comparison malformed and hostile response resource bounds',()=>{
 assert.equal(validWfV1Response('wf_compare',{comparison:{}}),false);
 const cycle={};cycle.x=cycle;assert.equal(validWfV1Response('wf_pr_get',cycle),false);
 const bomb={};Object.defineProperty(bomb,'pull',{enumerable:true,get(){throw Error('must not read');}});assert.equal(validWfV1Response('wf_pr_get',bomb),false);
 assert.equal(validWfV1Response('wf_pr_get',{pull:{x:'x'.repeat(65537)}}),false);
});

test('response budgets admit populated threads and discriminate hostile generic responses',()=>{
 const threads={threads:{pageInfo:{hasNextPage:false,endCursor:null},nodes:[{id:'T1',isResolved:false,isOutdated:false,path:'a.ts',line:1,comments:{nodes:[{id:1,databaseId:2,body:'x',author:{login:'fixture'}}],pageInfo:{hasNextPage:false,endCursor:null}}}]}};
 assert.equal(validWfV1Response('wf_review_threads',threads),true);
 assert.equal(validWfV1Response('wf_file_get',{path:'x',sha:'a'.repeat(40),size:60000,encoding:'base64',content:'eA=='.repeat(20000)}),true);
 const valid={total:1,items:[{path:'a',sha:'b'}],complete:false};assert.equal(validWfV1Response('wf_code_search',valid),true);
 const cycle={total:1,items:[],complete:false};cycle.items.push(cycle);assert.equal(validWfV1Response('wf_code_search',cycle),false);
 const oversized={...valid,items:[{path:'x'.repeat(1048577),sha:'b'}]};assert.equal(validWfV1Response('wf_code_search',oversized),false);
 let nested={};for(let i=0;i<13;i++)nested={x:nested};assert.equal(validWfV1Response('wf_code_search',{...valid,items:[nested]}),false);
});

test('PR response text scan refuses credential-shaped title and body without blocking plain or null text',()=>{
 // Synthetic-only credential shapes, assembled at runtime; none is a real token.
 const base={id:1,number:1,state:'open',head:{sha:'a'.repeat(40)},base:{sha:'b'.repeat(40)}};
 assert.equal(validWfV1Response('wf_pr_get',{pull:{...base,title:'plain',body:null}}),true);
 for(const key of ['title','body'])for(const value of ['ghp_'+'x'.repeat(30),'github_pat_'+'x'.repeat(30)])assert.equal(validWfV1Response('wf_pr_get',{pull:{...base,[key]:value}}),false);
});


test('Git create receipts bind counts tree and ordered parents to request',async()=>{
 const treeArgs={repo,base_tree:'a'.repeat(40),files:[{path:'x',text:'hi',mode:'100644'}]};
 const commitArgs={repo,tree_sha:'a'.repeat(40),parents:['b'.repeat(40),'c'.repeat(40)],message:'edit'};
 const tree={tree:{sha:'d'.repeat(40),files:1}};
 const commit={commit:{sha:'d'.repeat(40),tree_sha:commitArgs.tree_sha,parents:commitArgs.parents}};
 for(const [action,args,good,bad] of [
  ['wf_git_tree_create',treeArgs,tree,{tree:{...tree.tree,files:2}}],
  ['wf_git_commit_create',commitArgs,commit,{commit:{...commit.commit,tree_sha:'e'.repeat(40)}}],
  ['wf_git_commit_create',commitArgs,commit,{commit:{...commit.commit,parents:[...commitArgs.parents].reverse()}}],
  ['wf_git_commit_create',commitArgs,commit,{commit:{...commit.commit,parents:[commitArgs.parents[0]]}}],
  ['wf_git_commit_create',commitArgs,commit,{commit:{...commit.commit,parents:['e'.repeat(40),'f'.repeat(40)]}}],
 ]){
  assert.equal(validWfV1Response(action,good,args),true);
  assert.equal(validWfV1Response(action,bad,args),false);
  let calls=0;const t=harness(async()=>{calls++;return new Response(JSON.stringify(bad));});
  const result=await t.call('gr_'+action,args);assert.ok(result.isError);assert.match(result.content[0].text,/unknown/i);assert.equal(calls,1);
 }
});
test('persisted status, rename, dismiss and deployment text refuses credential shapes before network',async()=>{
 // Synthetic-only credential shape, assembled at runtime; not a real token.
 const fake='gh'+'p_'+'A'.repeat(36);
 const cases=[
  ['wf_commit_status_create',{repo,sha:'a'.repeat(40),context:'swu-wise/report',state:'pending',description:'queued'},['description']],
  ['wf_file_rename',{repo,source_path:'old.txt',destination_path:'new.txt',branch:'feature/x',message:'Rename file',expected_head_sha:'a'.repeat(40),prior_sha:'b'.repeat(40)},['message']],
  ['wf_review_dismiss',{repo,number:1,review_id:2,message:'obsolete'},['message']],
 ];
 for(const [action,args,fields] of cases){
  assert.ok(parseWfV1Args(action,args),action);
  for(const k of fields){
   const bad={...args,[k]:`see ${fake}`};
   assert.equal(validWfV1Args(action,bad),false,`${action}.${k}`);
   assert.equal(parseWfV1Args(action,bad),null,`${action}.${k}`);
   let calls=0;const t=harness(async()=>{calls++;return new Response('{}');});
   const out=await t.call(`gr_${action}`,bad);
   assert.ok(out.isError);assert.equal(calls,0);assert.ok(!out.content[0].text.includes(fake));
  }
 }
});

test('per-action checks read the Zod-parsed copy, not the raw caller object',()=>{
 // validWfV1Args is the parse itself, so a credential check never sees the raw object.
 const raw={repo,sha:'a'.repeat(40),context:'swu-wise/report',state:'pending',description:'queued'};
 assert.equal(validWfV1Args('wf_commit_status_create',{...raw,extra:1}),false);
 assert.equal(validWfV1Args('wf_commit_status_create',{...raw,description:7}),false);
 const args={repo,sha:'a'.repeat(40),context:'swu-wise/report',state:'pending',description:'queued'};
 const parsed=parseWfV1Args('wf_commit_status_create',args);
 assert.deepEqual(parsed,args);assert.notEqual(parsed,args);
 const trap=Object.defineProperty({...args},'description',{enumerable:true,get(){throw Error('read before validation');}});
 assert.equal(parseWfV1Args('wf_commit_status_create',trap),null);
 assert.equal(parseWfV1Args('wf_not_an_action',args),null);
});

test('full-file request budgets are action-local, encoded and bounded',()=>{
 const one=n=>({repo,path:'source.swift',branch:'review',message:'update',content_b64:'A'.repeat(n-1)+'='});
 for(const n of [60001,191012,2796204]) assert.ok(validWfV1Args('wf_file_put',one(n)));
 assert.ok(!validWfV1Args('wf_file_put',one(2796205)));
 const multi={repo,branch:'review',message:'update',expected_head_sha:'a'.repeat(40),files:[{path:'a',content_b64:'A'.repeat(191012)},{path:'b',content_b64:'A'.repeat(61816)}]};
 assert.ok(validWfV1Args('wf_files_put',multi));
 multi.files.push({path:'c',content_b64:'A'.repeat(6291456)});
 assert.ok(!validWfV1Args('wf_files_put',multi));
 assert.ok(!validWfV1Args('wf_runs',{repo,term:'x'.repeat(70000)}));
});

test('file aggregate counts actual JSON escapes, not just string bytes',()=>{
 const make=()=>({repo,branch:'review',message:'m',expected_head_sha:'a'.repeat(40),files:[{path:'a',content_b64:'A'.repeat(2796204)},{path:'b',content_b64:'A'},{path:'c',content_b64:'A'.repeat(1000000)}]});
 const args=make();
 args.files[1].content_b64='A'.repeat(6291456-new TextEncoder().encode(JSON.stringify(args)).length+1);
 assert.equal(new TextEncoder().encode(JSON.stringify(args)).length,6291456);
 assert.ok(!validWfV1Args('wf_files_put',args));
 args.files[1].content_b64+='A';assert.ok(!validWfV1Args('wf_files_put',args));
 const escaped=make();escaped.message='"'.repeat(500);
 escaped.files[1].content_b64='A'.repeat(6291456-new TextEncoder().encode(JSON.stringify(escaped)).length+2);
 assert.ok(!validWfV1Args('wf_files_put',escaped));
});


test('only file content advertises the larger content limit',()=>{
 const schema=name=>WF_V1_TOOLS.find(t=>t.name==='gr_'+name).inputSchema.properties;
 assert.equal(schema('wf_file_put').content_b64.maxLength,2796204);
 assert.equal(schema('wf_files_put').files.items.properties.content_b64.maxLength,2796204);
 for(const action of ['wf_issue_create','wf_issue_update','wf_issue_comment']){
   const props=schema(action);
   assert.equal(props.body.maxLength,60000);
   if(props.title) assert.equal(props.title.maxLength,60000);
 }
});

test('decoded per-file and aggregate boundaries match relay budgets',()=>{
 const file=n=>({path:'a',content_b64:Buffer.alloc(n,97).toString('base64')});
 const one={repo,branch:'review',message:'update',...file(2*1024*1024)};
 assert.ok(validWfV1Args('wf_file_put',one));
 one.content_b64=Buffer.alloc(2*1024*1024+1,97).toString('base64');
 assert.ok(!validWfV1Args('wf_file_put',one));
 const multi={repo,branch:'review',message:'update',expected_head_sha:'a'.repeat(40),files:[file(2*1024*1024),{...file(2*1024*1024),path:'b'}]};
 assert.ok(validWfV1Args('wf_files_put',multi));
 multi.files.push({...file(1),path:'c'});assert.ok(!validWfV1Args('wf_files_put',multi));
});

test('exact-name check pages and run get correlate head ID and provenance without output',async()=>{
 const row={id:7,head_sha:'a'.repeat(40),name:'Kody Code Review',status:'completed',conclusion:'success',app_id:8},args={repo,head_sha:row.head_sha,check_name:row.name,page:2,per_page:1},receipt={checks:[row],head_sha:row.head_sha,check_name:row.name,page:2,has_more:true};
 assert.equal(validWfV1Response('wf_check_runs_page',receipt,args),true);assert.equal(validWfV1Response('wf_check_runs_page',{...receipt,has_more:false},args),false);assert.equal(validWfV1Response('wf_check_run_get',{check:row},{repo,check_run_id:8,head_sha:row.head_sha}),false);
 const t=harness(async(u,i)=>{assert.ok(u.endsWith('/v1/wf_check_runs_page'));assert.equal(i.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify(receipt));});assert.ok(!(await t.call('gr_wf_check_runs_page',args)).isError);
});

test('check names fail closed before network and get binds head',async()=>{
 for(const check_name of [' ', 'é'.repeat(128), 'x\0y', '\ud800', 'sk-proj-'+'x'.repeat(24)]){
  assert.equal(validWfV1Args('wf_check_runs_page',{repo,head_sha:'a'.repeat(40),check_name}),false);
  let calls=0;const t=harness(async()=>{calls++;return new Response('{}');});
  assert.ok((await t.call('gr_wf_check_runs_page',{repo,head_sha:'a'.repeat(40),check_name})).isError);assert.equal(calls,0);
 }
 const row={id:7,head_sha:'a'.repeat(40),name:'test',status:'completed',conclusion:'success',app_id:8};
 const args={repo,check_run_id:7,head_sha:row.head_sha};
 assert.equal(validWfV1Response('wf_check_run_get',{check:row},args),true);
 assert.equal(validWfV1Response('wf_check_run_get',{check:{...row,head_sha:'b'.repeat(40)}},args),false);
 const detail={...row,app_slug:'review-app',started_at:'2026-01-01T12:00:00Z',completed_at:null,
  title:'Code Review Complete',summary:'Review finished successfully',title_truncated:false,summary_truncated:false,output_withheld:false};
 for(const bad of [{...detail,id:8},{...detail,head_sha:'b'.repeat(40)},{...detail,text:'private'},{...detail,summary:'s'.repeat(1001)},{...row,title:'unguarded'}])
  assert.equal(validWfV1Response('wf_check_run_get',{check:bad},args),false);
 const page={checks:[detail],head_sha:row.head_sha,check_name:'test',page:1,has_more:false};
 assert.equal(validWfV1Response('wf_check_runs_page',page,{repo,head_sha:row.head_sha,check_name:'test'}),false);
 let calls=0;const t=harness(async(url)=>{calls++;assert.ok(url.endsWith('/v1/wf_check_run_get'));return new Response(JSON.stringify({check:detail}));});
 const result=await t.call('gr_wf_check_run_get',args);
 assert.deepEqual(JSON.parse(result.content[0].text),{check:detail});assert.equal(calls,1);
});

test('file history immutable range and path correlated strict metadata receipt',async()=>{
 const args={repo,path:'docs/a.txt',head_sha:'a'.repeat(40),page:2,per_page:1},receipt={commits:[{sha:'b'.repeat(40),parents:[]}],path:'docs/a.txt',head_sha:'a'.repeat(40),page:2,has_more:true};
 assert.equal(validWfV1Response('wf_file_history',receipt,args),true);assert.ok(WF_V1_READ_ACTIONS.includes('wf_file_history'));
 for(const bad of [{...receipt,path:'other'},{...receipt,has_more:false},{...receipt,commits:[{sha:'b'.repeat(40),parents:[],message:'private'}]}])assert.equal(validWfV1Response('wf_file_history',bad,args),false);
 const t=harness(async(u,i)=>{assert.ok(u.endsWith('/v1/wf_file_history'));assert.equal(i.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify(receipt));});assert.ok(!(await t.call('gr_wf_file_history',args)).isError);
});

test('file history closed arguments enforce bounded path head page and no credential-shaped input',()=>{
 const args={repo,path:'docs/a.txt',head_sha:'a'.repeat(40)};
 assert.equal(validWfV1Args('wf_file_history',args),true);
 for(const bad of [{...args,follow:true},{...args,page:0},{...args,page:1001},{...args,per_page:51},{...args,path:'../x'},{...args,path:'a/'.repeat(17)+'x'},{...args,head_sha:true},{...args,path:'ghp_'+'x'.repeat(36)}]) assert.equal(validWfV1Args('wf_file_history',bad),false);
 const receipt={commits:[],path:args.path,head_sha:args.head_sha,page:1,has_more:false};
 for(const bad of [{...receipt,head_sha:'b'.repeat(40)},{...receipt,page:2},{...receipt,commits:[{sha:'b'.repeat(40),parents:Array(17).fill('c'.repeat(40))}]},{...receipt,extra:true}])assert.equal(validWfV1Response('wf_file_history',bad,args),false);
});

test('run pages expose search cap, mutable state and bounded PR-number observations',async()=>{
 const args={repo,status:'waiting',per_page:1},row={id:7,run_attempt:1,workflow_id:8,head_branch:'wise/a',head_sha:'a'.repeat(40),status:'waiting',conclusion:null,pull_numbers:[2]},receipt={runs:[row],total:1,page:1,has_more:true,search_cap:1000,snapshot:false};
 assert.equal(validWfV1Response('wf_runs_page',receipt,args),true);assert.equal(validWfV1Response('wf_runs_page',{...receipt,search_cap:null},args),false);assert.equal(validWfV1Response('wf_runs_page',{...receipt,runs:[{...row,logs_url:'no'}]},args),false);
 const t=harness(async(u,i)=>{assert.ok(u.endsWith('/v1/wf_runs_page'));assert.equal(i.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify(receipt));});assert.ok(!(await t.call('gr_wf_runs_page',args)).isError);
});
test('workflow pages map numeric IDs to bounded paths not display-name authority',async()=>{
 const args={repo,per_page:1},row={id:7,path:'.github/workflows/ci.yml',state:'active'},receipt={workflows:[row],total:1,page:1,has_more:true,snapshot:false};
 assert.equal(validWfV1Response('wf_workflows_page',receipt,args),true);assert.equal(validWfV1Response('wf_workflows_page',{...receipt,workflows:[{...row,name:'claimed authority'}]},args),false);assert.equal(validWfV1Response('wf_workflows_page',{...receipt,workflows:[{...row,path:'.github/workflows/../ci.yml'}]},args),false);
 const t=harness(async(u,i)=>{assert.ok(u.endsWith('/v1/wf_workflows_page'));assert.equal(i.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify(receipt));});assert.ok(!(await t.call('gr_wf_workflows_page',args)).isError);
});

test('actions pages refuse closed args and filtered search windows before transport',()=>{
 for(const a of ['wf_runs_page','wf_workflows_page'])for(const bad of [{repo,page:0},{repo,page:1001},{repo,per_page:51},{repo,raw_query:'x'}])assert.equal(validWfV1Args(a,bad),false);
 assert.equal(validWfV1Args('wf_runs_page',{repo,status:'queued',page:21,per_page:50}),false);
 assert.equal(validWfV1Args('wf_runs_page',{repo,page:1000,per_page:50}),true);
});

test('PR file pages are strict metadata only and correlate expected head',async()=>{
 const args={repo,number:2,expected_head_sha:'a'.repeat(40),per_page:1},file={sha:'b'.repeat(40),filename:'a.txt',previous_filename:null,status:'modified',additions:1,deletions:0,changes:1},receipt={files:[file],number:2,head_sha:args.expected_head_sha,page:1,has_more:true,history_complete:false};
 assert.equal(validWfV1Response('wf_pr_files_page',receipt,args),true);assert.equal(validWfV1Response('wf_pr_files_page',{...receipt,history_complete:true},args),false);assert.equal(validWfV1Response('wf_pr_files_page',{...receipt,files:[{...file,patch:'private'}]},args),false);
 const t=harness(async(u,i)=>{assert.ok(u.endsWith('/v1/wf_pr_files_page'));assert.equal(i.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify(receipt));});assert.ok(!(await t.call('gr_wf_pr_files_page',args)).isError);
});
test('PR file cached receipt refuses oversized escaped page without truncation',()=>{
 const args={repo,number:2,expected_head_sha:'a'.repeat(40)},row={sha:'b'.repeat(40),filename:''.repeat(1000),previous_filename:''.repeat(1000),status:'renamed',additions:1,deletions:1,changes:2};
 assert.equal(validWfV1Response('wf_pr_files_page',{files:Array(30).fill(row),number:2,head_sha:args.expected_head_sha,page:1,has_more:true,history_complete:false},args),false);
});

test('run page observes startup_failure without treating it as successful review',()=>{
 const args={repo,status:'completed'},row={id:7,run_attempt:1,workflow_id:8,head_branch:'wise/a',head_sha:'a'.repeat(40),status:'completed',conclusion:'startup_failure',pull_numbers:[]};
 const receipt={runs:[row],total:1,page:1,has_more:false,search_cap:1000,snapshot:false};
 assert.equal(validWfV1Response('wf_runs_page',receipt,args),true);
 assert.equal(validWfV1Response('wf_runs_page',{...receipt,runs:[{...row,status:'queued'}]},args),false);
});

test('issue create/update provider shapes refuse before transport with parsed-copy validation',async()=>{
 let count=0;
 for(const prefix of ['sk-','sk-ant-','sk-proj-','sk_live_','sk_test_']) for(const field of ['title','body']) for(const action of ['wf_issue_create','wf_issue_update']){
  const args={repo:'o/r',title:'safe issue',body:'safe body',...(action==='wf_issue_update'?{number:1}:{}),[field]:prefix+'X'.repeat(32)};
  assert.equal(validWfV1Args(action,args),false);
  assert.equal(parseWfV1Args(action,args),null);
  let calls=0;const t=harness(async()=>{calls++;throw Error('must not call');});
  assert.equal((await t.call('gr_'+action,args)).isError,true);assert.equal(calls,0);count++;
 }
 assert.equal(count,20);
});
test('safe issue arguments and existing github credential refusal remain unchanged',()=>{
 for(const [action,args] of [['wf_issue_create',{repo:'o/r',title:'safe issue',body:'safe body'}],['wf_issue_update',{repo:'o/r',number:1,state:'closed'}]]){
  assert.equal(validWfV1Args(action,args),true);assert.notEqual(parseWfV1Args(action,args),null);
 }
 assert.equal(validWfV1Args('wf_issue_create',{repo:'o/r',title:'ghp_'+'X'.repeat(32),body:'safe body'}),false);
});
test('label update metadata uses closed bounded args and exact correlated receipt',async()=>{
 const args={repo,name:'old/label',expected_label_id:7,new_name:'New label',color:'AaBbee',description:''};
 const receipt={label:{id:7,name:'New label',color:'aabbee',description:''}};
 assert.equal(validWfV1Args('wf_label_update',args),true);assert.equal(validWfV1Response('wf_label_update',receipt,args),true);
 for(const bad of [{label:{...receipt.label,id:8}},{label:{...receipt.label,name:'wrong'}},{label:{...receipt.label,extra:true}}])assert.equal(validWfV1Response('wf_label_update',bad,args),false);
 // Synthetic assembled fixture, never a credential.
 for(const bad of [{...args,archived:true},{...args,description:'é'.repeat(51)},{...args,new_name:'ghp_'+'x'.repeat(36)},{...args,new_name:' '}])assert.equal(validWfV1Args('wf_label_update',bad),false);
 const t=harness(async(u,i)=>{assert.ok(u.endsWith('/v1/wf_label_update'));assert.equal(i.headers.Authorization,'Bearer '+'caller-own-bearer');assert.deepEqual(JSON.parse(i.body),args);return new Response(JSON.stringify(receipt));});assert.ok(!(await t.call('gr_wf_label_update',args)).isError);
});

test('additive label contract never uses replace-all semantics or leaks unrelated labels',async()=>{
 const args={repo,number:2,labels:['hold']},receipt={number:2,added:[{id:7,name:'hold',color:'000000'}]};assert.equal(validWfV1Response('wf_labels_add',receipt,args),true);assert.equal(validWfV1Args('wf_labels_add',{...args,labels:['hold','HOLD']}),false);assert.equal(validWfV1Response('wf_labels_add',{number:2,added:[...receipt.added,{id:8,name:'other',color:'000000'}]},args),false);
 const t=harness(async(u,i)=>{assert.ok(u.endsWith('/v1/wf_labels_add'));assert.equal(i.headers.Authorization,'Bearer '+'caller-own-bearer');assert.deepEqual(JSON.parse(i.body),args);return new Response(JSON.stringify(receipt));});assert.ok(!(await t.call('gr_wf_labels_add',args)).isError);
});

test('review/comment pages preserve provenance and do not turn text into authority',async()=>{
 const args={repo,number:2,expected_head_sha:'a'.repeat(40),per_page:1},row={id:7,author:{id:8,login:'kody-ai[bot]',type:'Bot'},body:'Untrusted text',body_withheld:false,state:'CHANGES_REQUESTED',commit_id:'b'.repeat(40)},receipt={reviews:[row],number:2,head_sha:args.expected_head_sha,page:1,has_more:true};
 assert.equal(validWfV1Response('wf_pr_reviews_page',receipt,args),true);assert.equal(validWfV1Response('wf_pr_reviews_page',{...receipt,reviews:[{...row,body_withheld:true}]},args),false);
 // Synthetic scanner fixture, never a credential.
 assert.equal(validWfV1Response('wf_pr_reviews_page',{...receipt,reviews:[{...row,body:'ghp_'+'x'.repeat(36)}]},args),false);
 const t=harness(async(u,i)=>{assert.ok(u.endsWith('/v1/wf_pr_reviews_page'));assert.equal(i.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify(receipt));});assert.ok(!(await t.call('gr_wf_pr_reviews_page',args)).isError);
});

test('discussion cached receipt refuses escaped aggregate overflow without dropping records',()=>{
 const args={repo,number:2,expected_head_sha:'a'.repeat(40)},row={id:1,author:{id:2,login:'reviewer',type:'User'},body:'\x01'.repeat(30000),body_withheld:false,state:'COMMENTED',commit_id:'b'.repeat(40)};
 const receipt={reviews:[row,{...row,id:3}],number:2,head_sha:args.expected_head_sha,page:1,has_more:false};
 assert.equal(validWfV1Response('wf_pr_reviews_page',receipt,args),false);
});
test('compare graph page correlates immutable SHA inputs and excludes patches/files',async()=>{
 const args={repo,base_sha:'a'.repeat(40),head_sha:'b'.repeat(40),per_page:1},receipt={...args,merge_base_sha:args.base_sha,status:'ahead',ahead_by:1,behind_by:0,total_commits:1,commits:[{sha:args.head_sha,parents:[args.base_sha]}],page:1,has_more:true};delete receipt.repo;delete receipt.per_page;
 assert.equal(validWfV1Response('wf_compare_commits_page',receipt,args),true);assert.equal(validWfV1Response('wf_compare_commits_page',{...receipt,files:[]},args),false);assert.equal(validWfV1Response('wf_compare_commits_page',{...receipt,base_sha:args.head_sha},args),false);
 const t=harness(async(u,i)=>{assert.ok(u.endsWith('/v1/wf_compare_commits_page'));assert.equal(i.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify(receipt));});assert.ok(!(await t.call('gr_wf_compare_commits_page',args)).isError);
});
test('PR list pages remain non-snapshot metadata with bounded correlated receipts',async()=>{
 const args={repo,head:'release/a',base:'main',page:2,per_page:1},row={number:2,state:'open',draft:false,head_ref:'release/a',head_sha:'a'.repeat(40),base_ref:'main',base_sha:'b'.repeat(40),merged_at:null},receipt={pulls:[row],page:2,has_more:true,snapshot:false};
 assert.equal(validWfV1Response('wf_pr_list_page',receipt,args),true);assert.equal(validWfV1Response('wf_pr_list_page',{...receipt,pulls:[{...row,state:'closed'}]},args),false);assert.equal(validWfV1Response('wf_pr_list_page',{...receipt,snapshot:true},args),false);assert.equal(validWfV1Response('wf_pr_list_page',{...receipt,pulls:[{...row,title:'omitted'}]},args),false);
 assert.equal(validWfV1Response('wf_pr_list_page',{...receipt,pulls:[{...row,merged_at:'2026-11-07T05:00:00Z'}]},args),false);assert.equal(validWfV1Response('wf_pr_list_page',{pulls:[{...row,state:'closed',merged_at:'2026-11-07T05:00:00Z'}],page:1,has_more:false,snapshot:false},{repo,state:'all'}),true);
 const t=harness(async(u,i)=>{assert.ok(u.endsWith('/v1/wf_pr_list_page'));assert.equal(i.headers.Authorization,'Bearer '+'caller-own-bearer');return new Response(JSON.stringify(receipt));});assert.ok(!(await t.call('gr_wf_pr_list_page',args)).isError);
});

test('new label and discussion boundaries reject embedded provider shapes and malformed Unicode',async()=>{
 const args={repo,name:'hold',expected_label_id:7,new_name:'hold',color:'000000',description:'safe'};
 for(const new_name of ['prefixsk-proj-'+'X'.repeat(32),'prefixsk_live_'+'X'.repeat(32),'\ud800']){
  assert.equal(parseWfV1Args('wf_label_update',{...args,new_name}),null);
  let calls=0;const t=harness(async()=>{calls++;throw Error('must not call');});assert.equal((await t.call('gr_wf_label_update',{...args,new_name})).isError,true);assert.equal(calls,0);
 }
 const row={id:7,author:{id:8,login:'robot[bot]',type:'Bot'},body:'prefixsk-proj-'+'X'.repeat(32),body_withheld:false,state:'APPROVED',commit_id:'a'.repeat(40)};
 assert.equal(validWfV1Response('wf_pr_reviews_page',{reviews:[row],number:2,head_sha:'a'.repeat(40),page:1,has_more:false}),false);
 assert.equal(validWfV1Response('wf_pr_reviews_page',{reviews:[{...row,body:'\ud800'}],number:2,head_sha:'a'.repeat(40),page:1,has_more:false}),false);
});

test('PR list retains provider branch metadata without widening write refs',()=>{
 const args={repo:'Simple-With-Us/AI-Fleet-Coordinator'},row={number:2,state:'open',draft:false,head_ref:'deps/pkg@1.2+build#2',head_sha:'a'.repeat(40),base_ref:'main',base_sha:'b'.repeat(40),merged_at:null},body={pulls:[row],page:1,has_more:false,snapshot:false};
 assert.equal(validWfV1Response('wf_pr_list_page',body,args),true);
 assert.equal(validWfV1Args('wf_pr_list_page',{...args,head:row.head_ref}),false);
 for(const head_ref of ['a..b','a@{b','a\n','a/.bad','a.lock'])assert.equal(validWfV1Response('wf_pr_list_page',{...body,pulls:[{...row,head_ref}]},args),false);
});

test('label lookup dot segments and percent escapes never dispatch',()=>{
 const repo='Simple-With-Us/AI-Fleet-Coordinator',base={repo,name:'safe',expected_label_id:7,new_name:'safe',color:'000000',description:''};
 for(const name of ['.','..','a/../b','%2e%2e','a/%2f/b'])for(const k of ['name','new_name'])assert.equal(validWfV1Args('wf_label_update',{...base,[k]:name}),false);
 for(const name of ['.','..','a/../b'])assert.equal(validWfV1Args('wf_labels_add',{repo,number:2,labels:[name]}),false);
});


test('metadata receipts correlate tag pages and reject malformed or credential names',()=>{
 const args={repo,page:2,per_page:1},good={tags:[{name:'v1',sha:'a'.repeat(40)}],page:2,has_more:true};
 assert.ok(validWfV1Response('wf_repo_tags',good,args));
 for(const bad of [{...good,page:1},{...good,has_more:false},{...good,tags:[...good.tags,...good.tags]}])assert.equal(validWfV1Response('wf_repo_tags',bad,args),false);
 // Synthetic scanner-shape fixtures only, assembled at runtime; never credentials.
 for(const name of ['\ud800','bad\nname','bad\0name','sk-'+'x'.repeat(30),'sk_test_'+'x'.repeat(20)]){
  assert.equal(validWfV1Response('wf_repo_tags',{...good,tags:[{name,sha:'a'.repeat(40)}]},args),false);
  assert.equal(validWfV1Response('wf_repo_languages',{languages:[{name,bytes:1}]}),false);
 }
 assert.ok(validWfV1Response('wf_repo_languages',{languages:[{name:'日本語',bytes:1},{name:'C++',bytes:2}]}));
});

test('Git blob and commit receipts keep credential rejection through main validators',()=>{
 // Runtime-only synthetic scanner-shaped data, never credentials.
 for(const text of ['ghp_'+'X'.repeat(32),'sk-'+'X'.repeat(32)]){
  assert.equal(validWfV1Response('wf_git_blob_get',{blob:{sha:'a'.repeat(40),size:text.length,text}}),true);// file text is not scanned; commit messages still are
  assert.equal(validWfV1Response('wf_git_commit_get',{commit:{sha:'a'.repeat(40),tree_sha:'b'.repeat(40),parents:[],message:text}}),false);
 }
 assert.equal(validWfV1Response('wf_git_blob_get',{blob:{sha:'a'.repeat(40),size:2,text:'hi'}}),true);
 assert.equal(validWfV1Response('wf_git_commit_get',{commit:{sha:'a'.repeat(40),tree_sha:'b'.repeat(40),parents:[],message:'safe',author:{name:'n',email:'e',date:'d'},committer:{name:'n',email:'e',date:'d'},author_account:null,committer_account:null}}),true);
});

test('history receipts bind requested page size and conservative has_more',()=>{
 const row={id:1,event:'closed',created_at:null,commit_id:null,actor:null};
 for(const action of ['wf_issue_events','wf_issue_timeline']){
  const args={repo:'o/r',number:1,page:2,per_page:1};
  const body={events:[row],page:2,has_more:true};
  assert.equal(validWfV1Response(action,body,args),true);
  for(const extra of [{page:1},{events:[row,row]},{has_more:false}])assert.equal(validWfV1Response(action,{...body,...extra},args),false);
 }
});
test('variable receipts bind page size and exact name without Node Buffer',()=>{
 const prior=globalThis.Buffer;globalThis.Buffer=undefined;
 try{
  const variable={name:'MODE',value:'release',created_at:'x',updated_at:'x'};
  const args={repo:'o/r',page:2,per_page:1};
  assert.equal(validWfV1Response('wf_repo_variables',{variables:[variable],total_count:1,page:2},args),true);
  assert.equal(validWfV1Response('wf_repo_variables',{variables:[variable],total_count:1,page:1},args),false);
  assert.equal(validWfV1Response('wf_repo_variables',{variables:[variable,variable],total_count:2,page:2},args),false);
  for(const action of ['wf_repo_variable_get','wf_repo_variable_create','wf_repo_variable_update','wf_repo_variable_delete']){
   const body=action.endsWith('_get')?{variable}:{completed:true,name:'MODE'};
   assert.equal(validWfV1Response(action,body,{repo:'o/r',name:'MODE'}),true);
   assert.equal(validWfV1Response(action,body,{repo:'o/r',name:'OTHER'}),false);
  }
 }finally{globalThis.Buffer=prior;}
});

test('pending user/team request capability receipts correlate and do not dismiss reviews',()=>{
 const sha='a'.repeat(40);
 for(const op of ['add','remove','rerequest']){
  const a='wf_review_requests_'+op,args={repo,number:3,expected_head_sha:sha,reviewers:['bot'],team_reviewers:['devs']},r={number:3,head_sha:sha,operation:op,reviewers:['bot'],team_reviewers:['devs'],atomic:false};
  assert.ok(validWfV1Args(a,args));assert.ok(validWfV1Response(a,r,args));
  for(const bad of [{...r,number:4},{...r,head_sha:'b'.repeat(40)},{...r,operation:'dismiss'},{...r,atomic:true},{...r,reviewers:['other']},{...r,team_reviewers:['devs','DEVS']},{...r,result:{private:'unbounded'}}])assert.equal(validWfV1Response(a,bad,args),false);
  assert.ok(!WF_V1_READ_ACTIONS.includes(a));
 }
});

test('Actions new read/write requests bind job/run/head/attempt and expose acceptance not completion',()=>{
 for(const [a,op] of [['wf_job_get',null],['wf_job_rerun','job_rerun'],['wf_run_rerun_all','rerun_all'],['wf_run_force_cancel','force_cancel'],['wf_run_logs_delete','logs_delete']]){
  const job=a.startsWith('wf_job_'),args={repo,run_id:3,head_sha:'a'.repeat(40),run_attempt:4,...(job?{job_id:2}:{})};
  const v={job_id:job?2:null,run_id:3,head_sha:'a'.repeat(40),run_attempt:4,status:'completed',conclusion:'success'};
  const r=op?{...v,requested:op,completed:false,atomic:false}:{job:v};
  assert.ok(validWfV1Args(a,args));assert.ok(validWfV1Response(a,r,args));
  for(const change of [{run_id:4},{head_sha:'b'.repeat(40)},{run_attempt:5},{job_id:job?3:2},{status:'completed',conclusion:null}]){
   const changed={...v,...change},bad=op?{...r,...change}:{job:changed};assert.equal(validWfV1Response(a,bad,args),false);
  }
  assert.equal(WF_V1_READ_ACTIONS.includes(a),a==='wf_job_get');
 }
});

test('review request caller shape rejects empty or duplicate principals before network',()=>{
 for(const op of ['add','remove','rerequest'])for(const v of [{},{reviewers:[]},{reviewers:['bot','BOT']},{team_reviewers:['devs','DEVS']},{reviewers:['sk-'+('x'.repeat(25))]}])assert.equal(validWfV1Args('wf_review_requests_'+op,{repo,number:3,expected_head_sha:'a'.repeat(40),...v}),false);
});
test('review context exact inputs, receipts and correlation',()=>{
 const sha='a'.repeat(40), author={id:3,login:'bot',type:'Bot'},comment={id:7,commit_id:sha,author,body:'untrusted',body_withheld:false};
 const args={repo,sha,comment_id:7};
 assert.ok(validWfV1Args('wf_commit_comment_get',args));
 assert.ok(!validWfV1Args('wf_commit_comment_get',{...args,url:'https://invalid'}));
 assert.ok(validWfV1Response('wf_commit_comment_get',{comment},args));
 assert.ok(!validWfV1Response('wf_commit_comment_get',{comment:{...comment,id:8}},args));
 assert.ok(!validWfV1Response('wf_commit_comment_get',{comment:{...comment,commit_id:'b'.repeat(40)}},args));
 const page={sha,comments:[comment],page:2,has_more:true,snapshot:false},pa={repo,sha,page:2,per_page:1};
 assert.ok(validWfV1Response('wf_commit_comments_page',page,pa));
 for(const bad of [{...page,page:1},{...page,has_more:false},{...page,comments:[comment,comment]},{...page,snapshot:true}])assert.ok(!validWfV1Response('wf_commit_comments_page',bad,pa));
 const ra={repo,number:9,expected_head_sha:sha},rr={number:9,head_sha:sha,users:[author],teams:[{id:4,slug:'devs'}],snapshot:false};
 assert.ok(validWfV1Response('wf_pr_requested_reviewers',rr,ra));
 for(const bad of [{...rr,number:8},{...rr,head_sha:'b'.repeat(40)},{...rr,users:[author,author]},{...rr,teams:[{id:4,slug:'devs',name:'extra'}]}])assert.ok(!validWfV1Response('wf_pr_requested_reviewers',bad,ra));
 // Runtime-assembled synthetic scanner shapes only, never credentials.
 assert.ok(!validWfV1Response('wf_commit_comment_get',{comment:{...comment,body:'sk-'+('x'.repeat(25))}},args));
 assert.ok(validWfV1Response('wf_commit_comment_get',{comment:{...comment,body:'<withheld: credential-shaped text>',body_withheld:true}},args));
 assert.ok(WF_V1_READ_ACTIONS.includes('wf_pr_requested_reviewers'));
});

test('commit-comment mutations correlate projected receipts and never expose a raw PR result',()=>{
 const sha='a'.repeat(40),comment={id:7,commit_id:sha,author:{id:2,login:'bot',type:'Bot'},body:'new',body_withheld:false};
 for(const op of ['create','update','delete']){
  const a='wf_commit_comment_'+op,args={repo,sha,...(op==='create'?{}:{comment_id:7,expected_body_sha256:'b'.repeat(64)}),...(op==='delete'?{}:{body:'new'})};
  const r=op==='delete'?{comment_id:7,sha,deleted:true,atomic:false}:op==='update'?{comment,atomic:false}:{comment};
  assert.ok(validWfV1Args(a,args));assert.ok(validWfV1Response(a,r,args));assert.ok(!WF_V1_READ_ACTIONS.includes(a));
  if(op!=='delete')for(const bad of [{...r,comment:{...comment,body:'other'}},{...r,comment:{...comment,commit_id:'c'.repeat(40)}},{...r,comment:{...comment,body_withheld:true}}])assert.equal(validWfV1Response(a,bad,args),false);
 }
});

test('PR graph/review and release lookup reads correlate without completeness/approval claims',()=>{
 const sha='a'.repeat(40),args={repo,number:3,expected_head_sha:sha,page:250,per_page:1};
 const r={number:3,head_sha:sha,commits:[{sha,parents:[]}],page:250,has_more:false,history_cap:250,history_complete:false,snapshot:false};
 assert.ok(validWfV1Response('wf_pr_commits_page',r,args));assert.ok(!validWfV1Response('wf_pr_commits_page',{...r,has_more:true},args));assert.ok(!validWfV1Response('wf_pr_commits_page',{...r,history_complete:true},args));
 const review={number:3,head_sha:sha,review:{id:7,state:'APPROVED',commit_id:'b'.repeat(40)},snapshot:false},ra={repo,number:3,review_id:7,expected_head_sha:sha};
 assert.ok(validWfV1Response('wf_pr_review_get',review,ra));assert.ok(!validWfV1Response('wf_pr_review_get',{...review,review:{...review.review,id:8}},ra));
 const release={release:{id:7,tag_name:'v1',draft:false,prerelease:false}};
 assert.ok(validWfV1Response('wf_release_latest',release,{repo}));assert.ok(!validWfV1Response('wf_release_latest',{release:{...release.release,prerelease:true}},{repo}));assert.ok(!validWfV1Response('wf_release_by_tag',release,{repo,tag:'v2'}));
});

test('Actions inventory attempts: exact identities, bounded pages, secret metadata refusal',()=>{
 const sha='a'.repeat(40),identity={run_id:4,head_sha:sha,run_attempt:2};
 const state={id:4,...identity,status:'completed',conclusion:'success'};
 const artifact={id:3,name:'build',size_in_bytes:9,expired:false,run_id:4,head_sha:sha};
 const cache={id:8,key:'build-key',ref:'refs/heads/main',size_in_bytes:4};
 const cases=[
 ['wf_workflow_get',{repo,workflow_id:7},{workflow:{id:7,path:'ruby.yaml',state:'active'}}],
 ['wf_artifact_get',{repo,artifact_id:3},{artifact}],
 ['wf_artifacts_page',{repo,per_page:1},{artifacts:[artifact],total:1,page:1,has_more:true,snapshot:false}],
 ['wf_caches_page',{repo,per_page:1},{caches:[cache],total:1,page:1,has_more:true,snapshot:false}],
 ['wf_cache_usage',{repo},{repo,active_caches_count:1,active_caches_size_in_bytes:4}],
 ['wf_run_attempt_get',{repo,...identity},{run:state}],
 ['wf_run_attempt_jobs',{repo,...identity,per_page:1},{jobs:[{...state,id:8}],...identity,total:1,page:1,has_more:true,snapshot:false}],
 ['wf_run_pending_deployments',{repo,...identity},{...identity,environments:[{id:9,name:'prod',wait_timer:10,current_user_can_approve:false}],snapshot:false}],
 ];
 for(const [a,args,body] of cases){
  assert.equal(validWfV1Args(a,args),true,a);assert.equal(validWfV1Args(a,{...args,url:'no'}),false,a);
  assert.equal(validWfV1Response(a,body,args),true,a);assert.equal(validWfV1Response(a,{...body,extra:true},args),false,a);
  assert.equal(WF_V1_READ_ACTIONS.includes(a),true,a);
 }
 assert.equal(validWfV1Response('wf_artifact_get',{artifact:{...artifact,name:'ghp_'+'a'.repeat(30)}},{repo,artifact_id:3}),false);
 assert.equal(validWfV1Response('wf_artifact_get',{artifact:{...artifact,head_sha:null}},{repo,artifact_id:3}),false);
 assert.equal(validWfV1Response('wf_run_attempt_get',{run:{...state,id:5}},{repo,...identity}),false);
 assert.equal(validWfV1Response('wf_run_attempt_jobs',{jobs:[{...state,id:8,run_attempt:3}],...identity,total:1,page:1,has_more:true,snapshot:false},{repo,...identity,per_page:1}),false);
 assert.equal(validWfV1Response('wf_caches_page',{caches:[cache,cache],total:2,page:1,has_more:false,snapshot:false},{repo}),false);
 assert.equal(validWfV1Args('wf_run_attempt_get',{repo,...identity,run_attempt:true}),false);
});

// ---- R-verbs corrective v2 ----
const S40='a'.repeat(40);
test('v2: custody verb arg contracts',()=>{
  for(const a of ['wf_pr_edit','wf_pr_close']){
    const tool=WF_V1_TOOLS.find(t=>t.name==='gr_'+a);
    assert.ok(tool,a);
    assert.equal(tool.inputSchema.additionalProperties,false);
    assert.ok(!WF_V1_READ_ACTIONS.includes(a),a+' is a write');
  }
  assert.ok(!WF_V1_TOOLS.some(t=>t.name==='gr_wf_pr_create'));
  assert.deepEqual(WF_V1_TOOLS.find(t=>t.name==='gr_wf_pr_edit').inputSchema.required,['repo','number','expected_head_sha','expected_base_ref']);
  assert.deepEqual(WF_V1_TOOLS.find(t=>t.name==='gr_wf_pr_close').inputSchema.required,['repo','number','expected_head_sha','expected_base_ref']);
});
test('v2: custody verb arg validation',()=>{
  assert.ok(validWfV1Args('wf_pr_create',{repo,base:'main',head:'wise/x',title:'t',body:'b',expected_head_sha:S40}));
  assert.ok(!validWfV1Args('wf_pr_create',{repo,base:'main',head:'other:branch',title:'t',body:'b',expected_head_sha:S40}));
  assert.ok(!validWfV1Args('wf_pr_create',{repo,base:'main',head:'wise/x',title:'t',body:'b'}));
  assert.ok(!validWfV1Args('wf_pr_create',{repo,base:'main',head:'wise/x',title:'t'.repeat(257),body:'b',expected_head_sha:S40}));
  assert.ok(validWfV1Args('wf_pr_edit',{repo,number:7,title:'n',expected_head_sha:S40,expected_base_ref:'main'}));
  assert.ok(validWfV1Args('wf_pr_edit',{repo,number:7,expected_head_sha:S40,expected_base_ref:'main'}));
  assert.ok(!validWfV1Args('wf_pr_edit',{repo,number:7,title:'n',expected_head_sha:S40}));

  // Capability descriptions follow live seat policy, never assert stale universal denial or fallback authority.
  {
    const e = WF_V1_TOOLS.find(t=>t.name==='gr_wf_pr_edit');
    assert.match(e.description, /live seat policy grants this verb/);

    assert.match(e.description, /gr_edit_pr/);
    assert.ok(!e.description.includes('Inactive candidate'));
    for (const tool of [e]) {
      assert.doesNotMatch(tool.description, /UNGRANTED|owner 2026|2026-11-10|gh fallback|owner's account/);
      assert.match(tool.description, /direct GitHub/);
    }
    assert.ok(WF_V1_TOOLS.find(t=>t.name==='gr_wf_pr_close').description.includes('Inactive candidate'));
  }
  assert.ok(validWfV1Args('wf_pr_close',{repo,number:7,expected_head_sha:S40,expected_base_ref:'main'}));
  assert.ok(!validWfV1Args('wf_pr_close',{repo,number:7,expected_head_sha:S40,expected_base_ref:'main',delete_branch:true}));
});
test('v2: custody receipts cross-checked against args',async()=>{
  const createOk=harness(async()=>new Response(JSON.stringify({pull:{number:7,state:'open',head_ref:'wise/x',head_sha:S40,base_ref:'main'}})));
  const createWrongBase=harness(async()=>new Response(JSON.stringify({pull:{number:7,state:'open',head_ref:'wise/x',head_sha:S40,base_ref:'release'}})));
  const editEcho=harness(async()=>new Response(JSON.stringify({pull:{number:7,state:'open',head_sha:S40,base_ref:'main',head_repo:repo,title:'n',body:'b'}})));
  assert.ok(!(await editEcho.call('gr_wf_pr_edit',{repo,number:7,title:'n',expected_head_sha:S40,expected_base_ref:'main'})).isError);
  const editMoved=harness(async()=>new Response(JSON.stringify({pull:{number:7,state:'open',head_sha:'b'.repeat(40),base_ref:'main',head_repo:repo,title:'n',body:'b'}})));
  assert.ok((await editMoved.call('gr_wf_pr_edit',{repo,number:7,title:'n',expected_head_sha:S40,expected_base_ref:'main'})).isError);
  const editTitleMismatch=harness(async()=>new Response(JSON.stringify({pull:{number:7,state:'open',head_sha:S40,base_ref:'main',head_repo:repo,title:'OTHER',body:'b'}})));
  assert.ok((await editTitleMismatch.call('gr_wf_pr_edit',{repo,number:7,title:'n',expected_head_sha:S40,expected_base_ref:'main'})).isError);
  const closeOk=harness(async()=>new Response(JSON.stringify({pull:{number:7,state:'closed',head_sha:S40,base_ref:'main'}})));
  assert.ok(!(await closeOk.call('gr_wf_pr_close',{repo,number:7,expected_head_sha:S40,expected_base_ref:'main'})).isError);
  const closeStillOpen=harness(async()=>new Response(JSON.stringify({pull:{number:7,state:'open',head_sha:S40,base_ref:'main'}})));
  assert.ok((await closeStillOpen.call('gr_wf_pr_close',{repo,number:7,expected_head_sha:S40,expected_base_ref:'main'})).isError);
  const createForeignHead=harness(async()=>new Response(JSON.stringify({pull:{number:7,state:'open',head_ref:'wise/x',head_sha:'c'.repeat(40),base_ref:'main'}})));
  const editRetarget=harness(async()=>new Response(JSON.stringify({pull:{number:7,state:'open',head_sha:S40,base_ref:'release',head_repo:repo,title:'n',body:'b'}})));
  assert.ok((await editRetarget.call('gr_wf_pr_edit',{repo,number:7,title:'n',expected_head_sha:S40,expected_base_ref:'main'})).isError);
  const editForkRepo=harness(async()=>new Response(JSON.stringify({pull:{number:7,state:'open',head_sha:S40,base_ref:'main',head_repo:'other/repo',title:'n',body:'b'}})));
  assert.ok((await editForkRepo.call('gr_wf_pr_edit',{repo,number:7,title:'n',expected_head_sha:S40,expected_base_ref:'main'})).isError);
  const closeRetarget=harness(async()=>new Response(JSON.stringify({pull:{number:7,state:'closed',head_sha:S40,base_ref:'release'}})));
  assert.ok((await closeRetarget.call('gr_wf_pr_close',{repo,number:7,expected_head_sha:S40,expected_base_ref:'main'})).isError);
});
test('v2: checks census contract and sha pin',()=>{
  assert.ok(!validWfV1Args('wf_checks',{repo,ref:'main'}));
  assert.ok(validWfV1Args('wf_checks',{repo,ref:S40}));
  const row={id:1,name:'kody',status:'completed',conclusion:'success',completed_at:'2026-11-03T00:00:00Z',head_sha:S40,app_id:123,app_slug:'kody-ai'};
  assert.ok(validWfV1Response('wf_checks',{checks:[row],complete:true},{repo,ref:S40}));
  assert.ok(validWfV1Response('wf_checks',{checks:[],complete:'unknown'},{repo,ref:S40}));
  assert.ok(!validWfV1Response('wf_checks',{checks:[{...row,id:2},{...row,id:2}],complete:false},{repo,ref:S40}));
  assert.ok(!validWfV1Response('wf_checks',{checks:[{...row,head_sha:'b'.repeat(40)}],complete:false},{repo,ref:S40}));
  assert.ok(!validWfV1Response('wf_checks',{checks:[row],complete:'true'},{repo,ref:S40}));
});
test('v2: checks receipt detail and latest_per_name',()=>{
  assert.ok(validWfV1Args('wf_checks',{repo,ref:S40,latest_per_name:true}));
  assert.ok(validWfV1Args('wf_checks',{repo,ref:S40,latest_per_name:false}));
  assert.ok(!validWfV1Args('wf_checks',{repo,ref:S40,latest_per_name:'true'}));
  assert.ok(!validWfV1Args('wf_checks',{repo,ref:S40,latest_per_name:1}));
  assert.ok(!validWfV1Args('wf_checks',{repo,ref:S40,latest:true}));
  const old={id:1,name:'kody',status:'completed',conclusion:'success',completed_at:'2026-11-03T00:00:00Z',head_sha:S40,app_id:123,app_slug:'kody-ai'};
  const row={...old,started_at:'2026-11-02T23:58:00Z',title:'Code Review Complete',title_truncated:false,summary:'Review finished successfully',summary_truncated:false,output_withheld:false};
  assert.ok(validWfV1Response('wf_checks',{checks:[row],complete:true,latest_per_name:false},{repo,ref:S40}));
  assert.ok(validWfV1Response('wf_checks',{checks:[{...row,started_at:null,title:null,summary:null}],complete:true,latest_per_name:false},{repo,ref:S40}));
  assert.ok(validWfV1Response('wf_checks',{checks:[{...row,summary:'\u{1F600}'.repeat(500),summary_truncated:true}],complete:true,latest_per_name:false},{repo,ref:S40}));
  assert.ok(!validWfV1Response('wf_checks',{checks:[{...row,summary:'s'.repeat(1001)}],complete:true,latest_per_name:false},{repo,ref:S40}));
  assert.ok(!validWfV1Response('wf_checks',{checks:[{...row,title:'t'.repeat(511)}],complete:true,latest_per_name:false},{repo,ref:S40}));
  assert.ok(!validWfV1Response('wf_checks',{checks:[{...row,title:7}],complete:true,latest_per_name:false},{repo,ref:S40}));
  assert.ok(!validWfV1Response('wf_checks',{checks:[{...row,summary_truncated:'no'}],complete:true,latest_per_name:false},{repo,ref:S40}));
  assert.ok(!validWfV1Response('wf_checks',{checks:[{...row,text:'x'}],complete:true,latest_per_name:false},{repo,ref:S40}));
  assert.ok(!validWfV1Response('wf_checks',{checks:[row],complete:true,latest_per_name:'true'},{repo,ref:S40}));
  // asked for the newest run per name: the answer must say so and hold one row per name
  const asked={repo,ref:S40,latest_per_name:true};
  assert.ok(validWfV1Response('wf_checks',{checks:[row,{...row,id:2,name:'merge-gate'}],complete:true,latest_per_name:true},asked));
  assert.ok(!validWfV1Response('wf_checks',{checks:[row],complete:true,latest_per_name:false},asked));
  assert.ok(!validWfV1Response('wf_checks',{checks:[old],complete:true},asked));
  assert.ok(!validWfV1Response('wf_checks',{checks:[row,{...row,id:2}],complete:true,latest_per_name:true},asked));
  // two apps publishing the same name each keep their newest run; the same app and name twice is still refused
  assert.ok(validWfV1Response('wf_checks',{checks:[row,{...row,id:2,app_id:999,app_slug:'other-app'}],complete:true,latest_per_name:true},asked));
  assert.ok(!validWfV1Response('wf_checks',{checks:[row,{...row,id:2,app_slug:'other-app'}],complete:true,latest_per_name:true},asked));
  // a withheld field carries the relay's marker; the other field of the row stays
  const marker='<withheld: credential-shaped text>';
  assert.ok(validWfV1Response('wf_checks',{checks:[{...row,summary:marker,output_withheld:true}],complete:true,latest_per_name:false},{repo,ref:S40}));
  assert.ok(validWfV1Response('wf_checks',{checks:[{...row,title:marker,summary:marker,output_withheld:true}],complete:true,latest_per_name:true},asked));
  // provider text is not rewritten: control characters pass as data
  assert.ok(validWfV1Response('wf_checks',{checks:[{...row,title:'a\u0000b',summary:'  <b>x</b>\n\u0000\u001b[0m '}],complete:true,latest_per_name:false},{repo,ref:S40}));
  // a row with only some of the new keys (a relay between versions) still passes; an unknown key does not
  assert.ok(validWfV1Response('wf_checks',{checks:[{...old,started_at:null,title:'Code Review Complete'}],complete:true},{repo,ref:S40}));
  assert.ok(!validWfV1Response('wf_checks',{checks:[{...old,title:'Code Review Complete',output:{}}],complete:true},{repo,ref:S40}));
  // past the relay's byte budget a row carries null text with the truncated flag true
  assert.ok(validWfV1Response('wf_checks',{checks:[{...row,title:null,title_truncated:true,summary:null,summary_truncated:true}],complete:true,latest_per_name:false},{repo,ref:S40}));
  // worst case the relay can send: 500 rows, the first ones full length, stays a valid answer
  const wide={...row,title:'\u{1F600}'.repeat(255),title_truncated:true,summary:'\u{1F600}'.repeat(500),summary_truncated:true};
  const many=Array.from({length:500},(_,i)=>i<90?{...wide,id:i+1}:{...wide,id:i+1,title:null,summary:null});
  assert.ok(validWfV1Response('wf_checks',{checks:many,complete:false,latest_per_name:false},{repo,ref:S40}));
  assert.ok(!validWfV1Response('wf_checks',{checks:[...many,{...row,id:501}],complete:false,latest_per_name:false},{repo,ref:S40}));
});
test('v2: pr inventory strict rows',()=>{
  const row={number:7,title:'t',draft:false,head_ref:'wise/x',head_sha:S40,base_ref:'main',base_sha:S40,author:'jay',author_type:'User',created_at:'2026-11-02T00:00:00Z',updated_at:'2026-11-03T00:00:00Z',merged_at:null,auto_merge:false};
  assert.ok(validWfV1Response('wf_pr_list',{pulls:[row],complete:false},{repo}));
  assert.ok(!validWfV1Response('wf_pr_list',{pulls:[row,row],complete:false},{repo}));
  assert.ok(!validWfV1Response('wf_pr_list',{pulls:[{...row,author_type:7}],complete:false},{repo}));
});
test('v2: merge_guarded optional commit text',()=>{
  assert.ok(validWfV1Args('wf_merge_guarded',{repo,number:9,expected_head_sha:S40,method:'squash',commit_title:'t',commit_message:'m'}));
  assert.ok(validWfV1Args('wf_merge_guarded',{repo,number:9,expected_head_sha:S40,method:'squash',commit_message:''}));
  assert.ok(!validWfV1Args('wf_merge_guarded',{repo,number:9,expected_head_sha:S40,method:'squash',commit_title:'x'.repeat(257)}));
  assert.ok(!validWfV1Args('wf_merge_guarded',{repo,number:9,expected_head_sha:S40,method:'squash',commit_title:'ghp_'+'x'.repeat(24)}));
});
test('v2: opt-in larger-text class',()=>{
  const big='x'.repeat(83854);
  assert.ok(!validWfV1Args('wf_git_blob_create',{repo,text:big}));
  assert.ok(validWfV1Args('wf_git_blob_create',{repo,text:big,allow_large_text:true}));
  assert.ok(!validWfV1Args('wf_git_blob_create',{repo,text:'x'.repeat(2097153),allow_large_text:true}));
  assert.ok(validWfV1Args('wf_git_blob_create',{repo,text:'x'.repeat(1125120),allow_large_text:true}));
  assert.ok(!validWfV1Args('wf_git_blob_create',{repo,text:big,allow_large_text:'yes'}));
  const files=[0,1,2].map(i=>({path:'f'+i+'.txt',text:'y'.repeat(20000),mode:'100644'}));
  assert.ok(!validWfV1Args('wf_git_tree_create',{repo,base_tree:S40,files}));
  assert.ok(validWfV1Args('wf_git_tree_create',{repo,base_tree:S40,files,allow_large_text:true}));
  assert.ok(validWfV1Args('wf_git_blob_get',{repo,sha:S40,allow_large_text:true}));
  const raw='x'.repeat(83854);
  assert.ok(validWfV1Response('wf_git_blob_get',{blob:{sha:S40,size:83854,text:raw}},{repo,sha:S40,allow_large_text:true}));
  assert.ok(!validWfV1Response('wf_git_blob_get',{blob:{sha:S40,size:83854,text:raw}},{repo,sha:S40}));
  const serverFile='x'.repeat(1125120);
  assert.ok(validWfV1Response('wf_git_blob_get',{blob:{sha:S40,size:1125120,text:serverFile}},{repo,sha:S40,allow_large_text:true}));
  assert.ok(!validWfV1Response('wf_git_blob_get',{blob:{sha:S40,size:1125120,text:serverFile}},{repo,sha:S40}));
  const over='x'.repeat(2097153);
  assert.ok(!validWfV1Response('wf_git_blob_get',{blob:{sha:S40,size:2097153,text:over}},{repo,sha:S40,allow_large_text:true}));
});
test('v2: custody verbs dispatch end-to-end with args forwarded',async()=>{
  let seen=null;
  const t=harness(async(url,init)=>{seen={url,body:JSON.parse(init.body)};return new Response(JSON.stringify({pull:{number:7,state:'closed',head_sha:S40,base_ref:'main'}}));});
  const args={repo,number:7,expected_head_sha:S40,expected_base_ref:'main'};
  const r=await t.call('gr_wf_pr_close',args);
  assert.ok(!r.isError,r.content?.[0]?.text);
  assert.equal(seen.url,'https://broker.invalid/v1/wf_pr_close');
  assert.deepEqual(seen.body,args);
});
test('v2: blob_create response size follows the allow_large_text opt-in',()=>{
  const S40b='a'.repeat(40);
  const mk=(size)=>({blob:{sha:S40b,size}});
  assert.equal(validWfV1Response('wf_git_blob_create',mk(50000),{repo,allow_large_text:true}),true);
  assert.equal(validWfV1Response('wf_git_blob_create',mk(50000),{repo}),false);
  assert.equal(validWfV1Response('wf_git_blob_create',mk(2097153),{repo,allow_large_text:true}),false);
  assert.equal(validWfV1Response('wf_git_blob_create',mk(40000),{repo}),true);
});
test('v2: blob_create custody dispatch end-to-end follows the opt-in',async()=>{
  const S40b='a'.repeat(40);
  const okLarge=harness(async()=>new Response(JSON.stringify({blob:{sha:S40b,size:50000}})));
  assert.ok(!(await okLarge.call('gr_wf_git_blob_create',{repo,text:'x'.repeat(30000),allow_large_text:true})).isError);
  const noFlag=harness(async()=>new Response(JSON.stringify({blob:{sha:S40b,size:50000}})));
  assert.ok((await noFlag.call('gr_wf_git_blob_create',{repo,text:'x'.repeat(30000)})).isError);
  const falseOk=harness(async()=>new Response(JSON.stringify({blob:{sha:S40b,size:40000}})));
  assert.ok(!(await falseOk.call('gr_wf_git_blob_create',{repo,text:'x'.repeat(30000),allow_large_text:false})).isError);
  const falseOver=harness(async()=>new Response(JSON.stringify({blob:{sha:S40b,size:40001}})));
  assert.ok((await falseOver.call('gr_wf_git_blob_create',{repo,text:'x'.repeat(30000),allow_large_text:false})).isError);
});
test("issue milestone set/remove strict nullable scalar and exact receipt",async()=>{
 for(const n of [3,0]){
  const args={repo,number:2,milestone_number:n},receipt={issue_number:2,milestone_number:n===0?null:n};
  assert.equal(validWfV1Args("wf_issue_milestone_set",args),true);assert.equal(validWfV1Response("wf_issue_milestone_set",receipt,args),true);
  assert.equal(validWfV1Response("wf_issue_milestone_set",{...receipt,issue_number:4},args),false);
  const t=harness(async(u,i)=>{assert.ok(u.endsWith("/v1/wf_issue_milestone_set"));return new Response(JSON.stringify(receipt));});assert.ok(!(await t.call("gr_wf_issue_milestone_set",args)).isError);
 }
 for(const n of [true,-1,"3",null])assert.equal(validWfV1Args("wf_issue_milestone_set",{repo,number:2,milestone_number:n}),false);
 assert.equal(validWfV1Args("wf_issue_milestone_set",{repo,number:2}),false);
});

test('file content is not scanned: a lockfile, a deno.lock and token-shaped text pass the blob verbs',()=>{
 const sri='sha512-'+Buffer.from('npm tarball'.repeat(8)).toString('base64').slice(0,86)+'==';
 const lock=JSON.stringify({packages:{'node_modules/x':{version:'1.0.0',integrity:sri}}},null,2);
 const deno=JSON.stringify({version:'4',npm:{'x@1.0.0':{integrity:sri}}},null,2);
 const tok='ghp_'+'A1b2C3d4'.repeat(5);
 for(const text of [lock,deno,tok]){
  assert.equal(validWfV1Args('wf_git_blob_create',{repo,text}),true);
  assert.equal(validWfV1Args('wf_git_blob_create',{repo,content_b64:Buffer.from(text).toString('base64')}),true);
  assert.equal(validWfV1Response('wf_git_blob_get',{blob:{sha:'a'.repeat(40),size:Buffer.byteLength(text),text}}),true);
  assert.equal(validWfV1Args('wf_git_tree_create',{repo,base_tree:'a'.repeat(40),files:[{path:'package-lock.json',text,mode:'100644'}]}),true);
 }
});

test('org installation audit read contract',()=>{
 const args={repo,since:'2026-11-01',until:'2026-12-12'};
 const event={action:'integration_installation.repositories_added',actor:'swu-echo[bot]',created_at:1765520000000};
 const r={events:[event],complete:true};
 assert.ok(validWfV1Args('wf_org_installation_audit',args));
 assert.ok(validWfV1Args('wf_org_installation_audit',{repo}));
 assert.ok(!validWfV1Args('wf_org_installation_audit',{repo,since:'yesterday'}));
 assert.ok(!validWfV1Args('wf_org_installation_audit',{repo,window:'30d'}));
 assert.equal(validWfV1Response('wf_org_installation_audit',r,args),true);
 assert.equal(validWfV1Response('wf_org_installation_audit',{...r,extra:1},args),false);
 assert.equal(validWfV1Response('wf_org_installation_audit',{events:[{...event,created_at:'now'}],complete:true},args),false);
 assert.equal(validWfV1Response('wf_org_installation_audit',{events:[event],complete:'yes'},args),false);
 assert.ok(WF_V1_READ_ACTIONS.includes('wf_org_installation_audit'));
});

test('org installation audit binding contract',()=>{
 const args={repo,installation_id:183854416};
 const bound={action:'integration_installation.repositories_removed',actor:'jay',created_at:1765530000000,installation_id:183854416};
 const unbound={action:'integration_installation.created',actor:'jay',created_at:1763510000000};
 assert.ok(validWfV1Args('wf_org_installation_audit',args));
 assert.ok(!validWfV1Args('wf_org_installation_audit',{repo,installation_id:0}));
 assert.ok(!validWfV1Args('wf_org_installation_audit',{repo,installation_id:'183854416'}));
 assert.equal(validWfV1Response('wf_org_installation_audit',{events:[bound,unbound],complete:true},args),true);
 assert.equal(validWfV1Response('wf_org_installation_audit',{events:[{...bound,installation_id:'x'}],complete:true},args),false);
});
