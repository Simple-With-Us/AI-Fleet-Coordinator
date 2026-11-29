import path from 'node:path';
import fs from 'node:fs';
import {fileURLToPath} from 'node:url';
import {startRuntime} from './runtime.mjs';
let runtime;
export async function activate(ctx){
 const base=path.dirname(fileURLToPath(import.meta.url));
 const registryEnvironment={HOME:process.env.HOME,PATH:'/opt/homebrew/bin:/usr/bin:/bin',PYTHONDONTWRITEBYTECODE:'1'};
 const configPath=path.join(registryEnvironment.HOME,'.local/state/fleet-review-alerts/target.json');
 const st=fs.lstatSync(configPath);
 if(!st.isFile()||st.isSymbolicLink()||st.uid!==process.getuid()||(st.mode&0o777)!==0o600||st.nlink!==1)throw Error('review-target-custody');
 const expected=JSON.parse(fs.readFileSync(configPath,'utf8'));
 if(!expected||typeof expected.sessionId!=='string'||!expected.sessionId.startsWith('sess_')||typeof expected.workspacePath!=='string'||!path.isAbsolute(expected.workspacePath))throw Error('review-target-config');
 runtime=await startRuntime(ctx,{expected,python:'/opt/homebrew/bin/python3',ownerScript:path.join(base,'owner_check.py'),registryEnvironment});
 ctx.commands.register('qualify',async()=>({target:runtime.target,socket:runtime.socket,sendTested:false}));
 ctx.log.info('Review alert endpoint ready',{target:runtime.target,socket:runtime.socket,sendTested:false});
}
export async function deactivate(){if(runtime){await runtime.dispose();runtime=undefined;}}
