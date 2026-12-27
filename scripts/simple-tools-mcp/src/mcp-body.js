// Runs only after OAuth or bearer authentication, consent and seat-state checks.
// Unrelated accepted sizes stay 256 KiB; authenticated 413s use normal diagnostics.
// The bounded read/parse budget for rejected non-file requests is intentionally
// larger too: the tool name can legally follow arguments in a JSON object.
import { readBodyBytes } from './wake.js';
import { boundedWorkflowInput } from './gr-workflow-v1.js';
import { UPLOAD_MAX_BYTES } from './zulip-full.js';
export const MCP_DEFAULT_BYTES = 262144;
export const FILE_ARGS_BYTES = 6 * 1024 * 1024;
export const MCP_FILE_BYTES = FILE_ARGS_BYTES + 65536;
const enc = new TextEncoder();
const ZULIP_BASE64_CHARS = 1400000; // zulip_upload's schema includes space for base64 whitespace.
// A note body may be far longer than 256 KiB (the tools take 1,500,000 characters), so without this the door
// answered 413 before the tool ran, and a client could only report an unknown outcome (AFC-1098).
const NOTES_BODY_TOOLS = ['notes_create', 'notes_update'];
const ZULIP_UPLOAD_FIELDS = new Set(["filename", "content_base64", "text", "idempotency_key", "identity"]);

function zulipUploadArgsLimit(args) {
  if (Object.keys(args).some(key => !ZULIP_UPLOAD_FIELDS.has(key))) return 0;
  const hasText = Object.hasOwn(args, "text");
  if (hasText === Object.hasOwn(args, "content_base64")) return 0;
  if (hasText) {
    // One byte of text can take six bytes in a JSON escape.
    return typeof args.text === "string" && enc.encode(args.text).byteLength <= UPLOAD_MAX_BYTES
      ? FILE_ARGS_BYTES : 0;
  }
  return typeof args.content_base64 === "string" && args.content_base64.length <= ZULIP_BASE64_CHARS
    ? ZULIP_BASE64_CHARS + 1024 : 0;
}

export async function boundedMcpRequest(request) {
  if (request.method !== 'POST') return request;
  const bytes = await readBodyBytes(request, MCP_FILE_BYTES);
  if (bytes === null) return new Response('Payload Too Large', {status:413});
  if (bytes.byteLength > MCP_DEFAULT_BYTES) {
    let body;
    try { body = JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(bytes)); }
    catch { return new Response('Payload Too Large',{status:413}); }
    const object = v => v !== null && typeof v === 'object' && !Array.isArray(v);
    if (!object(body) || body.jsonrpc !== '2.0' || body.method !== 'tools/call' ||
        !object(body.params) || !['gr_wf_file_put','gr_wf_files_put','gr_wf_git_blob_create','gr_wf_git_tree_create','zulip_upload',...NOTES_BODY_TOOLS].includes(body.params.name) ||
        !object(body.params.arguments) ||
        Object.keys(body).some(k=>!['jsonrpc','id','method','params'].includes(k)) ||
        Object.keys(body.params).some(k=>!['name','arguments','_meta'].includes(k)))
      return new Response('Payload Too Large',{status:413});
    const limit = body.params.name === "zulip_upload"
      ? zulipUploadArgsLimit(body.params.arguments) : FILE_ARGS_BYTES;
    // Do not depend on engine-specific JSON.stringify recursion limits.
    if(!limit || !boundedWorkflowInput(body.params.arguments,{maxBytes:limit,maxString:limit}))
      return new Response('Payload Too Large',{status:413});
    let argsBytes;
    try { argsBytes=enc.encode(JSON.stringify(body.params.arguments)).byteLength; }
    catch { return new Response('Payload Too Large',{status:413}); }
    if(argsBytes > limit || bytes.byteLength-argsBytes>65536)
      return new Response('Payload Too Large',{status:413});
  }
  return new Request(request,{body:bytes,cf:request.cf});
}
