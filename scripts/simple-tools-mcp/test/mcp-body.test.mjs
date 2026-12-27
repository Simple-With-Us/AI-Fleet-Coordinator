import test from 'node:test';
import assert from 'node:assert/strict';
import {boundedMcpRequest,MCP_FILE_BYTES,MCP_DEFAULT_BYTES,FILE_ARGS_BYTES} from '../src/mcp-body.js';
import { UPLOAD_MAX_BYTES } from '../src/zulip-full.js';
import contract from '../../simple_tools/mcp/tools.json' with { type: 'json' };
const req=body=>new Request('https://example.test/mcp',{method:'POST',body});
const call=(name='gr_wf_file_put',n=300000)=>({jsonrpc:'2.0',id:1,method:'tools/call',params:{name,arguments:{content_b64:'A'.repeat(n)}}});
test('large MCP allowance only for single existing file calls',async()=>{
 for(const name of ['gr_wf_file_put','gr_wf_files_put']) assert.ok(await boundedMcpRequest(req(JSON.stringify(call(name)))) instanceof Request);
 for(const name of ['gr_wf_runs','zulip_post','gr_wf_release_asset_upload_binary']) assert.equal((await boundedMcpRequest(req(JSON.stringify(call(name))))).status,413);
 for(const body of [JSON.stringify([call()]),JSON.stringify({...call(),extra:'x'}),'x'.repeat(300000)]) assert.equal((await boundedMcpRequest(req(body))).status,413);
});
test('hosted Zulip uploads fit the advertised file allowance, with an exact one-tool envelope',async()=>{
 const cap = contract.tools.find(tool => tool.name === 'zulip_upload').inputSchema.properties.content_base64.maxLength;
 const upload = call('zulip_upload');
 upload.params.arguments = {filename:'fixture.bin', identity:'CODEX', content_base64:Buffer.alloc(UPLOAD_MAX_BYTES,255).toString('base64')};
 const body = JSON.stringify(upload);
 assert.ok(body.length > MCP_DEFAULT_BYTES);
 assert.equal(await (await boundedMcpRequest(req(body))).text(), body);
 for (const bad of [
   [upload, call('zulip_post')],
   {...upload, method:'ping'},
   {...upload, params:{...upload.params, name:'zulip_upload_extra'}},
   {...upload, params:{...upload.params, arguments:{...upload.params.arguments,text:'both'}}},
   {...upload, params:{...upload.params, arguments:{...upload.params.arguments,other:'field'}}},
 ]) assert.equal((await boundedMcpRequest(req(JSON.stringify(bad)))).status,413);
 const disguised = body.replace('"name":"zulip_upload"', '"name":"zulip_upload","na\\u006de":"zulip_post"');
 assert.equal((await boundedMcpRequest(req(disguised))).status,413);
 upload.params.arguments.content_base64 = 'A'.repeat(cap);
 assert.ok(await boundedMcpRequest(req(JSON.stringify(upload))) instanceof Request);
 upload.params.arguments.content_base64 += 'A';
 assert.equal((await boundedMcpRequest(req(JSON.stringify(upload)))).status,413);
 upload.params.arguments = {filename:'fixture.txt', text:'é'.repeat(UPLOAD_MAX_BYTES/2)};
 assert.ok(await boundedMcpRequest(req(JSON.stringify(upload))) instanceof Request);
 upload.params.arguments.text += 'é';
 assert.equal((await boundedMcpRequest(req(JSON.stringify(upload)))).status,413);
});
test('an unknown-length MCP stream is stopped at the raw request limit', async () => {
 const chunk = new Uint8Array(64 * 1024);
 const maxChunks = Math.ceil(MCP_FILE_BYTES / chunk.length) + 1;
 let sent = 0;
 const body = new ReadableStream({
   pull(controller) {
     sent += 1;
     if (sent > maxChunks + 1) controller.close();
     else controller.enqueue(chunk);
   },
 });
 const request = new Request('https://example.test/mcp', {method:'POST', body, duplex:'half'});
 assert.ok(!request.headers.has('content-length'));
 assert.equal((await boundedMcpRequest(request)).status, 413);
 assert.ok(sent <= maxChunks + 1);
});
test('raw, args, envelope and legacy exact boundaries',async()=>{
 assert.ok(await boundedMcpRequest(req('x'.repeat(MCP_DEFAULT_BYTES))) instanceof Request);
 assert.equal((await boundedMcpRequest(req('x'.repeat(MCP_DEFAULT_BYTES+1)))).status,413);
 assert.equal((await boundedMcpRequest(req('x'.repeat(MCP_FILE_BYTES+1)))).status,413);
 const body=call(); body.params.arguments.content_b64='A'.repeat(FILE_ARGS_BYTES-JSON.stringify({content_b64:''}).length);
 assert.ok(await boundedMcpRequest(req(JSON.stringify(body))) instanceof Request);
 body.params.arguments.content_b64+='A'; assert.equal((await boundedMcpRequest(req(JSON.stringify(body)))).status,413);
 const padded=JSON.stringify(call())+' '.repeat(65536); assert.equal((await boundedMcpRequest(req(padded))).status,413);
});
test('a note body over 256 KiB reaches the notes tools',async()=>{
 const note = name => JSON.stringify({jsonrpc:'2.0',id:1,method:'tools/call',params:{name,arguments:{identity:'CLAUDE',title:'t',markdown:'a'.repeat(800000),html:true}}});
 for (const name of ['notes_create','notes_update']) assert.ok(await boundedMcpRequest(req(note(name))) instanceof Request);
 for (const name of ['notes_read','notes_update_extra']) assert.equal((await boundedMcpRequest(req(note(name)))).status,413);
});
test('escaped duplicate name cannot admit a different tool',async()=>{
 const body=JSON.stringify(call()).replace('"name":"gr_wf_file_put"','"name":"gr_wf_file_put","na\\u006de":"zulip_post"');
 assert.equal((await boundedMcpRequest(req(body))).status,413);
});

test('large deeply nested arguments fail closed rather than throwing',async()=>{
 const prefix='{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"gr_wf_file_put","arguments":';
 const body=prefix+'{"a":'.repeat(20000)+'"'+ 'A'.repeat(300000)+'"'+'}'.repeat(20000)+'}}';
 assert.equal((await boundedMcpRequest(req(body))).status,413);
});

test('reconstructed request preserves original request context',async()=>{
 const controller=new AbortController();
 const original=new Request('https://example.test/mcp',{method:'POST',body:'{}',signal:controller.signal,credentials:'include'});
 const rebuilt=await boundedMcpRequest(original);
 assert.equal(rebuilt.credentials,'include');
 controller.abort();
 assert.equal(rebuilt.signal.aborted,true);
 assert.equal(await rebuilt.text(),'{}');
});
