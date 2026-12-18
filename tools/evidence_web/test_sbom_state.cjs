/* Consumer-state regressions execute the real service.js request functions. DOM QA is separate. */
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const source=fs.readFileSync(__dirname+'/static/service.js','utf8');
const presentationSource=fs.readFileSync(__dirname+'/static/service-presentation.js','utf8');
function extract(name){const pattern=new RegExp('^  (?:async )?function '+name+'\\(','m'),start=source.search(pattern);assert(start>=0,name);const rest=source.slice(start),next=rest.slice(rest.indexOf('{')).search(/\n  (?:async )?function \w+\(/);return next<0?rest:rest.slice(0,rest.indexOf('{')+next+1);}
const nodes=new Map(),state={runtimeMatch:'route',workspaceGeneration:'g',revisions:{}};
const node=id=>{if(!nodes.has(id))nodes.set(id,{dataset:{},replaceChildren(){},addEventListener(type,fn){this[type]=fn;}});return nodes.get(id);};
let responder,renderCount=0;
const context=vm.createContext({AccessError:class extends Error {},state,$:node,setState(){},runtimeSelectionParams:s=>({endpoint_id:s.endpoint_id,version:s.version}),
 begin:slot=>(state.revisions[slot]=(state.revisions[slot]||0)+1),current:(slot,rev)=>state.revisions[slot]===rev,
 api:async(path,params)=>responder(params),renderAdditionalEvidence(){renderCount++;},Object});
vm.runInContext(['evidenceSelectionKey','resetAdditionalEvidence','evidenceParams','bindAdditionalEvidence','loadAdditionalEvidence'].map(extract).join('\n'),context);
function response(p,{name='item',status='MATCHED'}={}){return {logs:{scope:p.trace_id?'TRACE':'BUILD',status,totalMatches:23,offset:p.offset,hasMore:p.offset===0,items:Array.from({length:p.offset===20?3:20},(_,i)=>({record:i+p.offset}))},sbom:{scope:'BUILD',status,componentCount:28,relationshipCount:28,components:Array.from({length:p.sbom_offset===20?8:20},(_,i)=>({id:name+(i+p.sbom_offset)})),componentPage:{total:28,filterCount:28,offset:p.sbom_offset,limit:20,hasMore:p.sbom_offset===0},detail:p.sbom_component_id?{status,component:{id:p.sbom_component_id}}:null,relationships:p.sbom_component_id?Array.from({length:p.sbom_relationship_offset===20?8:20},(_,i)=>({from:p.sbom_component_id,to:'dep'+(i+p.sbom_relationship_offset),relationship:'DEPENDS_ON',state:'resolved'})):[],relationshipPage:{total:p.sbom_component_id?28:0,offset:p.sbom_relationship_offset||0,limit:20,hasMore:!!p.sbom_component_id&&!p.sbom_relationship_offset}}};}
async function run(){
 // Model native boolean-attribute presence while executing the real renderer/helper.
 class Element {
   constructor(){this.attributes={};this.children=[];this.events={};}
   setAttribute(k,v){this.attributes[k]=String(v);}
   set disabled(v){if(v)this.attributes.disabled='';else delete this.attributes.disabled;}
   get disabled(){return Object.hasOwn(this.attributes,'disabled');}
   append(...children){this.children.push(...children);}
   replaceChildren(...children){this.children=children;}
   addEventListener(type,fn){this.events[type]=fn;}
 }
 const dom=new Map(),get=id=>{if(!dom.has(id))dom.set(id,new Element());return dom.get(id);};
 const viewState={sbomItems:[{id:'real-id',name:'selectable'},{name:'missing-id'}],evidenceLogs:[],sbomRelationships:[]};
 const view=vm.createContext({state:viewState,$:get,document:{createElement:()=>new Element(),createTextNode:()=>new Element()},text:v=>v==null?'—':String(v),setState(){},metadataLine(){return '';},evidenceReasonNodes:()=>[],identityFoldout(){return new Element();}});
 vm.runInContext(presentationSource,view);
 vm.runInContext(['el','evidenceStatusLabel','renderAdditionalEvidence'].map(extract).join('\n'),view);
 view.renderAdditionalEvidence({logs:{status:'MATCHED'},sbom:{status:'MATCHED',componentCount:2,componentPage:{filterCount:2}}},{version:'current',label:'test'});
 assert.equal(get('sbomEvidenceList').children[0].disabled,false,'resolved ID must be selectable in a native browser');
 assert.equal(get('sbomEvidenceList').children[1].disabled,true,'missing ID must stay unselectable');
 const labels=source.match(/^  const runtimeReasonLabels=[^\n]+/m);
 const runtime=vm.createContext({});vm.runInContext((labels?labels[0]:'')+'\n'+extract('runtimeNotices'),runtime);
 assert.doesNotThrow(()=>runtime.runtimeNotices({reasons:['MISSING_BUILD_BINDING']}),'runtime label table must survive SBOM integration');
 const selection={endpoint_id:'route-independent',version:'current'};state.runtimeSelection=selection;responder=p=>response(p);
 await context.loadAdditionalEvidence(selection,true,'a'.repeat(32));
 assert.equal(state.evidenceLogData.totalMatches,23);assert.equal(state.sbomItems.length,20);
 await context.loadAdditionalEvidence(selection,false,'a'.repeat(32),'components');assert.equal(state.sbomItems.length,28);
 state.sbomComponentId='item25';state.sbomRelationshipOffset=0;
 await context.loadAdditionalEvidence(selection,false,'a'.repeat(32),'detail');
 assert.equal(state.sbomItems.length,28,'detail must not append a component page');assert.equal(state.sbomRelationships.length,20);
 await context.loadAdditionalEvidence(selection,false,'a'.repeat(32),'relationships');
 assert.equal(state.sbomRelationships.length,28);assert.equal(state.sbomItems.length,28);assert.equal(state.evidenceLogs.length,20);assert.equal(state.evidenceLogData.totalMatches,23);assert.equal(state.evidenceLogData.scope,'TRACE');
 await context.loadAdditionalEvidence(selection,false,'a'.repeat(32),'logs');assert.equal(state.evidenceLogs.length,23);assert.equal(state.sbomRelationships.length,28);assert.equal(state.sbomItems.length,28);
 context.bindAdditionalEvidence();let retried;
 responder=()=>{throw new Error('controlled failure');};
 const offset=state.sbomRelationshipOffset;await context.loadAdditionalEvidence(selection,false,'a'.repeat(32),'relationships');assert.equal(node('retryAdditionalEvidence').hidden,false);
 responder=p=>{retried=p;return response(p);};await node('retryAdditionalEvidence').click();await new Promise(resolve=>setImmediate(resolve));
 assert.equal(retried.sbom_component_id,'item25');assert.equal(retried.sbom_relationship_offset,offset);assert.equal(retried.trace_id,'a'.repeat(32));
 let finishOld;responder=p=>new Promise(resolve=>{finishOld=()=>resolve(response(p,{name:'old'}));});
 const pending=context.loadAdditionalEvidence(selection,false,'a'.repeat(32),'components');
 const newer={endpoint_id:'different-layout',version:'baseline'};state.runtimeSelection=newer;responder=p=>response(p,{name:'new'});
 await context.loadAdditionalEvidence(newer,true);const rendered=renderCount;finishOld();await pending;
 assert.equal(renderCount,rendered,'stale response may not render');assert(state.sbomItems.every(x=>x.id.startsWith('new')));assert.equal(state.sbomComponentId,'');assert.equal(node('sbomEvidenceSearch').value,'');
 responder=p=>{const r=response(p,{status:'UNRESOLVED'});r.sbom.components=[];r.sbom.relationships=[];r.sbom.componentCount=0;r.sbom.componentPage={filterCount:0,hasMore:false};r.logs.items=[];r.logs.totalMatches=0;r.logs.hasMore=false;return r;};
 await context.loadAdditionalEvidence(newer,false,'','logs');assert.equal(state.sbomItems.length,0,'failed build binding must clear old SBOM inventory');assert.equal(state.sbomData.status,'UNRESOLVED');
 console.log('SBOM state regression scenarios passed: independent pages, exact retry, Trace scope, stale selection, non-success invalidation');
}
run().catch(error=>{console.error(error);process.exitCode=1;});
