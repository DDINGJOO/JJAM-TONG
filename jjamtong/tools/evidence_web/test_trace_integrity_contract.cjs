/* Exercise the actual producer -> query projection -> human presentation contract. */
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const {spawnSync}=require('node:child_process');
const root=path.resolve(__dirname,'../../..');
const generated=spawnSync('python3',['-c',String.raw`
import hashlib,json,tempfile
from pathlib import Path
from jjamtong.tools.trace_integrity.compare import compare
from jjamtong.tools.service_analysis.trace_integrity import TraceIntegrityWorkspace
trace='a'*32
with tempfile.TemporaryDirectory() as directory:
 base=Path(directory);(base/'reports'/'nested').mkdir(parents=True)
 def capture(value):
  return json.dumps({'resource':{'attributes':[]},'scopeSpans':[{'scope':{'name':'api'},'spans':[{'traceId':trace,'spanId':'1'*16,'name':value},{'traceId':'b'*32,'spanId':'2'*16,'name':'unrelated'}]}]})+'\n'
 original=base/'original.jsonl';candidate=base/'candidate.jsonl';original.write_text(capture('before'));candidate.write_text(capture('after'))
 def descriptor(generation):
  return {'tenant':'local-review','sourceId':'input-source','snapshot':{'runId':'analysis','indexSha256':'c'*64},'generation':generation,'window':{'from':'2026-01-01T00:00:00Z','to':'2026-01-01T01:00:00Z'},'authority':'declared-local-operator'}
 report=compare(original,candidate,descriptor('one'),descriptor('two'),trace_id=trace)
 raw=json.dumps(report).encode();report_path=base/'reports'/'nested'/'comparison.json';report_path.write_bytes(raw)
 registry=base/'reports'/'registry.json';registry.write_text(json.dumps({'schema':'jjamtong.trace-integrity-registry.v1','reports':[{'id':'selected-report','path':'nested/comparison.json','sha256':hashlib.sha256(raw).hexdigest()}]}))
 class VerifiedRuntime:
  def runtime_trace_bounded(self,params,max_spans=100):
   assert max_spans==1
   return {'availability':'LINKED','runtimeScope':{'tenant':'local-review','sourceId':'input-source'},'ref':{'runId':'analysis','indexSha256':'c'*64},'trace':{'traceId':params['trace_id']}}
 response=TraceIntegrityWorkspace(VerifiedRuntime(),registry).trace_integrity({'endpoint_id':'route','trace_id':trace,'version':'current'})
 print(json.dumps(response))
`],{cwd:root,encoding:'utf8'});
assert.equal(generated.status,0,generated.stderr);
const response=JSON.parse(generated.stdout),presentation=require('./static/service-presentation.js');
const view=presentation.traceIntegrityView(response,response.selectedTraceId);
assert.equal(view.valid,true,'real producer and query response must be accepted by human presentation');
assert.equal(view.reports[0].counts.changed,1);
assert.equal(view.reports[0].selectedSpanCounts.original,1);
const source=fs.readFileSync(__dirname+'/static/service.js','utf8');
function extract(name){const pattern=new RegExp('^  (?:async )?function '+name+'\\(','m'),start=source.search(pattern);assert(start>=0,name);const rest=source.slice(start),next=rest.slice(rest.indexOf('{')).search(/\n  (?:async )?function \w+\(/);return next<0?rest:rest.slice(0,rest.indexOf('{')+next+1);}
class Element{
 constructor(tag='div'){this.tag=tag;this.children=[];this.attributes={};this.dataset={};this.hidden=false;this.textContent='';}
 setAttribute(k,v){this.attributes[k]=String(v);}
 append(...children){this.children.push(...children);}
 replaceChildren(...children){this.children=children;this.textContent='';}
 addEventListener(){}
}
const nodes=new Map(),node=id=>{if(!nodes.has(id))nodes.set(id,new Element());return nodes.get(id);};
const labels=source.split('\n').filter(line=>/^  const integrity(?:Status|Result)Label=/.test(line)).join('\n');
const context=vm.createContext({$:node,JjamPresentation:presentation,text:value=>value==null?'—':String(value),document:{createElement:tag=>new Element(tag),createTextNode:text=>({textContent:text,children:[]})}});
vm.runInContext(labels+'\n'+['el','integrityDescriptor','renderTraceIntegrity'].map(extract).join('\n'),context);
assert.equal(context.renderTraceIntegrity(response,response.selectedTraceId),true);
function textOf(node){return [node.textContent,...node.children.map(textOf)].join(' ');}
const rendered=textOf(node('traceIntegrityPanel'));
assert.match(rendered,/변경 1/);
assert(rendered.includes(response.reports[0].inputs.original.contentSha256),'original input digest is retrievable');
assert(rendered.includes(response.reports[0].inputs.candidate.contentSha256),'candidate input digest is retrievable');
assert(rendered.includes('2026-01-01T00:00:00.000000Z'),'real descriptor window.from is rendered');
assert(rendered.includes('2026-01-01T01:00:00.000000Z'),'real descriptor window.to is rendered');
assert(!rendered.includes('bytes —'),'input sizes must not silently disappear');
const article=node('traceIntegrityPanel').children.find(child=>child.tag==='article');
const details=article.children.find(child=>child.tag==='details');details.open=true;
assert.equal(context.renderTraceIntegrity(JSON.parse(JSON.stringify(response)),response.selectedTraceId),true);
assert.equal(node('traceIntegrityPanel').children.find(child=>child.tag==='article'),article,'unchanged polling does not replace reading context');
assert.equal(details.open,true,'expanded provenance remains open after the same report refresh');
console.log('Trace integrity real contract passed: producer, query projection, presentation and provenance details');
