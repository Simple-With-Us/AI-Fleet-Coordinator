import test from 'node:test';
import assert from 'node:assert/strict';
import {validWfV1Response} from '../src/gr-workflow-v1.js';
import {readFileSync} from 'node:fs';
// Reuse the reviewed scanner grammar for synthetic markers, no key fixture needed.
const source=readFileSync(new URL('../src/contract.js',import.meta.url),'utf8');
const marker=source.split('["private key block", /')[1].split('(?:')[0].replace('[A-Z ]*','RSA ');
const sha='a'.repeat(40);
function receipts(text){
 const author={id:1,login:'fixture',type:'User'};
 const comment={id:1,author,body:text,body_withheld:false};
 return [
 ['wf_issue_get',{issue:{number:1,state:'open',body:text,body_withheld:false}}],
 ['wf_pr_comments_page',{number:1,head_sha:sha,page:1,has_more:false,comments:[comment]}],
 ['wf_pr_reviews_page',{number:1,head_sha:sha,page:1,has_more:false,reviews:[{...comment,state:'COMMENTED',commit_id:sha}]}],
 ['wf_commit_comment_get',{comment:{...comment,commit_id:sha}}],
 ['wf_release_notes_preview',{preview:{name:'fixture',body:text},saved:false}],
 ];
}
test('workflow read receipts agree with body-required scanner without weakening other gates',()=>{
 for(const text of [marker,'Documentation: `'+marker+'`',marker+'\n',marker+'\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-256-CBC,0000\n']){
  for(const [action,body]of receipts(text))assert.equal(validWfV1Response(action,body),true,action);
 }
 for(const text of [marker+'\nA',marker+'\n> QUJD',marker+String.raw`\nQUJD`]){
  for(const [action,body]of receipts(text))assert.equal(validWfV1Response(action,body),false,action);
 }
});
