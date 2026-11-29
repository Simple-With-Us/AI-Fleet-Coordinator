import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {startRuntime} from './runtime.mjs';
let runtime;
export async function activate(ctx){
 const base=path.dirname(fileURLToPath(import.meta.url));
 const registryEnvironment={HOME:process.env.HOME,PATH:'/opt/homebrew/bin:/usr/bin:/bin',PYTHONDONTWRITEBYTECODE:'1'};
 runtime=await startRuntime(ctx,{python:'/opt/homebrew/bin/python3',ownerScript:path.join(base,'owner_check.py'),registryEnvironment});
 ctx.commands.register('qualify',async()=>({target:runtime.target,socket:runtime.socket,sendTested:false}));
 ctx.log.info('Review alert endpoint ready',{target:runtime.target,socket:runtime.socket,sendTested:false});
}
export async function deactivate(){if(runtime){await runtime.dispose();runtime=undefined;}}
