(() => {
  'use strict';
  const $=id=>document.getElementById(id),SVG='http://www.w3.org/2000/svg';
  const state={module:'',q:'',tab:'endpoints',focus:'connected',includePrivate:true,impact:'all',apiRole:'all',snapshotVersion:'current',endpoints:[],classes:[],methods:[],endpointOffset:0,classOffset:0,methodOffset:0,methodSnapshot:null,endpointMore:false,classMore:false,methodMore:false,className:'',selected:null,graph:null,graphMethodId:null,selectedEdge:null,scale:1,revisions:{},controllers:{},didAutoSelect:false,selectedRoute:null,comparison:null,changedMethodIds:new Map(),runtimeContext:null,runtimeSelection:null,runtimeTraces:[],runtimeOffset:0,runtimeMore:false,selectedTrace:null,workspaceGeneration:null,polling:false,runtimeMatch:'route',pipelineStatus:null,applicationOffset:0,applicationLoaded:false,evidenceLogs:[],evidenceLogOffset:0,evidenceLogMore:false,evidenceSelectionKey:'',sbomItems:[],sbomOffset:0,sbomMore:false,sbomQuery:'',sbomComponentId:'',sbomRelationshipOffset:0,sbomRelationshipMore:false,sbomDetail:null,endpointPresentationCounts:null,endpointPresentationHiddenReasons:null};
  const integrityRequests=JjamPresentation.integrityRequestState();
  const responseScopes=new WeakMap();
  const displacedFederationFocus=new WeakSet();
  let searchTimer;
  const text=v=>v==null?'—':String(v),short=v=>String(v||'').split('.').pop();
  function sourceLocation(file, line) {
    if (Number.isInteger(line) && line>0) return file ? file+':'+line : '소스 줄 '+line;
    return file ? file+' · 줄 위치 미수집' : '줄 위치 미수집';
  }
  const causeLabels={SOURCE_DECLARATION:'소스 선언',EXTERNAL_DECLARATION:'외부 선언 경계',DEFERRED_LAMBDA:'람다 본문 지연',AMBIGUOUS_SOURCE_DECLARATION:'소스 선언 모호함',SOURCE_DECLARATION_NOT_INDEXED:'소스 선언 색인 누락',UNRESOLVED_SYMBOL:'심볼 미해결',UNSUPPORTED_RESOLUTION:'지원하지 않는 해석',ANALYZER_EXCEPTION:'분석기 예외 분류'};
  const changeLabels={ADDED:'추가됨',MODIFIED:'수정됨',REMOVED:'삭제됨',IMPACTED:'영향 있음',UNCHANGED:'변경 없음',UNKNOWN:'판정 불가'};
  function el(tag,props={},children=[]){const n=document.createElement(tag);Object.entries(props).forEach(([k,v])=>k==='text'?n.textContent=text(v):k==='class'?n.className=v:n.setAttribute(k,v));n.append(...children);return n;}
  function svgPath(props){const n=document.createElementNS(SVG,'path');Object.entries(props).forEach(([k,v])=>n.setAttribute(k,v));return n;}
  function setState(id,message,type=''){const n=$(id);n.className='list-state '+type;n.textContent=message;}
  function begin(slot){
    state.revisions[slot]=(state.revisions[slot]||0)+1;
    // Scoped replies can carry a newer revocation even if their view was superseded.
    if(!state.accessScope)state.controllers[slot]?.abort();
    return state.revisions[slot];
  }
  function current(slot,revision){return state.revisions[slot]===revision;}
  class QueryContractError extends Error {
    constructor(serverContract) {
      super('화면과 조회 서버의 계약 버전이 호환되지 않습니다. '+
        (serverContract?'같은 버전의 화면과 서버를 사용하세요.':'서버가 조회 계약 버전을 알려 주는지 확인하세요.'));
    }
  }
  class AccessError extends Error {
    constructor(status,scope) {
      super(status===401?'인증이 필요합니다. 로그인 상태를 확인하세요.':scope==='unconfirmed'?
        '현재 조회 권한을 확인할 수 없습니다.':'조회 권한이 제한되어 근거를 표시할 수 없습니다.');
    }
  }
  class UnverifiedAccessError extends AccessError {
    constructor() { super(undefined,'unconfirmed'); }
  }
  function failUnverifiedAccess(){
    // No server revision was confirmed. Reject older requests using a local epoch.
    state.authRevision=(state.authRevision||0)+1;
    const error=new UnverifiedAccessError();
    discardRuntimeEvidence();
    setState('runtimeState',error.message,'error');
    throw error;
  }
  function updateAccessScope(scope,status){
    if(scope===state.accessScope)return;
    const previous=state.accessScope;
    state.accessScope=scope;
    if(!previous)return;
    const [runtime,inputs,peers]=scope.split('.');
    const [,previousInputs,previousPeers]=previous.split('.');
    const error=new AccessError(status,scope);
    if(runtime!=='1'){
      discardRuntimeEvidence();
      setState('runtimeState',error.message,'error');
    }else{
      if(inputs!=='1'&&previousInputs==='1')discardAdditionalEvidence(error);
      if(peers!==previousPeers){
        discardFederation(true);
        const panel=$('federationPanel');
        if(state.selectedTrace){
          panel.hidden=false;
          panel.append(el('p',{class:'list-state',text:'조회 범위가 바뀌었습니다. 현재 Trace를 다시 열어 확인하세요.'}));
        }
      }
    }
    if(['unconfirmed','denied'].includes(scope)){
      clearSelection();
      invalidateApplications();
      Object.assign(state,{endpoints:[],methods:[],classes:[],methodSnapshot:null,comparison:null});
      for(const id of ['endpointList','methodList','classList','detailList','identifier',
        'comparisonContext','sourceDetails','metrics','limitations','wholeCauseSummary','wholeCauseDetails'])
        $(id).replaceChildren();
      $('workspace').hidden=true;
      showPageError(error,'access');
      $('retryAll').focus();
    }
  }
  async function api(route, params, slot) {
    const queryContractHeader='X-JJAM-TONG-Query-Contract', queryContract='jjamtong.service-query.v2';
    const requestAuthRevision=state.authRevision;
    const generation=slot==='summary'?params.workspace_generation:state.workspaceGeneration;
    if (generation&&route!=='/api/service/summary'&&route!=='/api/service/pipeline-status')
      params={workspace_generation:generation,...params};
    const controller=new AbortController();
    state.controllers[slot]=controller;
    const query=new URLSearchParams(Object.entries(params).filter(([,value])=>value!==''&&value!=null));
    let response;
    try {
      response=await fetch(route+(query.size?'?'+query:''),{
        headers:{Accept:'application/json',[queryContractHeader]:queryContract},signal:controller.signal,
      });
    } catch(error) {
      if(requestAuthRevision!==state.authRevision)throw new DOMException('', 'AbortError');
      if(state.accessScope&&error.name!=='AbortError')failUnverifiedAccess();
      throw error;
    }
    const serverContract=response.headers?.get(queryContractHeader);
    if(requestAuthRevision!==state.authRevision)throw new DOMException('', 'AbortError');
    const scope=response.headers?.get('X-JJAM-TONG-Access-Scope');
    const revisionHeader=response.headers?.get('X-JJAM-TONG-Access-Revision');
    if(response.status===401&&state.accessScope){
      state.authRevision=(state.authRevision||0)+1;
      updateAccessScope('denied',401);
    }else if(state.accessScope||scope!=null||revisionHeader!=null){
      const revision=Number(revisionHeader);
      const validScope=/^(?:unconfirmed|denied|(?:0\.0|1\.[01])\.[a-f0-9]{64})$/.test(scope);
      const validRevision=/^[1-9][0-9]*$/.test(revisionHeader)&&Number.isSafeInteger(revision);
      if(serverContract!==queryContract||!validScope||!validRevision){
        if(state.accessScope)failUnverifiedAccess();
        throw new QueryContractError(serverContract);
      }
      if(revision<(state.accessRevision||0))throw new DOMException('', 'AbortError');
      state.accessRevision=revision;
      updateAccessScope(scope,response.status);
    }
    const responseRevision=state.accessRevision;
    if ([401,403].includes(response.status)) throw new AccessError(response.status,state.accessScope);
    if (serverContract!==queryContract) throw new QueryContractError(serverContract);
    let data;
    try { data=await response.json(); } catch { throw new Error('서버 응답을 읽을 수 없습니다.'); }
    if(responseRevision!==state.accessRevision||requestAuthRevision!==state.authRevision)throw new DOMException('', 'AbortError');
    if (!response.ok) {
      if (data.error==='QUERY_CONTRACT_MISMATCH') throw new QueryContractError(serverContract);
      throw new Error(data.message||data.error||'조회에 실패했습니다.');
    }
    if(scope&&data&&typeof data==='object')responseScopes.set(data,responseRevision);
    return data;
  }
  function showPageError(error, slot) {
    const page=$('pageState');
    page.dataset.request=slot;
    page.hidden=false;
    page.className='page-state error';
    page.textContent=error.message+($('workspace').hidden?'':' 마지막으로 확인한 근거를 표시합니다.');
  }
  const message=error=>error instanceof Error?error.message:text(error);
  async function optionalComparison(revision){try{const data=await api('/api/service/comparison',{},'comparison');return current('comparison',revision)?data:null;}catch(error){return error.name==='AbortError'||!current('comparison',revision)?null:{error:message(error)};}}
  function metric(label,value){return el('div',{},[el('dt',{text:label}),el('dd',{text:value??0})]);}
  function formatDate(value){const d=new Date(value);return value&&!Number.isNaN(+d)?d.toLocaleString('ko-KR'):text(value||'수집 시각 없음');}
  function causeText(summary,scope){if(!summary)return scope+' 호출 위치 사유를 확인할 수 없습니다.';if(summary.availability==='NOT_COLLECTED')return scope+' 호출 위치 사유는 이 분석본에서 수집되지 않았습니다. 0 또는 해결됨을 뜻하지 않습니다.';if(summary.availability==='INVALID')return scope+' 호출 위치 사유 형식이 유효하지 않아 판정에 사용하지 않았습니다.';const counts=Object.entries(summary.counts||{}).map(([c,n])=>(causeLabels[c]||c)+' '+n+'개').join(' · ')||'0개',missing=summary.missingReasonCallsiteCount?' · 사유 코드 없음 '+summary.missingReasonCallsiteCount+'개':'';return scope+' 호출 위치 '+(summary.callsiteCount??'—')+'개 · '+counts+missing+(summary.availability==='PARTIAL'?' · 부분 수집':'');}
  function renderCausePanel(summary){$('wholeCauseSummary').textContent=causeText(summary,'전체 분석');const details=$('wholeCauseDetails');details.replaceChildren(el('p',{class:'helper',text:'출처 '+((summary?.availability==='COLLECTED'||summary?.availability==='PARTIAL')?'metrics.resolutionReasonCounts':'수집 상태')+' · 분석기 해석 결과 분류이며 근본 원인이나 정확도를 뜻하지 않습니다.'}));if(summary?.counts){const list=el('dl',{class:'cause-counts'});Object.entries(summary.counts).forEach(([c,n])=>list.append(el('div',{},[el('dt',{text:causeLabels[c]||c}),el('dd',{text:n+'개'})])));details.append(list);}}
  function notices(target,items=[]){target.replaceChildren();if(!items.length)return;const notice=i=>el('div',{class:'notice'},[el('strong',{text:i.code}),document.createTextNode((i.count!=null?' '+i.count+' · ':' ')+text(i.message))]);if(items.length>2){const d=el('details',{class:'notice-summary'},[el('summary',{text:items.length+'개 분석 제한 사항'})]);items.forEach(i=>d.append(notice(i)));target.append(d);}else items.forEach(i=>target.append(notice(i)));}
  function identity(v,fallback){if(!v||typeof v!=='object')return fallback;const revision=text(v.revision||v.version||v.label||v.displayName||v.capturedAt||fallback),sha=v.sourceSha256||v.source_sha256;return sha?revision+' · source '+String(sha).slice(0,12):revision;}
  function shortIdentity(v,fallback){if(!v||typeof v!=='object')return fallback;const revision=text(v.revision||v.version||v.label||v.displayName||v.capturedAt||fallback);return /^[a-f0-9]{40,64}$/i.test(revision)?revision.slice(0,12):revision;}
  function identityDetails(label,v){const full=v&&(v.sourceSha256||v.source_sha256);return full?el('details',{},[el('summary',{text:label+' 전체 source hash'}),el('code',{text:full})]):null;}
  function renderComparison(comparison){state.comparison=comparison?.error?null:comparison||null;const panel=$('comparisonContext'),filter=$('impactFilterWrap');panel.replaceChildren();filter.hidden=!state.comparison||!['AVAILABLE','PARTIAL'].includes(state.comparison.availability);if(!comparison){panel.hidden=true;state.impact='all';$('impactFilter').value='all';return;}panel.hidden=false;if(comparison.error){panel.className='comparison-context error';panel.append(el('h3',{text:'스냅샷 비교를 불러올 수 없음'}),el('p',{text:comparison.error+' 현재 스냅샷 탐색은 유지합니다.'}),el('button',{id:'retryComparison',class:'more',type:'button',text:'비교 다시 시도'}));$('retryComparison').addEventListener('click',loadComparison);return;}panel.className='comparison-context';const availability=text(comparison.availability||'UNKNOWN'),baseline=identity(comparison.baseline,'기준 스냅샷 없음'),now=identity(comparison.current,'현재 스냅샷'),limited=availability!=='AVAILABLE',detail=el('details',{},[el('summary',{text:'비교 세부 정보'})]);const labels={AVAILABLE:'비교 가능',PARTIAL:'부분 비교',INCOMPATIBLE:'비교 불가',NOT_CONFIGURED:'기준선 없음',UNRESOLVED:'비교 미해결',UNKNOWN:'비교 상태 미확인'};panel.classList.toggle('warning',limited);panel.append(el('h3',{text:'변경 비교 · '+(labels[availability]||availability)}));if(limited)panel.append(el('p',{class:'helper',text:availability==='NOT_CONFIGURED'?'기준선을 설정하면 변경 영향을 조회할 수 있습니다.':availability==='INCOMPATIBLE'?'저장소 출처 또는 수집 정책이 달라 변경 영향으로 해석할 수 없습니다.':'제한·판정 불가 상태가 있습니다. 비교 세부 정보를 확인하세요.'}));detail.append(el('p',{text:'기준: '+baseline+' → 현재: '+now}));for(const entry of [['기준',comparison.baseline],['현재',comparison.current]]){const details=identityDetails(...entry);if(details)detail.append(details);}const counts=comparison.counts||{};if(Object.keys(counts).length){const list=el('div',{class:'comparison-counts'});['added','modified','removed','impacted','unchanged','unknown'].forEach(k=>{if(counts[k]!=null)list.append(el('span',{class:'comparison-count',text:(changeLabels[k.toUpperCase()]||k)+' '+counts[k]+'개'}));});detail.append(list);}const limits=comparison.limitations||[];if(limits.length)detail.append(el('p',{class:'helper',text:'제한: '+limits.map(i=>typeof i==='string'?i:i.message||i.code).join(' · ')}));panel.append(detail);}
  function status(item){return changeLabels[item.changeStatus]?item.changeStatus:'UNKNOWN';}
  function badge(s){return el('span',{class:'change-badge change-'+s.toLowerCase(),title:s,text:changeLabels[s]||s});}
  function version(item){return item.snapshotVersion==='baseline'?'baseline':'current';}
  function clearSelection(message='목록에서 메서드 또는 API를 선택하세요.'){begin('methodDetail');begin('graph');begin('impactEvidence');begin('runtimeList');begin('runtimeTrace');begin('evidenceInputs');state.selected=null;state.selectedRoute=null;state.changedMethodIds=new Map();state.graph=null;$('privateGraphLegend').hidden=true;state.graphMethodId=null;state.selectedEdge=null;state.runtimeSelection=null;state.runtimeResponse=null;state.runtimeTraces=[];state.runtimeOffset=0;state.runtimeMore=false;state.selectedTrace=null;$('detailTitle').textContent='아직 선택되지 않음';$('detailSummary').textContent=message;$('detailBody').hidden=true;$('detailCauseSummary').textContent='';$('impactEvidence').hidden=true;$('impactEvidenceList').replaceChildren();$('graphTitle').textContent='메서드를 선택하세요';setState('graphState',message);$('graphNodes').replaceChildren();$('graphEdges').replaceChildren();$('graphNotes').replaceChildren();$('callsiteList').replaceChildren();$('callsiteCauseSummary').textContent='';$('callsiteDetail').replaceChildren();$('callsiteDetail').hidden=true;$('retryGraph').hidden=true;resetRuntimePanel();}
  function retry(kind,visible){$(kind==='graph'?'retryGraph':kind==='methods'?'retryMethods':kind==='classes'?'retryClasses':'retryEndpoints').hidden=!visible;}
  async function loadComparison(){const rev=begin('comparison'),comparison=await optionalComparison(rev);if(current('comparison',rev))renderComparison(comparison);}
  async function loadSummary() {
    const revision=begin('summary'), tab=state.tab;
    const viewSlots=[tab+'List','methodDetail','graph'];
    const viewRevisions=viewSlots.map(slot=>state.revisions[slot]);
    const viewUnchanged=()=>state.tab===tab&&
      viewSlots.every((slot,index)=>state.revisions[slot]===viewRevisions[index]);
    let loadingList=false;
    $('pageState').dataset.request='summary';
    $('pageState').hidden=false;
    $('pageState').className='page-state loading';
    $('pageState').textContent='서비스 분석 정보를 불러오는 중…';
    try {
      const data=await api('/api/service/summary',{},'summary');
      if (!current('summary',revision)||!viewUnchanged()) return;
      const generation={workspace_generation:data.workspaceGeneration};
      const [comparison,context]=await Promise.all([
        data.comparison||api('/api/service/comparison',generation,'summary').catch(error=>({error:message(error)})),
        api('/api/service/runtime-context',generation,'summary').catch(error=>{
          if (error instanceof QueryContractError) throw error;
          return {bindings:[],error:message(error)};
        }),
      ]);
      if (!current('summary',revision)||!viewUnchanged()) return;
      loadingList=true;
      await loadList(tab,true,undefined,{data,revision,comparison,context});
    } catch (error) {
      if (!current('summary',revision)||error.name==='AbortError'||(!loadingList&&!viewUnchanged())) return;
      if (!(error instanceof QueryContractError||error instanceof UnverifiedAccessError)) {
        clearSelection();
        $('workspace').hidden=true;
      }
      showPageError(error,'summary');
    } finally {
      const page=$('pageState');
      if (current('summary',revision)&&page.dataset.request==='summary'&&page.className==='page-state loading') {
        page.hidden=true;
      }
    }
  }
  function renderSummary(data){const service=data.service||{},metrics=data.metrics||{},issues=[...(data.limitations||[]),...(data.fileDiagnostics||[]).map(i=>({...i,message:i.path+' · '+i.message}))];$('serviceName').textContent=text(service.name||'서비스 소스 분석');$('revision').textContent=service.revision||shortIdentity(service,'소스 revision 없음');$('serviceContext').textContent='API와 메서드에서 호출 후보를 탐색하고, 같은 버전의 저장 Trace를 확인합니다.';$('capturedAt').textContent='수집 '+formatDate(service.capturedAt);$('sourceMeta').textContent=service.dirty?'소스 기준 · 수집 당시 작업 트리 수정 있음':'소스 기준 · 실행 증거는 별도 확인';const unresolved=Number(metrics.unresolvedCallCount)||0,failed=Number(metrics.failedFiles)||0;$('analysisStatus').classList.toggle('warning',!!(issues.length||unresolved||failed));$('analysisStatus').textContent=issues.length||unresolved||failed?'분석 제한 '+issues.length+' · 미해결 '+unresolved+' · 파싱 실패 '+failed+' · 세부 정보 확인':'정적 호출 후보 · 실제 실행은 저장 Trace에서 확인';$('metrics').replaceChildren(metric('소스 파일',metrics.sourceFiles),metric('파싱됨',metrics.parsedFiles),metric('메서드',metrics.methodCount),metric('API',metrics.routeCount),metric('호출 후보',metrics.edgeCount),metric('미해결',metrics.unresolvedCallCount),metric('추상 선언',metrics.abstractDeclarations),metric('분석 시간',metrics.analysisSeconds==null?'—':Number(metrics.analysisSeconds).toFixed(2)+'s'));$('routeCount').textContent=metrics.routeCount??0;$('classCount').textContent=metrics.classCount??metrics.methodBearingClassCount??'—';$('methodCount').textContent=metrics.methodCount??0;$('sourceDetails').replaceChildren(...[['revision',service.revision],['source sha256',service.sourceSha256],['captured at',service.capturedAt],['source revision',service.dirty?'수집 당시 Git 작업 트리에 수정 있음':'수집 당시 Git 작업 트리 수정 없음'],['source scope',service.scope],['schema',data.schema],['failed files',metrics.failedFiles],['max RSS (bytes)',metrics.maxRssBytes],...Object.entries(data.provenance||{})].map(([k,v])=>el('div',{},[el('dt',{text:k}),el('dd',{text:v})])));const select=$('moduleFilter');select.replaceChildren(el('option',{value:'',text:'전체 모듈'}),...(data.modules||[]).map(m=>el('option',{value:m.id,text:m.name+' · API '+m.routes+' · 메서드 '+m.methods})));select.value=state.module;notices($('limitations'),issues);}
  function comparisonActive(){return !!state.comparison&&state.comparison.availability!=='NOT_CONFIGURED';}
  function versionParams(v=state.snapshotVersion){return {version:v==='baseline'?'baseline':'current'};}
  function listParams(kind,offset){const version=versionParams();if(kind==='classes')return {module:state.module,q:state.q,offset,limit:80,...version};return {module:state.module,q:state.q,offset,limit:80,...version,...(kind==='methods'?{focus:state.className?'all':state.focus,class_name:state.className||null,include_private:state.includePrivate}:{impact:state.impact})};}
  function listMeta(kind){return kind==='methods'?{key:'methods',offset:'methodOffset',more:'methodMore',list:'methodList',state:'methodState',button:'moreMethods'}:kind==='classes'?{key:'classes',offset:'classOffset',more:'classMore',list:'classList',state:'classState',button:'moreClasses'}:{key:'endpoints',offset:'endpointOffset',more:'endpointMore',list:'endpointList',state:'endpointState',button:'moreEndpoints'};}
  function listRoute(kind){return kind==='classes'?'/api/service/classes':'/api/service/'+kind;}
  function apiPresentation(route){return JjamPresentation.metadata(route);}
  function syncApiRoleFilter(items){const counts=JjamPresentation.view(items).counts,wrap=$('apiRoleFilterWrap'),select=$('apiRoleFilter');wrap.hidden=!items.length;select.value=state.apiRole;return counts;}
  const methodSearchScope = el('details',{class:'helper'});
  $('methodState').after(methodSearchScope);

  function clearMethodSearchScope() {
    $('hiddenMethods').textContent='';
    methodSearchScope.hidden=true;
    methodSearchScope.replaceChildren();
  }

  function methodSnapshotIdentity(snapshot) {
    const {revision,sourceSha256,capturedAt}=snapshot?.service??{};
    // A source digest can recur across separate collections of the same inputs.
    if (typeof sourceSha256!=='string'||!/^[0-9a-f]{64}$/.test(sourceSha256)) return null;
    const instant=typeof capturedAt==='string'&&
      /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.\d{1,9})?Z$/.exec(capturedAt);
    if (!instant) return null;
    // Date normalizes some invalid dates and cannot round-trip nanoseconds.
    const second=new Date(instant[1]+'Z');
    if (!Number.isFinite(+second)||!second.toISOString().startsWith(instant[1]+'.')) return null;
    return JSON.stringify([snapshot?.schema,revision,sourceSha256,capturedAt]);
  }

  function renderMethodSearch(data, shown) {
    const {filters,snapshot,hiddenCount,matchStatus}=data;
    const service=snapshot?.service;
    const hidden=Number.isInteger(hiddenCount)&&hiddenCount>0;
    const filtered=hidden?'일치하는 선언 '+hiddenCount+'개가 표시 필터에 가려졌습니다.':'표시 필터로 일부 선언이 숨겨졌습니다.';
    const outcomes={
      FILTERED_OUT:filtered,
      NO_COLLECTED_MATCH:'이 검색 범위에서 수집한 소스 선언 중 일치하는 항목이 없습니다.',
      OUT_OF_RANGE:'이 페이지에 표시할 선언이 없습니다.',
    };
    const partial=snapshot?.parseStatus==='PARTIAL';
    const parseStatus=partial?'부분 수집 · 스냅샷에 파싱하지 못한 파일이 있습니다.':
      snapshot?.parseStatus==='NO_RECORDED_FAILURES'?'기록된 파싱 실패 없음':'소스 파싱 상태를 확인할 수 없습니다.';
    const message=Object.hasOwn(outcomes,matchStatus)?outcomes[matchStatus]:
      shown?'총 '+(data.total??shown)+'개 중 '+shown+'개를 표시합니다.':'검색 결과의 상태를 확인할 수 없습니다.';
    setState('methodState',message+(snapshot?.parseStatus==='NO_RECORDED_FAILURES'?'':' '+parseStatus));
    $('hiddenMethods').textContent=hidden&&matchStatus!=='FILTERED_OUT'?filtered:'';

    const fields=[
      ['검색어',filters?.q===''?'전체':filters?.q],
      ['모듈',filters?.module===null?'전체 수집 모듈':filters?.module],
      ['표시 범위',filters?.focus==='all'?'전체 수집 선언':filters?.focus==='connected'?'연결됨':null],
      ['private 필터',filters?.include_private===true?'private 포함':filters?.include_private===false?'private 제외':null],
      ['수집 범위',service?.scope],
      ['소스 리비전',service?.revision],
      ['소스 SHA-256',service?.sourceSha256],
      ['수집 시각',service?.capturedAt],
      ['스키마',snapshot?.schema],
      ['파서',snapshot?.provenance?.parser],
      ['파싱 상태',parseStatus],
      ['파싱 실패 파일',snapshot?.metrics?.failedFiles],
      ['런타임',service?.runtime==='not-collected'?'런타임 미수집':service?.runtime],
      ['산출물',service?.artifact==='not-linked'?'산출물 미연결':service?.artifact],
    ];
    const details=el('dl',{class:'details-list'},fields.map(([label,value])=>
      el('div',{},[el('dt',{text:label}),el('dd',{text:value??'확인할 수 없음'})])));
    const limitations=el('div',{class:'notices'});
    notices(limitations,snapshot?.limitations??[]);
    methodSearchScope.replaceChildren(el('summary',{text:'검색 범위와 수집 근거'}),details,limitations);
    methodSearchScope.hidden=false;
  }

  async function loadList(kind, reset, selectionMessage, refresh) {
    if (!refresh) clearTimeout(searchTimer);
    const methods=kind==='methods', listSlot=kind+'List';
    const slot=refresh?'summary':listSlot, revision=refresh?.revision??begin(slot);
    const listRevision=state.revisions[listSlot];
    const meta=listMeta(kind),stateId=meta.state,offsetKey=meta.offset;
    const more=$(meta.button),list=$(meta.list);
    const detailRevision=state.revisions.methodDetail, graphRevision=state.revisions.graph;
    const active=()=>current(slot,revision)&&(!refresh||(state.revisions[listSlot]===listRevision&&
      state.tab===kind&&state.revisions.methodDetail===detailRevision&&state.revisions.graph===graphRevision));
    function commitSummary() {
      if (!refresh) return;
      begin('endpointsList'); begin('methodsList');
      clearSelection('분석 정보를 갱신하는 중입니다.');
      begin('classesList'); begin('runtimeContext'); begin('comparison');
      invalidateApplications();
      const {data,comparison,context}=refresh;
      state.runtimeContext=context;
      state.summaryIdentity=methodSnapshotIdentity(data);
      state.workspaceGeneration=data.workspaceGeneration||null;
      $('autoRefreshWrap').hidden=!state.workspaceGeneration;
      renderPipelineState(data.workspaceStatus);
      renderSummary(data);
      renderCausePanel(data.resolutionReasonSummary);
      renderComparison(comparison);
      $('snapshotFilterWrap').hidden=!comparison?.baseline;
      if (!comparison?.baseline) state.snapshotVersion='current';
      $('snapshotFilter').value=state.snapshotVersion;
      renderExplorationScope();
      if ($('applicationPanel').open) void loadApplications(true);
      renderRuntimeScope(context);
      void loadCollectionStatus();
      $('pageState').hidden=true; $('workspace').hidden=false;
      state.didAutoSelect=false;
    }
    function clearPreviousResults() {
      if (reset) {
        list.replaceChildren();
        state[kind]=[];
        state[offsetKey]=0;
      }
      if (methods) clearMethodSearchScope();
      if (selectionMessage) clearSelection(selectionMessage);
    }
    if (reset&&!refresh) list.hidden=true;
    if (methods&&!refresh) methodSearchScope.hidden=true;
    if (selectionMessage) { begin('methodDetail'); begin('graph'); }
    if (!refresh) {
      more.hidden=true;
      retry(kind,false);
      setState(stateId,'서버에서 검색하는 중…','loading');
    }
    try {
      const params=listParams(kind,reset?0:state[offsetKey]);
      if (refresh) {
        params.workspace_generation=refresh.data.workspaceGeneration??null;
        if (!refresh.comparison?.baseline) params.version='current';
      }
      const data=await api(listRoute(kind),params,slot);
      if (!active()) return;
      const items=(data.items??[]).map(item=>({...item,snapshotVersion:item.snapshotVersion||data.snapshotVersion||params.version}));
      let first=null;
      if (kind==='endpoints'&&reset) {
        const previous=state.selectedRoute;
        const sameSnapshot=refresh&&previous&&state.summaryIdentity&&
          methodSnapshotIdentity(refresh.data)===state.summaryIdentity&&
          (refresh.data.workspaceGeneration||null)===state.workspaceGeneration&&
          version(previous)==='current'&&params.version==='current';
        const retained=sameSnapshot&&JjamPresentation.view(items,state.apiRole).shown.find(item=>
          item.id===previous.id&&item.module===previous.module&&version(item)==='current');
        first=retained||JjamPresentation.initialEndpointSelection(items,refresh?.context||state.runtimeContext,
          {snapshotVersion:params.version,role:state.apiRole}).item;
      }
      const selection=first&&refresh ? await readSelection(first,slot,active,params.workspace_generation) : null;
      if (!active()) return;
      commitSummary();
      list.hidden=false;
      retry(kind,false);
      clearPreviousResults();
      if (methods) {
        const snapshot=methodSnapshotIdentity(data.snapshot);
        const identitiesKnown=snapshot!==null&&state.methodSnapshot!==null;
        if (!reset&&(!identitiesKnown||snapshot!==state.methodSnapshot)) {
          const message=identitiesKnown?'검색 결과의 소스 버전이 달라졌습니다.':
            '검색 결과가 같은 소스 스냅샷인지 확인할 수 없습니다.';
          state.methods=[];
          renderList(kind);
          clearSelection(message);
          throw new Error(message+' 처음부터 다시 검색하세요.');
        }
        state.methodSnapshot=snapshot;
      }
      state[meta.key+'Total']=data.total;
      state[meta.more]=!!data.hasMore;
      if (kind==='endpoints') {
        state.endpointPresentationCounts=data.presentationCounts||(reset?null:state.endpointPresentationCounts);
        state.endpointPresentationHiddenReasons=data.presentationHiddenReasons||(reset?null:state.endpointPresentationHiddenReasons);
      }
      state[kind].push(...items);
      state[offsetKey]=(data.offset??0)+items.length;
      renderList(kind);
      const shown=state[kind].length;
      if (methods) renderMethodSearch(data,shown);
      if (first&&!state.didAutoSelect&&!state.selectedRoute) {
        state.didAutoSelect=true;
        if (selection) commitSelection(first,selection,first);
        else select(first);
      }
    } catch (error) {
      if (active()&&error.name!=='AbortError') {
        if (refresh&&error instanceof QueryContractError) throw error;
        list.hidden=false;
        if (error instanceof QueryContractError) {
          if (methods) methodSearchScope.hidden=!methodSearchScope.children.length;
          setState(stateId,error.message+' 이전 조회 결과가 있으면 그대로 표시합니다.','error');
        } else {
          commitSummary();
          more.hidden=true;
          clearPreviousResults();
          setState(stateId,error.message,'error');
        }
        retry(kind,true);
      }
    }
  }

  function renderList(kind,total){
    const meta=listMeta(kind),items=state[meta.key],label=kind==='methods'?'메서드':kind==='classes'?'클래스':'API';
    const inventory=kind==='endpoints'?JjamPresentation.endpointInventoryStatus(items,{rawTotal:total??state[meta.key+'Total']??items.length,role:state.apiRole,hasMore:state[meta.more]}):null;
    const shown=inventory?inventory.shown:items;
    $(meta.list).replaceChildren(...shown.map(i=>kind==='methods'?methodRow(i):kind==='classes'?classRow(i):endpointRow(i)));
    if(inventory){
      syncApiRoleFilter(items);
      const counts=inventory.roleCounts,reason=state.apiRole==='all'?'':((state.endpointPresentationHiddenReasons||{})[state.apiRole]||'EXPLICIT_'+state.apiRole.toUpperCase()+'_ROLE');
      setState(meta.state,inventory.message+' · 현재 불러온 범위 역할 수: 업무 '+counts.business+' · 관리 '+counts.management+' · 내부 '+counts.internal+' · 미분류 '+counts.unknown+(inventory.hiddenCount?' · 현재 표시 정책으로 '+inventory.hiddenCount+'개 숨김 ('+reason+')':''));
    }else setState(meta.state,!items.length?'조건에 맞는 '+label+'가 없습니다.':'총 '+(total??state[meta.key+'Total']??items.length)+'개 중 '+items.length+'개를 표시합니다.');
    $(meta.button).hidden=!state[meta.more];
  }
  function row(cls,item,children){const selected=cls==='class'?state.tab==='classes'&&state.className===item.className&&state.module===item.module:state.selected?.id===item.id||state.selectedRoute?.id===item.id;const b=el('button',{type:'button',class:'result '+cls+(selected?' selected':'')},children);b.addEventListener('click',()=>cls==='class'?selectClass(item):select(item));return b;}
  function endpointRow(route){const handler=route.handlerId?short(route.controller)+' · handler 연결됨':'handler 연결 불가 · 추정하지 않음',s=status(route),presentation=apiPresentation(route),provenance=presentation.provenance,source=provenance.source||provenance.state||provenance.reason||'미확인';return row('endpoint',route,[el('span',{class:'verb '+(route.resolution==='unresolved'?'unresolved':'').trim(),text:route.httpMethod}),el('span',{},[el('b',{text:route.path}),el('small',{title:text(route.controller)+' · '+text(route.module)+' · '+version(route),text:handler+' · '+sourceLocation(route.source?.path,route.source?.line)+' · '+text(route.module)+' · '+version(route)}),el('small',{class:'api-role '+presentation.role,text:{business:'업무 API',management:'관리 API',internal:'내부 API',unknown:'분류 미설정'}[presentation.role]+' · '+source})]),...(comparisonActive()?[badge(s)]:[])]);}
  function classRow(item){return row('class',item,[el('span',{class:'verb',text:'C'}),el('span',{},[el('b',{text:item.className}),el('small',{text:text(item.module)+' · 수집 메서드 '+text(item.methodCount)+'개 · private '+text(item.privateMethodCount)+'개 · API handler '+text(item.endpointCount)+'개'})]),el('span',{class:'counts',text:'메서드 보기'})]);}
  function methodRow(method){const flags=[method.visibility,method.kind==='constructor'?'constructor':'',method.abstract?'abstract':'',method.static?'static':''].filter(Boolean).join(' · ');return row('method',method,[el('span',{class:'verb',text:method.kind==='constructor'?'new':'ƒ'}),el('span',{},[el('b',{text:short(method.className)+'.'+method.name}),el('small',{text:(flags?flags+' · ':'')+sourceLocation(method.path,method.line)})]),el('span',{class:'counts',text:'in '+(method.incoming??0)+' · out '+(method.outgoing??0)})]);}
  function selectClass(item){state.module=item.module;state.className=item.className;state.q='';$('moduleFilter').value=item.module;$('search').value='';state.focus='all';document.querySelectorAll('[data-focus]').forEach(c=>c.setAttribute('aria-pressed',String(c.dataset.focus==='all')));$('methodsHeading').textContent=short(item.className)+' 메서드';activateTab('methods');}
  function methodLabel(method,fallback='변경 대상'){return method?short(method.className)+'.'+method.name:fallback;}
  async function loadCollectionStatus(){const rev=begin('collectionHealth');try{const data=await api('/api/service/collection-status',{},'collectionHealth');if(!current('collectionHealth',rev))return;const panel=$('collectionState');panel.hidden=data.status==='NOT_CONFIGURED';const view=JjamPresentation.collectionHealth(data);const wasOpen=!!panel.querySelector('details')?.open;const details=el('details',{},[el('summary',{text:'무결성·수집 출처 확인'}),...view.details.map(item=>el('p',{text:item.module+' · '+item.text}))]);details.open=wasOpen;panel.replaceChildren(el('span',{text:view.text}),details);panel.className='helper '+(view.warning?'error':'');}catch(error){if(current('collectionHealth',rev)&&error.name!=='AbortError'){const panel=$('collectionState');panel.hidden=false;panel.textContent='Trace 수집 상태를 확인할 수 없습니다. 저장된 Trace의 존재와 별개입니다.';}}}
  function focusSourceFrom(panel){
    const focused=document.activeElement;
    if(focused&&panel.contains(focused)&&!$('detailBody').hidden){
      $('navigateMethod').focus();
      if(document.activeElement!==focused)return focused;
    }
  }
  function discardFederation(restoreFocus=false){
    const panel=$('federationPanel');
    const displaced=restoreFocus&&focusSourceFrom(panel);
    if(displaced)displacedFederationFocus.add(displaced);
    renderFederation.lastKey=null;
    panel.replaceChildren();
    panel.hidden=true;
  }
  function renderFederation(data,selection){
    if(responseScopes.has(data)&&responseScopes.get(data)!==state.accessRevision)return;
    const traceId=state.selectedTrace?.traceId,panel=$('federationPanel');
    const federation=data.federation;
    const key=JSON.stringify({selection,traceId,generation:state.workspaceGeneration,
      federation:federation&&{...federation,members:(federation.members||[]).map(
        member=>({...member,trace:member.trace&&{...member.trace,source:undefined}}))}});
    if(!panel.hidden&&renderFederation.lastKey===key)return;
    renderFederation.lastKey=key;
    JjamFederation.render(panel,federation,async(memberId,methodId,activation)=>{
      if(state.runtimeSelection!==selection||state.selectedTrace?.traceId!==traceId)return;
      const trace=state.selectedTrace;
      const scope=state.accessScope;
      const result=await api('/api/service/federated-graph',
        {...runtimeDetailParams(selection,traceId),target_member_id:memberId,target_method_id:methodId},'federatedGraph');
      if(state.runtimeSelection!==selection||state.selectedTrace!==trace||!activation.current())return;
      if(responseScopes.has(result)&&responseScopes.get(result)!==state.accessRevision)return;
      if(scope!==state.accessScope||!result.graph)renderFederation(result,selection);
      const restoreFocus=displacedFederationFocus.has(activation.button)&&document.activeElement===$('navigateMethod');
      activation.show(result,restoreFocus);
    });
  }
  function runtimeAvailability(value){return {LINKED:'같은 버전 연결됨',NOT_CONFIGURED:'연결 설정 없음',MISMATCH:'빌드·소스 불일치',UNRESOLVED:'선택 심볼 미해결'}[value]||text(value||'상태 미확인');}
  function runtimeBasis(value){return value==='HTTP_ROUTE_OBSERVED'?'HTTP 메서드·경로를 직접 관측한 SERVER Trace':value==='HANDLER_EXECUTION_CANDIDATE'?'handler 실행 기반 Trace 후보 (API URL 직접 관측 아님)':value==='METHOD_EXECUTION_CANDIDATE'?'메서드 실행 기반 Trace 후보':text(value||'선택별 저장 Trace 조회');}
  function resetAdditionalEvidence(close=false){
    if(close)for(const id of ['logEvidenceDetails','logEvidenceReasons','sbomEvidenceDetails','sbomEvidenceReasons'])$(id).open=false;
    Object.assign(state,{evidenceLogs:[],evidenceLogOffset:0,evidenceLogMore:false,evidenceLogData:null,evidenceSelectionKey:'',sbomItems:[],sbomOffset:0,sbomMore:false,sbomQuery:'',sbomComponentId:'',sbomRelationshipOffset:0,sbomRelationshipMore:false,sbomRelationships:[],sbomDetail:null,sbomData:null,evidenceRequest:null});
    $('additionalEvidenceSummary').textContent='선택한 API 또는 메서드를 확인하면 같은 선택·버전의 추가 근거 입력을 조회합니다.';
    setState('additionalEvidenceState','');$('retryAdditionalEvidence').hidden=true;
    $('logEvidenceSummary').textContent='로그 메타데이터';$('sbomEvidenceSummary').textContent='SBOM 구성요소 목록';
    for(const id of ['logEvidenceList','sbomEvidenceList','sbomRelationshipList','logEvidenceReasonList','sbomEvidenceReasonList'])$(id).replaceChildren();
    $('moreLogEvidence').hidden=true;$('moreSbomEvidence').hidden=true;$('moreSbomRelationships').hidden=true;$('sbomComponentDetail').hidden=true;$('sbomEvidenceSearch').value='';$('sbomEvidencePage').textContent='';
    $('sbomComponentSummary').textContent='';
    for(const id of ['moreLogEvidence','moreSbomEvidence','moreSbomRelationships'])$(id).disabled=false;
  }
  function discardAdditionalEvidence(error){
    focusSourceFrom($('additionalEvidence'));
    begin('evidenceInputs');
    resetAdditionalEvidence(true);
    setState('additionalEvidenceState',error.message,'error');
  }
  function resetIntegrityPanel(){begin('traceIntegrity');integrityRequests.clear();const panel=$('traceIntegrityPanel'),retry=$('retryTraceIntegrity');delete panel.dataset.querySignature;panel.hidden=true;panel.replaceChildren();retry.hidden=true;if(!retry.dataset.bound){retry.dataset.bound='true';retry.addEventListener('click',()=>state.selectedTrace&&state.runtimeSelection&&loadTraceIntegrity(state.runtimeSelection,state.selectedTrace.traceId));}}
  function resetRuntimePanel(closeEvidence=false){const panel=$('runtimePanel');panel.hidden=true;$('runtimeContext').replaceChildren();$('runtimeSummary').textContent='API는 직접 관측한 경로와 handler 실행 후보를 구분합니다. 자동 확인은 수집기가 저장한 결과를 주기적으로 조회합니다.';resetAdditionalEvidence(closeEvidence);resetIntegrityPanel();setState('runtimeState','');$('runtimeList').replaceChildren();$('moreRuntime').hidden=true;$('retryRuntime').hidden=true;$('traceDetail').hidden=true;$('traceSpans').replaceChildren();discardFederation();$('retryTrace').hidden=true;}
  function runtimeSelectionFor(item,method){const snapshot=method?.snapshotVersion||version(item);return item?.httpMethod&&item.handlerId?{endpoint_id:item.id,version:snapshot,label:item.httpMethod+' '+item.path}:{method_id:method?.id||item?.id,version:snapshot,label:methodLabel(method,'선택한 메서드')};}
  function runtimeSelectionParams(selection){return {...versionParams(selection.version),...(selection.endpoint_id?{endpoint_id:selection.endpoint_id,match:state.runtimeMatch}:{method_id:selection.method_id})};}
  function runtimeParams(selection,offset=0){return {...runtimeSelectionParams(selection),limit:30,offset};}
  function runtimeDetailParams(selection,id){return {...runtimeSelectionParams(selection),trace_id:id};}
  function evidenceSelectionKey(selection,traceId=''){return [selection?.endpoint_id||selection?.method_id||'',selection?.version||'',selection?.endpoint_id?state.runtimeMatch:'method',traceId,state.workspaceGeneration||''].join('|');}
  function evidenceParams(selection,traceId='',action='reset'){
    return {...runtimeSelectionParams(selection),...(traceId?{trace_id:traceId}:{}),limit:20,offset:action==='logs'?state.evidenceLogOffset:0,sbom_q:state.sbomQuery,sbom_offset:action==='components'?state.sbomOffset:0,sbom_limit:20,...(state.sbomComponentId?{sbom_component_id:state.sbomComponentId,sbom_relationship_offset:action==='relationships'?state.sbomRelationshipOffset:0,sbom_relationship_limit:20}:{})};
  }
  function bindAdditionalEvidence(){
    const retry=$('retryAdditionalEvidence'),traceId=()=>state.evidenceSelectionKey.split('|').slice(-2,-1)[0];if(retry.dataset.bound)return;retry.dataset.bound='true';
    const panel=$('additionalEvidence');
    panel.addEventListener('click',async event=>{
      const details=event.target.closest('summary')?.parentElement;
      const selection=state.runtimeSelection, selectedTrace=state.selectedTrace?.traceId;
      if(details?.tagName!=='DETAILS'||!state.accessScope||details.open||!selection)return;
      event.preventDefault();
      if(details.parentElement===panel){
        if(await loadAdditionalEvidence(selection,true,selectedTrace))details.open=true;
        return;
      }
      // Revalidate nested disclosures without replacing the focused summary or cached page.
      const key=state.evidenceSelectionKey;
      const active=()=>details.isConnected&&state.evidenceSelectionKey===key&&state.runtimeSelection===selection;
      try{
        await api('/api/service/evidence-inputs',evidenceParams(selection,selectedTrace),'evidenceDisclosure');
        if(active())details.open=true;
      }catch(error){
        if(!active()||error.name==='AbortError')return;
        if(error instanceof AccessError)discardAdditionalEvidence(error);
        else setState('additionalEvidenceState',error.message,'error');
      }
    });
    retry.addEventListener('click',()=>{const request=state.evidenceRequest;if(request&&request.selection===state.runtimeSelection)void loadAdditionalEvidence(request.selection,false,request.traceId,request.action);});
    $('moreLogEvidence').addEventListener('click',()=>state.runtimeSelection&&loadAdditionalEvidence(state.runtimeSelection,false,traceId(),'logs'));
    $('moreSbomEvidence').addEventListener('click',()=>state.runtimeSelection&&loadAdditionalEvidence(state.runtimeSelection,false,traceId(),'components'));
    $('moreSbomRelationships').addEventListener('click',()=>state.runtimeSelection&&loadAdditionalEvidence(state.runtimeSelection,false,traceId(),'relationships'));
    $('sbomEvidenceSearch').addEventListener('input',e=>{state.sbomQuery=e.target.value;state.sbomOffset=0;state.sbomItems=[];state.sbomComponentId='';state.sbomRelationshipOffset=0;state.sbomRelationships=[];state.sbomDetail=null;if(state.runtimeSelection)void loadAdditionalEvidence(state.runtimeSelection,false,traceId(),'search');});
  }
  function evidenceStatusLabel(status){return {MATCHED:'일치',PARTIAL:'부분 수집',UNRESOLVED:'해결되지 않음',NOT_CONFIGURED:'설정되지 않음'}[status]||text(status||'상태 미확인');}
  function evidenceReasonNodes(items=[]){return items.map(item=>typeof item==='string'?el('code',{text:item}):el('div',{},[el('code',{text:item.code||'REASON'}),document.createTextNode(item.message?' · '+item.message:'')]));}
  function metadataLine(item){const severity=item.severity||{},context=item.context||{},parts=[item.timestampUnixNano&&'시각 '+item.timestampUnixNano,item.timestampSource&&'시각 출처 '+item.timestampSource,severity.class&&'심각도 '+severity.class,severity.number!=null&&'등급 '+severity.number,context.state&&'문맥 '+context.state,context.traceId&&'trace '+context.traceId,context.spanId&&'span '+context.spanId].filter(Boolean);for(const key of ['buildIdentity','buildId','artifact','artifactSha256','sourceSha256','logger','service','resource'])if(item[key]!=null)parts.push(key+' '+(typeof item[key]==='object'?identityLabel(item[key]):text(item[key])));return parts.join(' · ')||'안전한 메타데이터 필드가 없습니다.';}
  function renderAdditionalEvidence(data,selection){
    const logs=state.evidenceLogData||data.logs||{},sbom=state.sbomData||data.sbom||{},componentPage=sbom.componentPage||{},relationshipPage=sbom.relationshipPage||{},traceScoped=logs.scope==='TRACE';
    const logCount=Number.isInteger(logs.totalMatches)?logs.totalMatches:state.evidenceLogs.length,sbomCount=sbom.componentCount||0;
    $('additionalEvidenceSummary').textContent='선택: '+selection.label+' · '+selection.version+(traceScoped?' · 선택한 Trace 로그':' · 빌드 로그')+' '+logCount+'건 · 빌드 SBOM 구성요소 '+sbomCount+'개';
    $('logEvidenceSummary').textContent=(traceScoped?'선택한 Trace 로그 메타데이터':'선택한 빌드 로그 메타데이터')+' · '+evidenceStatusLabel(logs.status)+' · '+logCount+'건';
    $('sbomEvidenceSummary').textContent='선택한 빌드 SBOM 구성요소 · '+evidenceStatusLabel(sbom.status)+' · '+sbomCount+'개';
    const logsList=$('logEvidenceList');logsList.replaceChildren(...state.evidenceLogs.map((item,index)=>el('article',{class:'evidence-item',tabindex:'-1'},[el('strong',{text:'로그 메타데이터 '+(index+1)}),el('small',{text:metadataLine(item)}),el('small',{text:'본문은 보관·표시하지 않습니다.'})])));
    if(!state.evidenceLogs.length)logsList.append(el('p',{class:'helper',text:logs.status==='NOT_CONFIGURED'?'로그 입력이 설정되지 않았습니다.':'표시할 로그 메타데이터가 없습니다. 이 결과는 실행 부재를 뜻하지 않습니다.'}));
    const list=$('sbomEvidenceList');list.replaceChildren(...state.sbomItems.map(component=>{
      const item=el('button',{type:'button',class:'evidence-item','aria-pressed':String(component.id===state.sbomComponentId)},[el('strong',{text:component.name||'이름 미수집'}),el('small',{text:[component.id&&'ID '+component.id,component.version&&'version '+component.version,component.purl&&'purl '+component.purl,component.identityState&&'식별 '+component.identityState].filter(Boolean).join(' · ')||'구성요소 식별 정보 미수집'})]);
      item.disabled=!component.id;
      item.addEventListener('click',()=>{if(!component.id)return;state.sbomComponentId=component.id;state.sbomRelationshipOffset=0;state.sbomRelationships=[];state.sbomRelationshipMore=false;state.sbomDetail=null;void loadAdditionalEvidence(selection,false,state.evidenceSelectionKey.split('|').slice(-2,-1)[0],'detail');});return item;
    }));
    if(!state.sbomItems.length)list.append(el('p',{class:'helper',text:sbom.status==='NOT_CONFIGURED'?'SBOM 입력이 설정되지 않았습니다.':sbom.status==='UNRESOLVED'?'SBOM 입력을 확인할 수 없습니다. 세부 사유를 확인하세요.':state.sbomQuery?'검색 조건에 맞는 구성요소가 없습니다. 전체 목록이 비었다는 뜻은 아닙니다.':'표시할 SBOM 구성요소가 없습니다. 구성요소 부재나 실행 부재를 뜻하지 않습니다.'}));
    $('sbomEvidencePage').textContent='전체 '+sbomCount+'개 · 검색 결과 '+(componentPage.filterCount||0)+'개 중 '+state.sbomItems.length+'개 표시';
    $('moreSbomEvidence').hidden=!state.sbomMore;$('moreLogEvidence').hidden=!state.evidenceLogMore;
    const detail=state.sbomDetail;$('sbomComponentDetail').hidden=!state.sbomComponentId;
    if(state.sbomComponentId){
      $('sbomComponentSummary').textContent=detail?.status==='UNRESOLVED'?'구성요소 선택을 확인할 수 없음 · '+(detail.reasons||[]).join(' · '):(detail?.component?.name||state.sbomComponentId)+' · 직접 관계 '+(relationshipPage.total||0)+'개 중 '+state.sbomRelationships.length+'개 표시 (실행·전이 관계를 추정하지 않음)';
      $('sbomRelationshipList').replaceChildren(...state.sbomRelationships.map(edge=>el('article',{class:'evidence-item'},[el('strong',{text:edge.from+' → '+edge.to}),el('small',{text:(edge.from===state.sbomComponentId?'나가는 관계':'들어오는 관계')+' · '+edge.relationship+' · '+edge.state})])));
      if(!state.sbomRelationships.length&&detail?.status!=='UNRESOLVED')$('sbomRelationshipList').append(el('p',{class:'helper',text:'표시할 직접 관계가 없습니다. 전이 관계·실행 부재를 뜻하지 않습니다.'}));
      $('moreSbomRelationships').hidden=!state.sbomRelationshipMore;
    }
    $('logEvidenceReasonList').replaceChildren(...evidenceReasonNodes([...(logs.reasons||[]),...(data.limitations||[])]));
    $('sbomEvidenceReasonList').replaceChildren(...evidenceReasonNodes(sbom.reasons||[]),...(sbom.provenance?[identityFoldout('문서·산출물 출처',sbom.provenance)]:[]));
    const additionalState=JjamPresentation.evidenceState([logs.status,sbom.status,detail?.status]);setState('additionalEvidenceState',additionalState==='attention'?'부분·미해결 상태가 있습니다. 각 목록의 세부 사유를 확인하세요.':additionalState==='not-configured'?'로그·SBOM 입력 미설정 · 필요할 때 아래에서 상태를 확인하세요.':additionalState==='unknown'?'추가 입력의 상태를 확인할 수 없습니다.':'선택한 빌드의 추가 입력을 확인했습니다.',additionalState==='attention'||additionalState==='unknown'?'error':'');
  }
  async function loadAdditionalEvidence(selection,reset=true,traceId='',action='logs'){
    if(!selection?.endpoint_id&&!selection?.method_id)return;
    if(reset){resetAdditionalEvidence();action='reset';}
    const key=evidenceSelectionKey(selection,traceId),rev=begin('evidenceInputs');if(reset)state.evidenceSelectionKey=key;
    if(state.evidenceSelectionKey!==key)return;
    state.evidenceRequest={selection,traceId,action};$('retryAdditionalEvidence').hidden=true;
    for(const id of ['moreLogEvidence','moreSbomEvidence','moreSbomRelationships'])$(id).disabled=true;
    if(action==='detail'){$('sbomRelationshipList').replaceChildren();$('sbomComponentDetail').hidden=false;$('sbomComponentSummary').textContent='선택한 구성요소의 직접 관계를 확인하는 중…';}
    setState('additionalEvidenceState','선택한 범위의 추가 근거를 조회하는 중…','loading');
    try{
      const data=await api('/api/service/evidence-inputs',evidenceParams(selection,traceId,action),'evidenceInputs');
      if(!current('evidenceInputs',rev)||state.runtimeSelection!==selection||state.evidenceSelectionKey!==key)return;
      const logs=data.logs||{},sbom=data.sbom||{};
      if(action==='reset'||action==='logs'){
        state.evidenceLogData=logs;state.evidenceLogs.push(...(logs.items||[]));state.evidenceLogOffset=(logs.offset||0)+(logs.items||[]).length;state.evidenceLogMore=!!logs.hasMore;
      }
      if(action==='reset'||action==='search'||action==='components'){
        if(action!=='components')state.sbomItems=[];
        state.sbomItems.push(...(sbom.components||[]));state.sbomOffset=(sbom.componentPage?.offset||0)+(sbom.components||[]).length;state.sbomMore=!!sbom.componentPage?.hasMore;
      }
      if(action==='reset'||action==='search'||action==='components')state.sbomData=sbom;
      if(action==='detail'||action==='relationships'){
        if(action==='detail')state.sbomRelationships=[];
        state.sbomRelationships.push(...(sbom.relationships||[]));state.sbomRelationshipOffset=(sbom.relationshipPage?.offset||0)+(sbom.relationships||[]).length;state.sbomRelationshipMore=!!sbom.relationshipPage?.hasMore;state.sbomDetail=sbom.detail;state.sbomData={...sbom,componentPage:state.sbomData?.componentPage||sbom.componentPage};
      }
      if(!['MATCHED','PARTIAL'].includes(logs.status))Object.assign(state,{evidenceLogData:logs,evidenceLogs:[],evidenceLogOffset:0,evidenceLogMore:false});
      if(!['MATCHED','PARTIAL'].includes(sbom.status))Object.assign(state,{sbomData:sbom,sbomItems:[],sbomOffset:0,sbomMore:false,sbomRelationships:[],sbomRelationshipOffset:0,sbomRelationshipMore:false,sbomDetail:state.sbomComponentId?{status:'UNRESOLVED',reasons:sbom.reasons||[],component:null}:null});
      renderAdditionalEvidence(data,selection);
      return true;
    }catch(error){if(current('evidenceInputs',rev)&&state.runtimeSelection===selection&&state.evidenceSelectionKey===key&&error.name!=='AbortError'){if(error instanceof AccessError){
        discardAdditionalEvidence(error);
        return;
      }
      setState('additionalEvidenceState',error.message+' 선택·검색·구성요소를 유지합니다. 다시 시도하세요.','error');$('retryAdditionalEvidence').hidden=false;}}
    finally{if(current('evidenceInputs',rev))for(const id of ['moreLogEvidence','moreSbomEvidence','moreSbomRelationships'])$(id).disabled=false;}
  }
  const runtimeReasonLabels={NOT_RESOURCE_SPANS:'수집 파일에 span 형식이 아닌 행이 포함됨',PARENT_EXTERNAL_OR_NOT_COLLECTED:'관측 범위 밖이거나 수집하지 못한 부모 span 있음',SOURCE_METHOD_NOT_IN_EXACT_INDEX:'선택 메서드가 연결한 빌드 색인에 없음',OVERLOAD_AMBIGUITY:'동명 메서드의 시그니처를 구분하지 못함',RUNTIME_BINDING_NOT_CONFIGURED:'선택한 버전의 실행 연결 설정 없음',RUNTIME_BINDING_MISMATCH:'소스·빌드·색인의 일치 여부를 확인하지 못함',TRACE_NOT_OBSERVED_FOR_SELECTION:'선택한 메서드가 관측된 Trace가 아님','SERVER method and route template are observed; the source route-to-handler mapping is static.':'HTTP 메서드·경로를 직접 관측했고 핸들러 연결은 정적 분석 결과임','Missing spans do not prove non-execution; overload descriptors are not collected.':'span이 없다고 미실행은 아니며 오버로드 시그니처는 수집하지 않음','A SERVER span records HTTP method and route; source-to-handler mapping is static.':'SERVER span의 HTTP 메서드·경로를 직접 관측했고 핸들러 연결은 정적 분석 결과임','No result does not prove non-execution, complete collection, or complete route coverage.':'빈 결과로 미실행·전체 수집·전체 경로 지원을 판단할 수 없음','A handler is an execution candidate, not direct HTTP-route observation.':'핸들러 실행 후보이며 HTTP 경로의 직접 관측은 아님','OTLP namespace/function lacks a JVM descriptor; overloads are not selected automatically.':'현재 기록으로 오버로드를 자동 확정하지 않음','Observed context is not a method-execution proof.':'부모·링크 문맥만으로 메서드 실행을 확정하지 않음','No result does not prove non-execution or complete collection.':'빈 결과는 미실행이나 전체 수집을 증명하지 않음'};
  function runtimeNotices(data){return [...(data?.reasons||[]),...(data?.limitations||[])].map(i=>typeof i==='string'?(runtimeReasonLabels[i]||i):(i.code?(runtimeReasonLabels[i.code]||i.code)+' · ':'')+(i.message||'')).filter(Boolean);}
  function runtimeBinding(context,version=state.snapshotVersion){return (context?.bindings||[]).find(item=>item.snapshotVersion===version)||null;}
  function identityLabel(value){if(!value||typeof value!=='object')return text(value);const parts=[value.module&&'module '+value.module,(value.build||value.buildId)&&'build '+(value.build||value.buildId),value.revision&&'revision '+String(value.revision).slice(0,12),value.artifactSha256&&'artifact '+String(value.artifactSha256).slice(0,12),value.sourceSha256&&'source '+String(value.sourceSha256).slice(0,12)].filter(Boolean);return parts.join(' · ')||'상세 식별자 보기';}
  function identityFoldout(label,value){if(!value||typeof value!=='object')return value?el('span',{text:label+': '+text(value)}):null;return el('details',{},[el('summary',{text:label+': '+identityLabel(value)}),el('pre',{text:JSON.stringify(value,null,2)})]);}
  function renderRuntimeContext(data,selection){renderSelectionWorkspaceState();const box=$('runtimeContext');box.replaceChildren();if(data?.error){box.textContent=data.error;return;}const binding=runtimeBinding(state.runtimeContext,selection.version),availability=data?.availability||binding?.availability||'NOT_CONFIGURED',identity=data?.buildIdentity||data?.snapshotIdentity||binding?.buildIdentity,ref=data?.ref||binding?.ref;box.className='runtime-context'+(availability==='MISMATCH'||availability==='NOT_CONFIGURED'||availability==='UNRESOLVED'?' error':'');box.append(el('strong',{text:'런타임 연결 · '+runtimeAvailability(availability)}),el('span',{text:'선택: '+selection.label+' · '+selection.version}),el('span',{text:'근거 기준: '+runtimeBasis(data?.basis)}));const identityDetail=identityFoldout('빌드·스냅샷',identity);if(identityDetail)box.append(identityDetail);const refDetail=identityFoldout('ref',ref);if(refDetail)box.append(refDetail);if(data?.source){box.append(el('span',{text:'수집 상태: '+text(data.source.freshness||'미확인')+' · 갱신: '+formatDate(data.source.updatedAt||data.source.updated_at||data.source.collectedAt)}));const sourceNotes=runtimeNotices(data.source);if(sourceNotes.length)box.append(el('span',{text:'수집 사유: '+sourceNotes.join(' · ')}));}const notes=runtimeNotices(data||binding);if(notes.length)box.append(el('span',{text:'사유·제한: '+notes.join(' · ')}));if((data?.candidates||[]).length)box.append(el('details',{},[el('summary',{text:'해결되지 않은 overload 후보 '+data.candidates.length+'개'}),el('pre',{text:JSON.stringify(data.candidates,null,2)})]));}
  function renderRuntimeScope(context){if(context?.error){$('runtimeScope').textContent=context.error;return;}const binding=runtimeBinding(context),availability=binding?.availability||'NOT_CONFIGURED',scope=state.snapshotVersion==='baseline'?'기준 스냅샷':'현재 스냅샷';$('runtimeScope').textContent=availability==='LINKED'?scope+' · 같은 버전의 저장 Trace 연결':availability==='MISMATCH'?scope+'의 런타임 연결은 있으나 빌드·소스 일치가 확인되지 않았습니다.':scope+'의 런타임 Trace 연결은 설정되지 않았습니다. 소스 탐색은 계속 사용할 수 있습니다.';}
  async function loadRuntimeContext(){const rev=begin('runtimeContext');try{const data=await api('/api/service/runtime-context',{},'runtimeContext');if(current('runtimeContext',rev)){state.runtimeContext=data;renderRuntimeScope(data);}return data;}catch(error){if(current('runtimeContext',rev)&&error.name!=='AbortError'){state.runtimeContext={bindings:[],error:message(error)};renderRuntimeScope(state.runtimeContext);}return state.runtimeContext;}}
  function discardRuntimeEvidence() {
    focusSourceFrom($('runtimePanel'));
    for(const slot of ['runtimeList','runtimeTrace','runtimeContext','runtimePoll','runtimeDetailPoll','evidenceInputs'])begin(slot);
    state.runtimeTraces=[]; state.runtimeOffset=0; state.runtimeMore=false;
    state.selectedTrace=null; state.requestedTrace=null; state.runtimeResponse=null;
    state.runtimeContext={bindings:[],error:'조회 권한을 확인하세요.'};
    renderRuntimeScope(state.runtimeContext);
    resetRuntimePanel(true);
    setState('traceState','');
    $('traceTitle').textContent=''; $('traceSummary').textContent='';
    $('traceCheckedAt').textContent=''; $('runtimePanel').hidden=false;
    $('runtimeContext').textContent='조회 권한을 확인하세요.';
  }
  async function loadRuntime(selection,reset=true) {
    if(!selection?.endpoint_id&&!selection?.method_id)return;
    const rev=begin('runtimeList');
    const previous=state.runtimeSelection===selection&&state.runtimeResponse;
    state.runtimeSelection=selection;
    $('runtimeMatchWrap').hidden=!selection.endpoint_id;
    $('runtimePanel').hidden=false;
    bindAdditionalEvidence();
    if(reset)begin('runtimeTrace');
    $('retryRuntime').hidden=true;
    setState('runtimeState','선택한 버전의 저장 Trace 후보를 조회하는 중…','loading');
    if(!previous)renderRuntimeContext(state.runtimeContext,selection);
    try {
      const data=await api('/api/service/runtime',runtimeParams(selection,reset?0:state.runtimeOffset),'runtimeList');
      if(!current('runtimeList',rev)||state.runtimeSelection!==selection)return;
      if(reset){
        begin('runtimeTrace'); resetIntegrityPanel();
        state.runtimeTraces=[]; state.selectedTrace=null;
        $('traceDetail').hidden=true; $('traceSpans').replaceChildren();
        discardFederation();
        void loadAdditionalEvidence(selection,true);
      }
      state.runtimeResponse=data; state.confirmedMatch=state.runtimeMatch;
      state.runtimeTraces.push(...(data.traces||[]));
      state.runtimeOffset=(data.offset||0)+(data.traces||[]).length;
      state.runtimeMore=!!data.hasMore;
      renderRuntimeContext(data,selection);
      renderRuntimeList(data);
      const availability=data.availability||'UNRESOLVED';
      const traces=data.traces||[];
      setState('runtimeState',availability==='LINKED'?(traces.length?runtimeBasis(data.basis):'같은 선택·버전으로 연결된 저장 Trace 후보가 없습니다. 미실행을 증명하지 않습니다.'):runtimeAvailability(availability)+' · '+runtimeNotices(data).join(' · '),availability==='LINKED'?'':'error');
    } catch(error) {
      if(!current('runtimeList',rev)||error.name==='AbortError')return;
      if(error instanceof AccessError)discardRuntimeEvidence();
      else if(previous){
        state.runtimeMatch=state.confirmedMatch;
        $('runtimeMatch').value=state.runtimeMatch;
      }
      setState('runtimeState',error.message+(previous&&!(error instanceof AccessError)?' 마지막으로 확인한 근거를 표시합니다.':'')+' 선택·버전은 유지됩니다. 다시 시도하세요.','error');
      $('retryRuntime').hidden=false;
    }
  }
  function traceSpans(trace){return Array.isArray(trace?.spans)?trace.spans:[];}
  function renderRuntimeList(data){const list=$('runtimeList');list.replaceChildren(...state.runtimeTraces.map(trace=>{const count=Number.isInteger(trace.spanRecords)?trace.spanRecords:'수집 span 수 미확인',id=trace.traceId||trace.trace_id||'trace id 없음',b=el('button',{type:'button',class:'runtime-row'+(state.selectedTrace?.traceId===id?' selected':'')},[el('b',{text:'저장 Trace '+id}),el('small',{text:(data.basis==='HTTP_ROUTE_OBSERVED'?'일치하는 HTTP SERVER 기록 ':'선택한 메서드 기록 ')+count+'건 · 전체 수집 기록 보기'})]);b.addEventListener('click',()=>loadRuntimeTrace(trace));return b;}));$('moreRuntime').hidden=!state.runtimeMore;}
  function formatDuration(start,end){try{if(!/^\d+$/.test(String(start))||!/^\d+$/.test(String(end)))return '시간 미수집';const nanos=BigInt(end)-BigInt(start);if(nanos<0n)return '시간 역전';if(nanos<1000n)return nanos+' ns';if(nanos<1000000n)return (Number(nanos)/1000).toFixed(2)+' µs';if(nanos<1000000000n)return (Number(nanos)/1000000).toFixed(2)+' ms';const seconds=nanos/1000000000n,fraction=((nanos%1000000000n)/1000000n).toString().padStart(3,'0');return seconds+'.'+fraction+' s';}catch{return '시간 형식 오류';}}
  function renderSpan(span,index){const symbol={status:span.symbolStatus,candidates:span.symbolCandidates||[]},start=span.startTimeUnixNano,end=span.endTimeUnixNano;return el('article',{class:'trace-span'},[el('b',{text:span.spanKind==='SERVER'&&span.httpMethod&&span.httpRoute?span.httpMethod+' '+span.httpRoute:(span.class||span.className)&&(span.method||span.methodName)?short(span.class||span.className)+'.'+text(span.method||span.methodName):'메서드 이름 미수집'}),el('small',{text:'span '+text(span.spanId||index)+' · 지속 시간 '+formatDuration(start,end)+' · 오류 '+(span.error===true?'있음':span.error===false?'없음':'미확인')}),el('small',{text:'관측 parent '+text(span.parentSpanId||'없음')+' · links '+((span.links||[]).length)}),el('details',{},[el('summary',{text:'심볼 후보·관측 세부 정보'}),el('pre',{text:JSON.stringify({spanKind:span.spanKind||null,httpMethod:span.httpMethod||null,httpRoute:span.httpRoute||null,class:span.class||span.className||null,method:span.method||span.methodName||null,symbol,observedParent:span.parentSpanId||null,links:span.links||[],rawTimestamps:{startTimeUnixNano:start||null,endTimeUnixNano:end||null},status:span.status||null},null,2)})])]);}
  function renderTrace(trace,data){const spans=traceSpans(trace);$('traceDetail').hidden=false;$('traceTitle').textContent=text(trace.traceId||trace.trace_id||'선택한 Trace');const verified=data?.availability==='LINKED'&&!!data?.trace;$('traceCheckedAt').textContent='상세 확인 '+new Date().toLocaleTimeString('ko-KR')+' · '+(state.runtimeSelection?.version==='baseline'?'기준선':'현재 스냅샷');$('traceSummary').textContent=verified?'같은 선택·버전으로 연결된 저장 Trace입니다. 부모·link는 관측 문맥이며 직접 동기 소스 호출 관계를 만들지 않습니다.':'실행 검증 Trace를 받지 못했습니다. 아래 상태·사유는 실행 증거가 아닙니다.';const notes=runtimeNotices(trace),source=trace.source||data?.source;setState('traceState',(verified?'상태 '+text(trace.status||'미확인')+' · ':'')+(spans.length?spans.length+'개 span 기록':'표시할 span 기록이 없습니다.')+(notes.length?' · '+notes.join(' · '):''),verified?'':'error');$('traceSpans').replaceChildren(...(source?[el('p',{class:'helper',text:'출처 신선도: '+text(source.freshness||'미확인')+' · 갱신: '+formatDate(source.updatedAt||source.updated_at||source.collectedAt)})]:[]),...spans.map(renderSpan));}
  const integrityStatusLabel={AVAILABLE:'비교 보고서 조회 가능',NOT_CONFIGURED:'비교 보고서가 설정되지 않음',NOT_FOUND:'이 Trace의 비교 보고서를 찾지 못함',UNAVAILABLE:'비교 보고서를 현재 읽을 수 없음',UNSUPPORTED:'이 Trace 비교를 지원하지 않음',UNRESOLVED:'비교 범위를 확인하지 못함'};
  const integrityResultLabel={MATCHED_INPUTS:'선택한 입력이 일치함',MISMATCH:'선택한 입력 차이 있음',PARTIAL_INPUTS:'선택한 입력이 부분 수집됨',UNAVAILABLE_INPUTS:'선택한 입력을 읽을 수 없음',INVALID_COMPARISON:'비교 결과가 유효하지 않음'};
  function integrityDescriptor(label,value){const snapshot=value?.snapshot||{},window=value?.window||{},parts=[value?.tenant&&'tenant '+value.tenant,value?.sourceId&&'source '+value.sourceId,snapshot.runId&&'run '+snapshot.runId,snapshot.indexSha256&&'index hash '+snapshot.indexSha256,value?.generation&&'획득 세대 '+value.generation,window.from&&'시작 '+window.from,window.to&&'끝 '+window.to].filter(Boolean);return el('p',{class:'helper',text:label+': '+(parts.join(' · ')||'출처 범위를 확인하지 못했습니다.')});}
  function renderTraceIntegrity(data,id){
    const panel=$('traceIntegrityPanel'),view=JjamPresentation.traceIntegrityView(data,id);
    const signature=JSON.stringify(data);
    if(view.valid&&panel.dataset.querySignature===signature&&!panel.hidden)return true;
    delete panel.dataset.querySignature;
    panel.hidden=false;panel.replaceChildren();$('retryTraceIntegrity').hidden=true;
    if(!view.valid){panel.className='trace-integrity error';panel.append(el('h4',{text:'원본 대조 결과를 표시하지 않음'}),el('p',{text:view.reason+' 다른 Trace의 결과로 대체하지 않습니다.'}));return false;}
    panel.dataset.querySignature=signature;
    const scope=view.scope;
    panel.className='trace-integrity'+(['UNAVAILABLE','UNRESOLVED'].includes(view.status)?' error':'');
    panel.append(el('h4',{text:'입력 무결성 · '+integrityStatusLabel[view.status]}),el('p',{class:'helper',text:'선택 Trace '+id+(scope?' · '+scope.sourceId:' · 실행 연결 범위 미확정')}));
    if(view.status!=='AVAILABLE'){panel.append(el('p',{class:'helper',text:'보고서 조회 상태와 입력 대조 결과는 다릅니다. 이 상태는 일치나 복구를 뜻하지 않습니다.'}));return true;}
    if(!view.reports.length){panel.append(el('p',{class:'helper',text:'조회 가능한 보고서가 없습니다. 입력 일치 여부를 판단하지 않습니다.'}));return true;}
    for(const report of view.reports){
      const counts=report.counts,selected=report.selectedSpanCounts;
      const summary=el('p',{text:(integrityResultLabel[report.result]||'비교 결과 미확인')+' · 원본에만 '+counts.missing+' · 후보에만 '+counts.added+' · 내용 변경 '+counts.changed+' · 중복 수 변화 '+counts.duplicateCountChanged+' · 선택 span 원본 '+selected.original+' / 후보 '+selected.candidate});
      const versionLine=el('p',{class:'helper',text:'비교 버전 '+report.comparisonVersion+' · 보고서 hash '+report.sha256});
      const inputLines=['original','candidate'].map(side=>{const input=report.inputs[side];return el('p',{class:'helper',text:(side==='original'?'원본':'후보')+' 입력 SHA-256 '+input.contentSha256+' · '+input.observedBytes+' bytes · '+(input.contentComplete?'지정 파일 읽기 완료':'지정 파일 읽기 미완료')});});
      const boundaryLine=el('p',{class:'helper',text:'원본·DB 보존 · 자동 채택 안 함 · 과거 전체 무결성 미확인 · 출처 선언은 인증이 아님. 이 결과는 지정한 두 입력만 대조하며 요청 전체의 수집 완전성을 보장하지 않습니다.'});
      const detailChildren=[el('summary',{text:'비교 근거와 한계 · '+report.id}),versionLine,integrityDescriptor('원본 출처',report.provenance.original),integrityDescriptor('후보 출처',report.provenance.candidate),...inputLines,boundaryLine];
      if(report.reasons.length)detailChildren.push(el('p',{class:'helper',text:'사유: '+report.reasons.map(reason=>typeof reason==='string'?reason:reason.code||'미확인').join(' · ')}));
      panel.append(el('article',{class:'trace-integrity-report'},[summary,el('details',{},detailChildren)]));
    }
    return true;
  }
  async function loadTraceIntegrity(selection,id,refresh=false){const key=evidenceSelectionKey(selection,id),revision=begin('traceIntegrity'),requestRevision=integrityRequests.begin(key),panel=$('traceIntegrityPanel');if(!refresh||panel.hidden){delete panel.dataset.querySignature;panel.hidden=false;panel.className='trace-integrity loading';panel.replaceChildren(el('p',{text:'선택한 Trace의 원본 대조 범위를 확인하는 중…'}));}$('retryTraceIntegrity').hidden=true;try{const data=await api('/api/service/trace-integrity',runtimeDetailParams(selection,id),'traceIntegrity');if(!current('traceIntegrity',revision)||!integrityRequests.current(requestRevision,key)||state.runtimeSelection!==selection||state.selectedTrace?.traceId!==id)return;renderTraceIntegrity(data,id);}catch(error){if(current('traceIntegrity',revision)&&integrityRequests.current(requestRevision,key)&&state.runtimeSelection===selection&&state.selectedTrace?.traceId===id&&error.name!=='AbortError'){delete panel.dataset.querySignature;panel.hidden=false;panel.className='trace-integrity error';panel.replaceChildren(el('h4',{text:'원본 대조 결과를 불러올 수 없음'}),el('p',{text:error.message+' 현재 Trace·버전을 유지합니다.'}));$('retryTraceIntegrity').hidden=false;}}}
  async function loadRuntimeTrace(trace) {
    const selection=state.runtimeSelection,id=trace?.traceId||trace?.trace_id;
    if(!selection||!id)return;
    const rev=begin('runtimeTrace');
    state.requestedTrace=trace;
    $('retryTrace').hidden=true;
    setState('runtimeState','선택한 저장 Trace를 조회하는 중…','loading');
    try {
      const data=await api('/api/service/runtime-trace',runtimeDetailParams(selection,id),'runtimeTrace');
      if(!current('runtimeTrace',rev)||state.runtimeSelection!==selection)return;
      begin('evidenceInputs'); resetAdditionalEvidence(); resetIntegrityPanel();
      state.evidenceSelectionKey=evidenceSelectionKey(selection,id);
      state.selectedTrace={traceId:id};
      renderRuntimeList(state.runtimeResponse||{});
      setState('runtimeState',runtimeBasis(state.runtimeResponse?.basis));
      renderRuntimeContext(data,selection);
      renderTrace(data.trace||{},data);
      renderFederation(data,selection);
      if(data.availability==='LINKED'&&data.trace){
        void loadAdditionalEvidence(selection,true,id);
        void loadTraceIntegrity(selection,id);
      }else setState('additionalEvidenceState','선택한 Trace의 연결을 확인하지 못했습니다. 다른 Trace나 실행 근거를 선택하세요.','error');
    } catch(error) {
      if(!current('runtimeTrace',rev)||error.name==='AbortError')return;
      if(error instanceof AccessError)discardRuntimeEvidence();
      setState('runtimeState',error.message+(state.selectedTrace?' 마지막으로 확인한 근거를 표시합니다.':' 다른 Trace나 버전으로 대체하지 않았습니다.'),'error');
      if(state.selectedTrace)$('retryTrace').hidden=false;
      else $('retryRuntime').hidden=false;
    }
  }
  function renderImpactEvidence(route){
    const panel=$('impactEvidence'),list=$('impactEvidenceList'),evidence=(route?.impactEvidence||[]).slice(0,3),rev=begin('impactEvidence');
    list.replaceChildren();state.changedMethodIds=new Map();
    if(!route||!evidence.length){panel.hidden=true;return;}
    panel.hidden=false;$('impactEvidenceSummary').textContent='정적 영향 후보입니다. 실제 실행이나 원인 확정을 뜻하지 않습니다.';
    evidence.forEach((w,index)=>{
      const ids=w.methodIds||[],last=ids[ids.length-1],snapshot=w.snapshotVersion||version(route),truncated=!!w.witnessTruncated;
      const target=el('span',{text:truncated?'표시 끝 선언을 확인하는 중…':'변경 대상을 확인하는 중…'});
      const item=el('li',{},[el('span',{text:'사유: '+text(w.reason||'판정 근거 없음')+' · '+(route.handlerLabel||short(route.controller))+' → … → '}),target,el('small',{text:' · '+snapshot+(truncated?' · 근거 경로 일부 생략, 마지막 선언이 변경 대상이라는 뜻은 아닙니다.':'')}),el('details',{},[el('summary',{text:'정확한 근거 식별자'}),el('pre',{text:JSON.stringify({snapshotVersion:snapshot,methodIds:ids,witnessTruncated:truncated},null,2)})])]);
      list.append(item);if(!last){target.textContent='대상 식별자 없음';return;}
      if(!truncated)state.changedMethodIds.set(snapshot+':'+last,snapshot);
      api('/api/service/method',{id:last,...versionParams(snapshot)},'impactEvidence'+index).then(data=>{
        if(!current('impactEvidence',rev))return;
        target.textContent=methodLabel(data.method);if(state.graph)renderGraph(state.graph);
      }).catch(error=>{if(current('impactEvidence',rev)&&error.name!=='AbortError')target.textContent='대상 정보를 불러올 수 없음';});
    });
  }
  async function readSelection(item,slot,active,generation) {
    const id=item.httpMethod?item.handlerId:item.id;
    if (!id) return {failure:'handler 연결 정보를 사용할 수 없습니다. 메서드를 추정하지 않습니다.'};
    let data;
    try { data=await api('/api/service/method',{id,...versionParams(version(item)),workspace_generation:slot==='summary'?generation:state.workspaceGeneration},slot); }
    catch (error) {
      if (error instanceof QueryContractError||error.name==='AbortError') throw error;
      return {failure:error.message};
    }
    if (!active()||!data.method) return {data};
    try { return {data,graph:await fetchGraph(data.method.id,slot,version(item),slot==='summary'?generation:state.workspaceGeneration)}; }
    catch (error) {
      if (error instanceof QueryContractError||error.name==='AbortError') throw error;
      return {data,graphError:error};
    }
  }
  function commitSelection(route, {data,graph,graphError,failure},item) {
    clearSelection();
    state.selectedRoute=route;
    const method=data?.method&&{...data.method,snapshotVersion:data.method.snapshotVersion||data.snapshotVersion||version(item)};
    if (method&&item?.httpMethod) state.selectedRoute={...item,handlerLabel:methodLabel(method)};
    renderDetail(method,data?.diagnostics||[],failure);
    if (!method) return;
    $('detailCauseSummary').textContent=causeText(data.resolutionReasonSummary,'선택한 선언');
    renderImpactEvidence(state.selectedRoute);
    void loadRuntime(runtimeSelectionFor(item,method));
    state.graphMethodId=method.id;
    $('graphTitle').textContent=(route?route.httpMethod+' '+route.path+' · ':'')+
      '호출 후보 · '+short(method.className)+'.'+method.name;
    if (graphError) {
      setState('graphState',graphError.message,'error');
      retry('graph',true);
    } else {
      state.graph=graph;
      renderGraph(graph);
      $('callsiteCauseSummary').textContent=causeText(graph.resolutionReasonSummary,'선택한 정적 그래프 (표시 필터 전)');
    }
  }
  async function select(item, preserveRoute=false) {
    const route=item.httpMethod?item:(preserveRoute?state.selectedRoute:null);
    const slot='methodDetail', revision=begin(slot);
    const active=()=>current(slot,revision);
    try {
      const selection=await readSelection(item,slot,active);
      if (!active()) return;
      if ($('pageState').dataset.request===slot) $('pageState').hidden=true;
      commitSelection(route,selection,item);
    } catch (error) {
      if (!active()||error.name==='AbortError') return;
      if (error instanceof QueryContractError) showPageError(error,slot);
      else commitSelection(route,{failure:error.message},item);
    }
  }
  function renderDetail(method, diagnostics, failure) {
    const route=state.selectedRoute;
    const mapping=route ? sourceLocation(route.source?.path,route.source?.line) : null;
    if (!method) {
      $('detailTitle').textContent='선택 정보를 불러올 수 없음';
      $('detailSummary').textContent=(failure||'메서드 정보가 없습니다.')+(mapping?' · API 매핑 '+mapping:'');
      return;
    }
    state.selected=method;
    $('detailTitle').textContent=short(method.className)+'.'+method.name;
    $('detailSummary').textContent=sourceLocation(method.path,method.line)+' · 정적 선언 · '+text(method.snapshotVersion);
    $('detailBody').hidden=false;
    const details=[['module',method.module],['class',method.className],['visibility',method.visibility||'—'],
      ['snapshot',method.snapshotVersion],['kind',method.kind],['incoming',method.incoming],['outgoing',method.outgoing],
      ['flags',[method.abstract&&'abstract',method.static&&'static'].filter(Boolean).join(', ')||'—'],
      ['noise',(method.noiseReasons||[]).join(', ')||'—']];
    if (mapping) details.unshift(['API 매핑',mapping,{style:'grid-column:1 / -1'}]);
    $('detailList').replaceChildren(...details.map(([key,value,props={}])=>el('div',props,[el('dt',{text:key}),el('dd',{text:value})])));
    $('identifier').textContent=JSON.stringify({api:route?{endpointId:route.id,httpMethod:route.httpMethod,path:route.path}:null,id:method.id,qualifiedName:method.className+'.'+method.name,signature:method.signature,path:method.path,line:method.line},null,2);
    renderList(state.tab);
    notices($('graphNotes'),diagnostics);
  }
  function fetchGraph(id,slot,v,generation) {
    return api('/api/service/graph',{method_id:id,depth:4,nodes:80,edges:200,...versionParams(v),workspace_generation:generation},slot);
  }
  async function loadGraph(id,v='current'){const rev=begin('graph');state.graphMethodId=id;$('graphTitle').textContent=(state.selectedRoute?state.selectedRoute.httpMethod+' '+state.selectedRoute.path+' · ':'')+'호출 후보 · '+short(state.selected?.className)+'.'+state.selected?.name;setState('graphState','호출 후보를 조회하는 중…','loading');$('graphNodes').replaceChildren();$('graphEdges').replaceChildren();$('callsiteList').replaceChildren();retry('graph',false);try{const data=await api('/api/service/graph',{method_id:id,depth:4,nodes:80,edges:200,...versionParams(v)},'graph');if(current('graph',rev)){state.graph=data;renderGraph(data);$('callsiteCauseSummary').textContent=causeText(data.resolutionReasonSummary,'선택한 정적 그래프 (표시 필터 전)');}}catch(error){if(current('graph',rev)&&error.name!=='AbortError'){setState('graphState',error.message,'error');retry('graph',true);}}}
  function graphView(data){return window.JjamGraphView.projectGraph(data,{includePrivate:state.includePrivate,maxBridges:200});}
  function layout(methods,edges,root){const outgoing=new Map(methods.map(m=>[m.id,[]]));edges.forEach(e=>outgoing.get(e.source)?.push(e.target));const d=new Map([[root,0]]),q=[root];for(let i=0;i<q.length;i+=1)(outgoing.get(q[i])||[]).forEach(t=>{if(!d.has(t)){d.set(t,d.get(q[i])+1);q.push(t);}});let next=Math.max(-1,...d.values())+1;methods.filter(m=>!d.has(m.id)).sort((a,b)=>a.id.localeCompare(b.id)).forEach(m=>d.set(m.id,next++));const cols=new Map();methods.forEach(m=>{const c=d.get(m.id);if(!cols.has(c))cols.set(c,[]);cols.get(c).push(m);});const positions=new Map(),rows=Math.max(1,...[...cols.values()].map(i=>i.length));[...cols.entries()].sort(([a],[b])=>a-b).forEach(([c,items])=>items.sort((a,b)=>a.id.localeCompare(b.id)).forEach((m,r)=>positions.set(m.id,{x:28+c*225,y:35+r*110})));return {positions,width:Math.max(620,cols.size*225+35),height:Math.max(310,rows*110+45)};}
  function renderGraph(data){
    const view=graphView(data);
    $('privateGraphLegend').hidden=!view.collapsedEdges.length;
    $('callsiteDetail').replaceChildren();
    $('callsiteDetail').hidden=true;
    state.selectedEdge=null;
    if(!view.methods.length){setState('graphState','표시할 선언이 없습니다. 관계 부재나 런타임 미실행을 뜻하지 않습니다.');return;}
    const drawn=layout(view.methods,[...view.edges,...view.collapsedEdges],data.rootId),plane=$('graphPlane'),svg=$('graphEdges'),snapshot=data.snapshotVersion||state.selected?.snapshotVersion||'current';
    plane.style.width=drawn.width+'px';plane.style.height=drawn.height+'px';svg.setAttribute('viewBox','0 0 '+drawn.width+' '+drawn.height);
    const hidden=view.hiddenNodes?' · private 선언 '+view.hiddenNodes+'개 숨김 · private 경유 '+view.collapsedEdges.length+'개 (직접 호출 아님)':'';
    setState('graphState',(data.status==='PARTIAL'?'부분 결과 · ':'')+view.methods.length+'개 선언 · '+view.edges.length+'개 직접 정적 후보 · '+text(snapshot)+hidden+(view.collapsedTruncated?' · 경유 연결 표시 상한 도달':''));
    svg.replaceChildren(...view.edges.map(e=>{const f=drawn.positions.get(e.source),t=drawn.positions.get(e.target);return svgPath({class:'graph-edge',d:'M '+(f.x+170)+' '+(f.y+32)+' L '+t.x+' '+(t.y+32)});}));
    for(const edge of view.collapsedEdges){
      const f=drawn.positions.get(edge.source),t=drawn.positions.get(edge.target),fromX=f.x+170,fromY=f.y+56,toX=t.x,toY=t.y+56;
      const path=svgPath({class:'graph-edge graph-edge-collapsed',d:'M '+fromX+' '+fromY+' Q '+((fromX+toX)/2)+' '+(Math.max(fromY,toY)+32)+' '+toX+' '+toY});
      const label=document.createElementNS('http://www.w3.org/2000/svg','text');label.setAttribute('x',String((fromX+toX)/2));label.setAttribute('y',String((fromY+toY)/2+12));label.setAttribute('class','graph-bridge-label');label.setAttribute('text-anchor','middle');label.textContent='private '+(edge.witness.methodIds.length-2)+'개 경유';
      svg.append(path,label);
    }
    $('graphNodes').replaceChildren(...view.methods.map(m=>{const p=drawn.positions.get(m.id),root=m.id===data.rootId,changed=state.changedMethodIds.get(snapshot+':'+m.id)===snapshot,n=el('button',{type:'button',class:'graph-node'+(root?' root':'')+(m.id===state.selected?.id?' selected':'')+(changed?' changed':''),style:'left:'+p.x+'px;top:'+p.y+'px',title:m.className+'.'+m.name+m.signature+' · '+sourceLocation(m.path,m.line)},[el('b',{text:short(m.className)+'.'+m.name+(root&&m.visibility==='private'?' · root (private 예외)':'')}),el('small',{text:text(m.visibility||'—')+' · '+sourceLocation(null,m.line)})]);n.addEventListener('click',()=>select({...m,snapshotVersion:snapshot},true));return n;}));
    renderCallsites(view.edges,view.methods,data.boundaries||[]);renderPrivatePaths(view.collapsedEdges,data.methods||[]);
    notices($('graphNotes'),[...(data.reasons||[]),...(data.diagnostics||[]),...(view.collapsedTruncated?[{code:'PRIVATE_VIEW_LIMIT',message:'숨긴 private 경유 연결은 표시 상한까지만 보여 줍니다. 원본 정적 그래프는 유지됩니다.'}]:[])]);fitGraph();
  }
  function renderPrivatePaths(edges,methods) {
    if (!edges.length) return;
    const byId=new Map(methods.map(method=>[method.id,method])), list=$('callsiteList');
    const label=id=>methodLabel(byId.get(id),id);
    for (const edge of edges) {
      const title=label(edge.source)+' → '+label(edge.target)+' · private '+(edge.witness.methodIds.length-2)+'개 경유 (직접 호출 아님)';
      const button=el('button',{type:'button',class:'callsite-button private-path',text:title});
      button.addEventListener('click',()=>{
        state.selectedEdge=edge;
        list.querySelectorAll('button').forEach(node=>node.classList.toggle('selected',node===button));
        const detail=$('callsiteDetail');
        detail.replaceChildren(
          el('strong',{text:'private 메서드를 경유하는 호출 후보'}),
          el('p',{text:'수집한 정적 호출 후보로 이어지는 경로 하나입니다. 각 호출 위치의 분기 조건을 따로 표시합니다.'}),
          el('p',{text:edge.witness.methodIds.map(label).join(' → ')}));
        for (const original of edge.witness.edges) {
          const section=el('section',{class:'private-path-step'},[el('strong',{text:label(original.source)+' → '+label(original.target)})]);
          appendCallsiteEvidence(section,original.sites||[],byId.get(original.source));
          detail.append(section);
        }
        const show=el('button',{type:'button',class:'more',text:'private 메서드 펼치기'});
        show.addEventListener('click',()=>{
          const control=$('includePrivate');
          control.checked=true;
          control.dispatchEvent(new Event('change',{bubbles:true}));
          control.focus();
        });
        detail.append(show);
        detail.hidden=false;
      });
      list.append(button);
    }
    $('callsiteState').textContent+=' private 경유 연결 '+edges.length+'개를 펼쳐 원래 호출 후보와 조건을 확인할 수 있습니다.';
  }
  function appendCallsiteEvidence(detail,sites,source) {
    if (!sites.length) detail.append(el('p',{text:'수집한 호출 위치 정보가 없습니다.'}));
    for (const site of sites) {
      const conditions=site.conditions||[];
      const section=el('section',{class:'site'},[
        el('strong',{text:sourceLocation(site.path||source?.path,site.line)}),
        el('p',{text:conditions.length?'소스에 명시된 분기 문맥입니다. 실제 실행 결과가 아닙니다.':'지원하는 명시적 분기 문맥이 없습니다. 무조건 실행을 뜻하지 않습니다.'})]);
      for (const condition of conditions) {
        const description=[text(condition.kind),text(condition.branch),text(condition.expression),
          sourceLocation(null,condition.line)].join(' · ');
        section.append(el('div',{class:'condition',text:description}));
      }
      detail.append(section);
    }
  }
  function renderCallsites(edges, methods, boundaries=[]) {
    const byId=new Map(methods.map(method=>[method.id,method]));
    const shownBoundaries=boundaries.filter(call=>byId.has(call.source));
    const labels={UNRESOLVED:'대상 미해결',EXTERNAL_DECLARATION:'외부 선언 경계',AMBIGUOUS:'대상 모호함',DEFERRED_LAMBDA:'람다 본문 · 실행 연결 미해석'};
    const list=$('callsiteList'); list.replaceChildren();
    const choices=[...edges,...shownBoundaries.map(call=>({source:call.source,boundary:call,sites:[call]}))];
    for (const edge of choices) {
      const source=byId.get(edge.source), target=byId.get(edge.target), call=edge.boundary;
      const title=short(source?.className)+'.'+source?.name+' → '+(call?call.expression+' · '+(labels[call.resolution]||call.resolution):short(target?.className)+'.'+target?.name);
      const button=el('button',{type:'button',class:'callsite-button'+(call?' boundary':'')+(state.selectedEdge===edge?' selected':''),text:title});
      button.addEventListener('click',()=>{
        state.selectedEdge=edge;
        list.querySelectorAll('button').forEach(node=>node.classList.toggle('selected',node===button));
        const detail=$('callsiteDetail'); detail.replaceChildren(); detail.hidden=false;
        if (call) detail.append(el('p',{text:labels[call.resolution]||call.resolution}),el('p',{text:call.declaredTarget||'호출 위치는 수집했으나 실행 대상 메서드는 확정하지 않았습니다.'}));
        appendCallsiteEvidence(detail,edge.sites||[],source);
      });
      list.append(button);
    }
    $('callsiteState').textContent=edges.length+'개 내부 후보 · '+shownBoundaries.length+'개 외부·미해결·지연 호출 위치. 호출자 → 대상 방향이며 실제 실행 증거가 아닙니다.';
  }
  function applyScale(v){state.scale=Math.max(.5,Math.min(1.7,v));$('graphPlane').style.transform='scale('+state.scale+')';}
  function fitGraph(){const v=$('graphViewport'),p=$('graphPlane'),w=parseFloat(p.style.width)||900,h=parseFloat(p.style.height)||580;applyScale(Math.max(.85,Math.min(1,(v.clientWidth-24)/w,(v.clientHeight-24)/h)));v.scrollTo({left:0,top:0,behavior:'smooth'});}
  function reset(message){clearTimeout(searchTimer);state.q=$('search').value;loadList(state.tab,true,message);}
  function queueSearch() {
    clearTimeout(searchTimer);
    state.q=$('search').value;
    begin(state.tab+'List');
    const methods=state.tab==='methods';
    $(listMeta(state.tab).list).hidden=true;
    $(listMeta(state.tab).button).hidden=true;
    if (methods) methodSearchScope.hidden=true;
    retry(state.tab,false);
    setState(listMeta(state.tab).state,'서버에서 검색하는 중…','loading');
    begin('methodDetail'); begin('graph');
    searchTimer=setTimeout(()=>loadList(state.tab,true,'검색 조건이 바뀌었습니다. 목록에서 다시 선택하세요.'),220);
  }
  function activateTab(tab){state.tab=tab;if(tab!=='methods')state.className='';$('methodsHeading').textContent=state.className?short(state.className)+' 메서드':'메서드';document.querySelectorAll('.tab').forEach(b=>{const active=b.dataset.tab===tab;b.classList.toggle('active',active);b.setAttribute('aria-selected',String(active));b.tabIndex=active?0:-1;});$('endpointsPane').hidden=tab!=='endpoints';$('classesPane').hidden=tab!=='classes';$('methodsPane').hidden=tab!=='methods';$('search').placeholder=tab==='methods'?'클래스 · 메서드 · 시그니처 검색':tab==='classes'?'qualified 클래스 이름 검색':'API 경로 · HTTP 메서드 · 컨트롤러 검색';reset('탐색 범위가 바뀌었습니다. 목록에서 다시 선택하세요.');}
  function renderSelectionWorkspaceState(){const node=$('runtimeWorkspaceState'),status=state.pipelineStatus,selection=state.runtimeSelection;const stale=status?.status==='STALE'&&status.generation===state.workspaceGeneration&&!!selection;node.hidden=!stale;node.textContent=stale?'이전 분석 유지 · '+selection.label+' · '+selection.version+' · 마지막 수락 세대 '+status.generation+'의 API·Trace·로그·SBOM을 표시합니다. 새 분석 후보를 적용하지 못했습니다.':'';}
  function renderPipelineState(value){state.pipelineStatus=value;renderSelectionWorkspaceState();const n=$('pipelineState');n.hidden=!value;if(!value)return;const stale=value.status==='STALE',status=stale?'새 분석을 읽지 못해 이전 분석을 유지합니다.':$('autoRefresh').checked?'저장 기록 확인':'자동 확인 중지';n.classList.toggle('pipeline-warning',stale);n.textContent=value.generation+' · '+status+' · '+new Date().toLocaleTimeString('ko-KR');}
  function invalidateApplications(){begin('applications');state.applicationOffset=0;state.applicationLoaded=false;$('applicationShape').textContent='후보를 조회하면 해당 분석본에서 지원하는 호출 구문을 표시합니다.';$('applicationList').replaceChildren();$('applicationCoverage').textContent='';$('applicationLimitations').textContent='';$('moreApplications').hidden=true;$('retryApplications').hidden=true;setState('applicationState','열면 후보를 조회합니다.');}
  function refreshApplications(){invalidateApplications();if($('applicationPanel').open&&!$('workspace').hidden)void loadApplications(true);}
  async function loadApplications(reset=true){const rev=begin('applications');if(reset){state.applicationOffset=0;$('applicationList').replaceChildren();$('applicationCoverage').textContent='';$('applicationLimitations').textContent='';}setState('applicationState','선택한 버전·모듈의 소스 후보를 불러오는 중…');$('retryApplications').hidden=true;$('moreApplications').hidden=true;try{const data=await api('/api/service/applications',{version:state.snapshotVersion,module:state.module,offset:state.applicationOffset,limit:25},'applications');if(!current('applications',rev))return;state.applicationLoaded=true;const shapes={'spring-static-run.v1':'클래스 리터럴과 String 또는 String[]의 두 인수 호출','spring-static-run.v2':'클래스 리터럴과 문자열 가변 인수, 또는 Class[]와 String[] 호출'};$('applicationShape').textContent=shapes[data.policy]?'지원 구문: '+shapes[data.policy]+'. 타입 근거가 부족하면 미해결로 남깁니다.':'이 분석본의 지원 구문을 확인할 수 없습니다.';const scope=(data.snapshotVersion==='baseline'?'기준선':'현재 스냅샷')+' · '+(state.module||'전체 모듈');const counts=data.statusCounts;const breakdown=counts?'소스 후보 '+counts.CANDIDATE+' · 미해결 '+counts.UNRESOLVED+' · 지원 범위 밖 '+counts.UNSUPPORTED+' · 총 '+data.total+'건':'소스 후보·미해결 위치 '+data.total+'건';const messages={NOT_COLLECTED:'이 분석본에서는 앱 실행 후보를 수집하지 않았습니다. 앱이 없다는 뜻은 아닙니다.',INVALID:'후보 데이터의 형식을 확인할 수 없습니다. 앱의 존재·부재를 판단할 수 없습니다.',CANDIDATES_ONLY:'지원 구문의 소스 후보 위치 '+data.total+'건. 실제 실행 증거가 아닙니다.',PARTIAL:'부분 결과: '+breakdown+'. 분석본 전체에 해석하지 못한 파일·호출이 있어 선택한 모듈도 완전하다고 단정할 수 없습니다.'};setState('applicationState',scope+' · '+(messages[data.availability]||'후보의 수집 상태를 확인할 수 없습니다.'),data.availability==='INVALID'?'error':'');const evidence={FULLY_QUALIFIED:'완전한 타입 경로',EXPLICIT_IMPORT:'명시적 타입 import',STATIC_IMPORT:'명시적 static import',AMBIGUOUS_OR_SHADOWED:'이름 충돌·가려짐'};const status={CANDIDATE:'소스 후보',UNRESOLVED:'미해결',UNSUPPORTED:'지원 범위 밖'};for(const item of data.items||[]){$('applicationList').append(el('li',{class:item.status==='CANDIDATE'?'':'unresolved'},[el('strong',{text:item.className}),el('small',{text:item.module+' · '+item.path+':'+item.line+':'+item.column}),el('small',{text:(status[item.status]||item.status)+' · '+(evidence[item.typeEvidence]||item.typeEvidence)})]));}state.applicationOffset+=(data.items||[]).length;$('moreApplications').hidden=!data.hasMore;const pending={INSTANCE_RUN_UNFINISHED:'인스턴스 run',BUILDER_UNFINISHED:'Builder',SERVLET_INITIALIZER_UNFINISHED:'서블릿 초기화',KOTLIN_UNFINISHED:'Kotlin',WRAPPERS_OR_DYNAMIC_EVALUATION_UNFINISHED:'래퍼·동적 평가'};const unfinished=(data.limitations||[]).filter(x=>pending[x.code]).map(x=>pending[x.code]);$('applicationCoverage').textContent=unfinished.length?'추가 구현·검증 대상: '+unfinished.join(', ')+'.':'';$('applicationLimitations').textContent=(data.limitations||[]).map(x=>x.code+' · '+x.message).join('\n');}catch(error){if(current('applications',rev)&&error.name!=='AbortError'){setState('applicationState',error.message+' 수집 결과를 확인할 수 없습니다.','error');$('retryApplications').hidden=false;}}}
  function renderExplorationScope(){const baseline=state.snapshotVersion==='baseline';$('sourceSummaryTitle').textContent='현재 소스 스냅샷 요약'+(baseline?' · 기준선 탐색 중':'');$('explorationScope').textContent='탐색 범위: '+(baseline?'기준선 '+shortIdentity(state.comparison?.baseline,''):'현재 스냅샷')+' · 목록·그래프·Trace 동일 버전';if(!state.runtimeNavigationBound){state.runtimeNavigationBound=true;$('navigateRuntime').addEventListener('click',()=>{const panel=$('runtimeInvestigation');panel.open=true;requestAnimationFrame(()=>{$('refreshRuntime').focus();panel.scrollIntoView({behavior:'smooth',block:'start'});});});}}
  async function pollWorkspace(){
    if(!state.workspaceGeneration||!$('autoRefresh').checked||document.hidden||state.polling)return;
    state.polling=true;
    try{
      void loadCollectionStatus();const data=await api('/api/service/pipeline-status',{},'pipelinePoll');
      if(data.generation!==state.workspaceGeneration){await loadSummary();return;}
      renderPipelineState(data);
      const selection=state.runtimeSelection,listRevision=state.revisions.runtimeList,mode=state.runtimeMatch;
      if(!selection)return;
      if(state.runtimeOffset<=30){
        const listed=await api('/api/service/runtime',runtimeParams(selection,0),'runtimePoll');
        if(state.runtimeSelection!==selection||!current('runtimeList',listRevision)||mode!==state.runtimeMatch)return;
        const changed=JSON.stringify(state.runtimeTraces)!==JSON.stringify(listed.traces||[]);
        state.runtimeResponse=listed;state.runtimeTraces=listed.traces||[];state.runtimeOffset=state.runtimeTraces.length;state.runtimeMore=!!listed.hasMore;
        renderRuntimeContext(listed,selection);if(changed)renderRuntimeList(listed);
        setState('runtimeState',listed.availability==='LINKED'?(state.runtimeTraces.length?runtimeBasis(listed.basis):'이 선택·버전의 저장 기록이 없습니다. 미실행을 증명하지 않습니다.'):runtimeAvailability(listed.availability));
      }
      const opened=state.selectedTrace,traceRevision=state.revisions.runtimeTrace;
      if(!opened)return;
      const detail=await api('/api/service/runtime-trace',runtimeDetailParams(selection,opened.traceId),'runtimeDetailPoll');
      if(state.runtimeSelection!==selection||state.selectedTrace!==opened||!current('runtimeTrace',traceRevision)||mode!==state.runtimeMatch)return;
      renderRuntimeContext(detail,selection);renderTrace({traceId:opened.traceId,...(detail.trace||{})},detail);renderFederation(detail,selection);if(detail.availability==='LINKED'&&detail.trace)void loadTraceIntegrity(selection,opened.traceId,true);else resetIntegrityPanel();
    }catch(error){
      if(error.name==='AbortError')return;
      const panel=$('pipelineState');
      panel.hidden=false;
      if(error instanceof AccessError){
        if(!(error instanceof UnverifiedAccessError))discardRuntimeEvidence();
        panel.textContent=error.message;
        return;
      }
      panel.textContent=error.message+' 자동 확인 실패 · 현재 결과를 유지합니다. 마지막 성공 확인은 Trace 상세에 표시합니다. 다시 불러오기로 재시도할 수 있습니다.';
    }
    finally{state.polling=false;}
  }
  function bind(){$('applicationPanel').addEventListener('toggle',()=>{if($('applicationPanel').open&&!state.applicationLoaded&&!$('workspace').hidden)void loadApplications(true);});$('retryApplications').addEventListener('click',()=>loadApplications(true));$('moreApplications').addEventListener('click',()=>loadApplications(false));$('retryAll').addEventListener('click',loadSummary);$('retryEndpoints').addEventListener('click',()=>loadList('endpoints',true));$('retryClasses').addEventListener('click',()=>loadList('classes',true));$('retryMethods').addEventListener('click',()=>loadList('methods',true));$('retryGraph').addEventListener('click',()=>state.graphMethodId&&loadGraph(state.graphMethodId,state.selected?.snapshotVersion||'current'));$('retryRuntime').addEventListener('click',()=>state.runtimeSelection&&loadRuntime(state.runtimeSelection,true));$('refreshRuntime').addEventListener('click',()=>state.runtimeSelection&&loadRuntime(state.runtimeSelection,true));$('moreRuntime').addEventListener('click',()=>state.runtimeSelection&&loadRuntime(state.runtimeSelection,false));$('retryTrace').addEventListener('click',()=>state.requestedTrace&&loadRuntimeTrace(state.requestedTrace));$('moduleFilter').addEventListener('change',e=>{state.module=e.target.value;state.className='';reset('모듈 범위가 바뀌었습니다. 목록에서 다시 선택하세요.');refreshApplications();});$('impactFilter').addEventListener('change',e=>{state.impact=e.target.value;clearSelection('변경 영향 범위가 바뀌었습니다. 목록에서 다시 선택하세요.');loadList('endpoints',true);});$('apiRoleFilter').addEventListener('change',e=>{state.apiRole=e.target.value;renderList('endpoints');});$('search').addEventListener('input',queueSearch);$('includePrivate').addEventListener('change',e=>{state.includePrivate=e.target.checked;if(state.graph)renderGraph(state.graph);if(state.tab==='methods')loadList('methods',true);});document.querySelectorAll('.tab').forEach(b=>b.addEventListener('click',()=>activateTab(b.dataset.tab)));document.querySelectorAll('[data-focus]').forEach(b=>b.addEventListener('click',()=>{state.focus=b.dataset.focus;state.className='';$('methodsHeading').textContent='메서드';document.querySelectorAll('[data-focus]').forEach(c=>c.setAttribute('aria-pressed',String(c===b)));clearSelection('메서드 범위가 바뀌었습니다. 목록에서 다시 선택하세요.');loadList('methods',true);}));$('moreEndpoints').addEventListener('click',()=>loadList('endpoints',false));$('moreClasses').addEventListener('click',()=>loadList('classes',false));$('moreMethods').addEventListener('click',()=>loadList('methods',false));$('zoomIn').addEventListener('click',()=>applyScale(state.scale+.1));$('zoomOut').addEventListener('click',()=>applyScale(state.scale-.1));$('fitGraph').addEventListener('click',fitGraph);$('rootGraph').addEventListener('click',()=>document.querySelector('.graph-node.root')?.scrollIntoView({behavior:'smooth',block:'center',inline:'center'}));$('navigateMethod').addEventListener('click',()=>{$('graphViewport').focus();$('graphViewport').scrollIntoView({behavior:'smooth',block:'center'});});$('navigateRuntime').addEventListener('click',()=>{$('runtimePanel').scrollIntoView({behavior:'smooth',block:'start'});$('refreshRuntime').focus();});$('runtimeMatch').addEventListener('change',e=>{state.runtimeMatch=e.target.value;if(state.runtimeSelection)void loadRuntime(state.runtimeSelection,true);});const v=$('graphViewport');let drag;const stop=()=>{drag=null;v.classList.remove('dragging');};v.addEventListener('pointerdown',e=>{if(e.target!==v&&e.target!==$('graphPlane')&&e.target!==$('graphEdges'))return;drag={id:e.pointerId,x:e.clientX,y:e.clientY,left:v.scrollLeft,top:v.scrollTop};v.classList.add('dragging');v.setPointerCapture(e.pointerId);});v.addEventListener('pointermove',e=>{if(!drag||drag.id!==e.pointerId)return;v.scrollLeft=drag.left-(e.clientX-drag.x);v.scrollTop=drag.top-(e.clientY-drag.y);});v.addEventListener('pointerup',stop);v.addEventListener('pointercancel',stop);}
  bind();document.querySelectorAll('.tab').forEach((tab,index,tabs)=>tab.addEventListener('keydown',e=>{const key=e.key;if(!['ArrowLeft','ArrowRight','Home','End'].includes(key))return;e.preventDefault();const next=key==='Home'?0:key==='End'?tabs.length-1:(index+(key==='ArrowRight'?1:-1)+tabs.length)%tabs.length;tabs[next].focus();activateTab(tabs[next].dataset.tab);}));$('autoRefresh').addEventListener('change',()=>{renderPipelineState(state.pipelineStatus);if($('autoRefresh').checked)void pollWorkspace();});$('snapshotFilter').addEventListener('change',e=>{state.snapshotVersion=e.target.value;renderExplorationScope();state.module='';state.className='';$('moduleFilter').value='';refreshApplications();$('methodsHeading').textContent='메서드';clearSelection('스냅샷 범위가 바뀌었습니다. 목록에서 다시 선택하세요.');loadList(state.tab,true);void loadRuntimeContext();});new ResizeObserver(()=>{if(state.graph)fitGraph();}).observe($('graphViewport'));loadSummary();setInterval(pollWorkspace,5000);
})();
