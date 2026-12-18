/* Real request functions with delayed fetch: switching, errors, retry and generation. */
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const presentation=require('./static/service-presentation.js'),source=fs.readFileSync(__dirname+'/static/service.js','utf8');
function extract(name){const start=source.search(new RegExp('^  (?:async )?function '+name+'\\(','m'));assert(start>=0,name);const rest=source.slice(start),brace=rest.indexOf('{'),next=rest.slice(brace).search(/\n  (?:async )?function \w+\(/);return next<0?rest:rest.slice(0,brace+next+1);}
const nodes=new Map(),node=id=>{if(!nodes.has(id))nodes.set(id,{dataset:{},children:[],replaceChildren(...children){this.children=children;},addEventListener(type,fn){this[type]=fn;}});return nodes.get(id);};
const state={runtimeMatch:'handler',workspaceGeneration:'generation-one',revisions:{},controllers:{}},rendered=[],requests=[];
let fetcher;
const context=vm.createContext({state,$:node,integrityRequests:presentation.integrityRequestState(),AbortController,URLSearchParams,
 el:(tag,props)=>({tag,...props}),fetch:async url=>{requests.push(url);return fetcher(url);},
 renderTraceIntegrity:(data,id)=>rendered.push({data,id})});
vm.runInContext(['begin','current','api','versionParams','runtimeSelectionParams','runtimeDetailParams','evidenceSelectionKey','resetIntegrityPanel','loadTraceIntegrity'].map(extract).join('\n'),context);
const ok=data=>({ok:true,headers:new Headers({'X-JJAM-TONG-Query-Contract':'jjamtong.service-query.v2'}),json:async()=>data});
async function run(){
 const first={endpoint_id:'entry-point',version:'current'},second={method_id:'different-root',version:'baseline'};
 state.runtimeSelection=first;state.selectedTrace={traceId:'a'.repeat(32)};
 let finish;fetcher=()=>new Promise(resolve=>{finish=()=>resolve(ok({marker:'old'}));});
 const pending=context.loadTraceIntegrity(first,state.selectedTrace.traceId);
 context.resetIntegrityPanel();state.runtimeSelection=second;state.selectedTrace={traceId:'b'.repeat(32)};
 state.workspaceGeneration='generation-two';fetcher=async()=>ok({marker:'current'});
 await context.loadTraceIntegrity(second,state.selectedTrace.traceId);finish();await pending;
 assert.equal(rendered.length,1);assert.equal(rendered[0].data.marker,'current');
 const params=new URL('http://local.invalid'+requests.at(-1)).searchParams;
 assert.equal(params.get('method_id'),'different-root');assert.equal(params.get('version'),'baseline');
 assert.equal(params.get('trace_id'),'b'.repeat(32));assert.equal(params.get('workspace_generation'),'generation-two');
 fetcher=async()=>{throw new Error('controlled failure');};await context.loadTraceIntegrity(second,state.selectedTrace.traceId);
 assert.equal(node('retryTraceIntegrity').hidden,false);assert.equal(node('traceIntegrityPanel').className,'trace-integrity error');
 assert(node('traceIntegrityPanel').children.some(child=>child.text?.includes('controlled failure')));
 fetcher=async()=>ok({marker:'retried'});context.resetIntegrityPanel();await node('retryTraceIntegrity').click();
 await new Promise(resolve=>setImmediate(resolve));assert.equal(rendered.at(-1).data.marker,'retried');
 fetcher=()=>new Promise(resolve=>{finish=()=>resolve(ok({marker:'cancelled'}));});
 const cancelled=context.loadTraceIntegrity(second,state.selectedTrace.traceId);context.resetIntegrityPanel();finish();await cancelled;
 assert.equal(node('traceIntegrityPanel').hidden,true);assert.equal(rendered.at(-1).data.marker,'retried');
 console.log('Trace integrity request state passed: delayed selection, generation/version, error, exact retry and reset');
}
run().catch(error=>{console.error(error);process.exitCode=1;});
