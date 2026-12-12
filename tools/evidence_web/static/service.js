(() => {
  'use strict';
  const $ = id => document.getElementById(id), SVG = 'http://www.w3.org/2000/svg';
  const queryContractHeader='X-JJAM-TONG-Query-Contract', queryContract='jjamtong.service-query.v1';
  const state = { module:'', q:'', tab:'endpoints', focus:'connected', includePrivate:true, endpoints:[], methods:[], endpointOffset:0, methodOffset:0, methodSnapshot:null, selected:null, graph:null, graphMethodId:null, selectedEdge:null, scale:1, revisions:{}, controllers:{}, didAutoSelect:false, selectedRoute:null };
  const text = value => value == null ? '—' : String(value), short = value => String(value || '').split('.').pop();
  function sourceLocation(file, line) {
    if (Number.isInteger(line) && line>0) return file ? file+':'+line : '소스 줄 '+line;
    return file ? file+' · 줄 위치 미수집' : '줄 위치 미수집';
  }
  function el(tag, props={}, children=[]) { const node=document.createElement(tag); Object.entries(props).forEach(([key,value])=>key==='text'?node.textContent=text(value):key==='class'?node.className=value:node.setAttribute(key,value)); node.append(...children); return node; }
  function path(props) { const node=document.createElementNS(SVG,'path'); Object.entries(props).forEach(([key,value])=>node.setAttribute(key,value)); return node; }
  function setState(id, message, type='') { const node=$(id); node.className='list-state '+type; node.textContent=message; }
  function begin(slot) { state.revisions[slot]=(state.revisions[slot]||0)+1; state.controllers[slot]?.abort(); return state.revisions[slot]; }
  function current(slot, revision) { return state.revisions[slot]===revision; }
  class QueryContractError extends Error {
    constructor(serverContract) {
      super('화면과 조회 서버의 계약 버전이 호환되지 않습니다. '+
        (serverContract?'같은 버전의 화면과 서버를 사용하세요.':'서버가 조회 계약 버전을 알려 주는지 확인하세요.'));
    }
  }
  async function api(route, params, slot) {
    const controller=new AbortController();
    state.controllers[slot]=controller;
    const query=new URLSearchParams(Object.entries(params).filter(([,value])=>value!==''&&value!=null));
    const response=await fetch(route+(query.size?'?'+query:''),{
      headers:{Accept:'application/json',[queryContractHeader]:queryContract},signal:controller.signal,
    });
    const serverContract=response.headers.get(queryContractHeader);
    if (serverContract!==queryContract) throw new QueryContractError(serverContract);
    let data;
    try { data=await response.json(); } catch { throw new Error('서버 응답을 읽을 수 없습니다.'); }
    if (!response.ok) {
      if (data.error==='QUERY_CONTRACT_MISMATCH') throw new QueryContractError(serverContract);
      throw new Error(data.message||data.error||'조회에 실패했습니다.');
    }
    return data;
  }
  function showPageError(error, slot) {
    const page=$('pageState');
    page.dataset.request=slot;
    page.hidden=false;
    page.className='page-state error';
    page.textContent=error.message+($('workspace').hidden?'':' 마지막으로 확인한 근거를 표시합니다.');
  }
  function metric(label,value) { return el('div',{},[el('dt',{text:label}),el('dd',{text:value??0})]); }
  function formatDate(value) { const date=new Date(value); return value&& !Number.isNaN(+date)?date.toLocaleString('ko-KR'):text(value||'수집 시각 없음'); }
  function notices(target, items=[]) { target.replaceChildren(); if (!items.length) return; const notice=item=>el('div',{class:'notice'},[el('strong',{text:item.code}),document.createTextNode((item.count!=null?' '+item.count+' · ':' ')+text(item.message))]); if (items.length>2) { const details=el('details',{class:'notice-summary'},[el('summary',{text:items.length+'개 분석 제한 사항'})]); items.forEach(item=>details.append(notice(item))); target.append(details); } else items.forEach(item=>target.append(notice(item))); }
  function clearSelection(message='목록에서 메서드 또는 API를 선택하세요.') { begin('methodDetail'); begin('graph'); state.selected=null; state.selectedRoute=null; state.graph=null; state.graphMethodId=null; state.selectedEdge=null; $('detailTitle').textContent='아직 선택되지 않음'; $('detailSummary').textContent=message; $('detailBody').hidden=true; $('graphTitle').textContent='메서드를 선택하세요'; setState('graphState',message); $('graphNodes').replaceChildren(); $('graphEdges').replaceChildren(); $('privateGraphLegend').hidden=true; $('graphNotes').replaceChildren(); $('callsiteList').replaceChildren(); $('callsiteState').textContent='그래프의 관계를 선택하면 선언된 분기 조건과 줄을 봅니다.'; $('callsiteDetail').replaceChildren(); $('callsiteDetail').hidden=true; $('retryGraph').hidden=true; }
  function retry(kind, visible) { $(kind==='graph'?'retryGraph':kind==='methods'?'retryMethods':'retryEndpoints').hidden=!visible; }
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
      loadingList=true;
      await loadList(tab,true,undefined,{data,revision});
    } catch (error) {
      if (!current('summary',revision)||error.name==='AbortError'||(!loadingList&&!viewUnchanged())) return;
      if (!(error instanceof QueryContractError)) {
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
  function renderSummary(data) { const service=data.service||{}, metrics=data.metrics||{}; $('serviceName').textContent=text(service.name||'서비스 소스 분석'); $('revision').textContent=text(service.revision||'소스 revision 없음'); $('serviceContext').textContent='소스 선언과 정적 호출 후보를 탐색합니다. 런타임 실행 기록은 수집되지 않았습니다.'; $('capturedAt').textContent='수집 '+formatDate(service.capturedAt); $('sourceMeta').textContent='범위 '+text(service.scope)+' · runtime '+text(service.runtime)+' · artifact '+text(service.artifact)+(service.dirty?' · 수집 당시 작업 트리 수정 있음':''); $('metrics').replaceChildren(metric('소스 파일',metrics.sourceFiles),metric('파싱됨',metrics.parsedFiles),metric('메서드',metrics.methodCount),metric('API',metrics.routeCount),metric('호출 후보',metrics.edgeCount),metric('미해결',metrics.unresolvedCallCount),metric('추상 선언',metrics.abstractDeclarations),metric('분석 시간',metrics.analysisSeconds==null?'—':Number(metrics.analysisSeconds).toFixed(2)+'s')); $('routeCount').textContent=metrics.routeCount??0; $('methodCount').textContent=metrics.methodCount??0; $('sourceDetails').replaceChildren(...[['revision',service.revision],['source sha256',service.sourceSha256],['captured at',service.capturedAt],['source revision',service.dirty?'수집 당시 Git 작업 트리에 수정 있음':'수집 당시 Git 작업 트리 수정 없음'],['schema',data.schema],['failed files',metrics.failedFiles],['max RSS (bytes)',metrics.maxRssBytes],...Object.entries(data.provenance||{})].map(([key,value])=>el('div',{},[el('dt',{text:key}),el('dd',{text:value})]))); const select=$('moduleFilter'); select.replaceChildren(el('option',{value:'',text:'전체 모듈'}),...(data.modules||[]).map(module=>el('option',{value:module.id,text:module.name+' · API '+module.routes+' · 메서드 '+module.methods}))); select.value=state.module; notices($('limitations'),[...(data.limitations||[]),...(data.fileDiagnostics||[]).map(item=>({...item,message:item.path+' · '+item.message}))]); }
  function listParams(kind, offset) { return {module:state.module,q:state.q,offset,limit:80,...(kind==='methods'?{focus:state.focus,include_private:state.includePrivate}:{})}; }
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
    const stateId=methods?'methodState':'endpointState', offsetKey=methods?'methodOffset':'endpointOffset';
    const more=$(methods?'moreMethods':'moreEndpoints');
    const list=$(methods?'methodList':'endpointList');
    const detailRevision=state.revisions.methodDetail, graphRevision=state.revisions.graph;
    const active=()=>current(slot,revision)&&(!refresh||(state.revisions[listSlot]===listRevision&&
      state.tab===kind&&state.revisions.methodDetail===detailRevision&&state.revisions.graph===graphRevision));
    function commitSummary() {
      if (!refresh) return;
      begin('endpointsList'); begin('methodsList');
      clearSelection('분석 정보를 갱신하는 중입니다.');
      renderSummary(refresh.data);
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
      const data=await api('/api/service/'+kind,listParams(kind,reset?0:state[offsetKey]),slot);
      if (!active()) return;
      const first=refresh&&!methods ? data.items?.[0] : null;
      const selection=first ? await readSelection(first,slot,active) : null;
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
      const items=data.items??[];
      state[kind].push(...items);
      state[offsetKey]=(data.offset??0)+items.length;
      renderList(kind);
      const shown=state[kind].length;
      if (methods) renderMethodSearch(data,shown);
      else setState(stateId,shown?'총 '+(data.total??shown)+'개 중 '+shown+'개를 표시합니다.':'조건에 맞는 API가 없습니다.');
      more.hidden=!data.hasMore;
      if (!methods&&reset&&!state.didAutoSelect&&state.endpoints[0]) {
        state.didAutoSelect=true;
        if (selection) commitSelection(first,selection);
        else select(state.endpoints[0]);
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

  function renderList(kind) {
    const methods=kind==='methods';
    $(methods?'methodList':'endpointList').replaceChildren(...state[kind].map(methods?methodRow:endpointRow));
  }
  function row(cls,item,children) { const button=el('button',{type:'button',class:'result '+cls+((state.selected?.id===item.id||state.selectedRoute?.id===item.id)?' selected':'')},children); button.addEventListener('click',()=>select(item)); return button; }
  function endpointRow(route) { const handler=route.handlerId?short(route.controller)+' · handler 연결됨':'handler 연결 불가 · 추정하지 않음'; return row('endpoint',route,[el('span',{class:'verb '+(route.resolution==='unresolved'?'unresolved':'').trim(),text:route.httpMethod}),el('span',{},[el('b',{text:route.path}),el('small',{text:handler+' · '+sourceLocation(route.source?.path,route.source?.line)})]),el('span',{class:'counts',text:route.module})]); }
  function methodRow(method) { const flags=[method.visibility,method.kind==='constructor'?'constructor':'',method.abstract?'abstract':'',method.static?'static':''].filter(Boolean).join(' · '); return row('method',method,[el('span',{class:'verb',text:method.kind==='constructor'?'new':'ƒ'}),el('span',{},[el('b',{text:short(method.className)+'.'+method.name}),el('small',{text:(flags?flags+' · ':'')+sourceLocation(method.path,method.line)})]),el('span',{class:'counts',text:'in '+(method.incoming??0)+' · out '+(method.outgoing??0)})]); }
  async function readSelection(item,slot,active) {
    const id=item.httpMethod?item.handlerId:item.id;
    if (!id) return {failure:'handler 연결 정보를 사용할 수 없습니다. 메서드를 추정하지 않습니다.'};
    let data;
    try { data=await api('/api/service/method',{id},slot); }
    catch (error) {
      if (error instanceof QueryContractError||error.name==='AbortError') throw error;
      return {failure:error.message};
    }
    if (!active()||!data.method) return {data};
    try { return {data,graph:await fetchGraph(data.method.id,slot)}; }
    catch (error) {
      if (error instanceof QueryContractError||error.name==='AbortError') throw error;
      return {data,graphError:error};
    }
  }
  function commitSelection(route, {data,graph,graphError,failure}) {
    clearSelection();
    state.selectedRoute=route;
    const method=data?.method;
    renderDetail(method,data?.diagnostics||[],failure);
    if (!method) return;
    state.graphMethodId=method.id;
    $('graphTitle').textContent=(route?route.httpMethod+' '+route.path+' · ':'')+
      '호출 후보 · '+short(method.className)+'.'+method.name;
    if (graphError) {
      setState('graphState',graphError.message,'error');
      retry('graph',true);
    } else {
      state.graph=graph;
      renderGraph(graph);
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
      commitSelection(route,selection);
    } catch (error) {
      if (!active()||error.name==='AbortError') return;
      if (error instanceof QueryContractError) showPageError(error,slot);
      else commitSelection(route,{failure:error.message});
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
    $('detailSummary').textContent=sourceLocation(method.path,method.line)+' · 정적 선언';
    $('detailBody').hidden=false;
    const details=[['module',method.module],['class',method.className],['visibility',method.visibility||'—'],
      ['kind',method.kind],['incoming',method.incoming],['outgoing',method.outgoing],
      ['flags',[method.abstract&&'abstract',method.static&&'static'].filter(Boolean).join(', ')||'—'],
      ['noise',(method.noiseReasons||[]).join(', ')||'—']];
    if (mapping) details.unshift(['API 매핑',mapping,{style:'grid-column:1 / -1'}]);
    $('detailList').replaceChildren(...details.map(([key,value,props={}])=>el('div',props,[el('dt',{text:key}),el('dd',{text:value})])));
    $('identifier').textContent=JSON.stringify({id:method.id,signature:method.signature,path:method.path,line:method.line},null,2);
    renderList(state.tab);
    notices($('graphNotes'),diagnostics);
  }
  function fetchGraph(id,slot) {
    return api('/api/service/graph',{method_id:id,depth:4,nodes:80,edges:200},slot);
  }
  async function loadGraph(id) {
    const revision=begin('graph');
    setState('graphState','호출 후보를 조회하는 중…','loading');
    retry('graph',false);
    try {
      const data=await fetchGraph(id,'graph');
      if (!current('graph',revision)) return;
      state.graph=data;
      renderGraph(data);
    } catch (error) {
      if (current('graph',revision)&&error.name!=='AbortError') {
        setState('graphState',error.message,'error');
        retry('graph',true);
      }
    }
  }
  function layout(methods,edges,root) { const outgoing=new Map(methods.map(method=>[method.id,[]])); edges.forEach(edge=>outgoing.get(edge.source)?.push(edge.target)); const distance=new Map([[root,0]]), queue=[root]; for(let index=0;index<queue.length;index+=1) (outgoing.get(queue[index])||[]).forEach(target=>{if(!distance.has(target)){distance.set(target,distance.get(queue[index])+1);queue.push(target);}}); let next=Math.max(-1,...distance.values())+1; methods.filter(method=>!distance.has(method.id)).sort((a,b)=>a.id.localeCompare(b.id)).forEach(method=>distance.set(method.id,next++)); const columns=new Map(); methods.forEach(method=>{const col=distance.get(method.id);if(!columns.has(col))columns.set(col,[]);columns.get(col).push(method);}); const positions=new Map(), rows=Math.max(1,...[...columns.values()].map(items=>items.length)); [...columns.entries()].sort(([a],[b])=>a-b).forEach(([col,items])=>items.sort((a,b)=>a.id.localeCompare(b.id)).forEach((method,row)=>positions.set(method.id,{x:28+col*225,y:35+row*110}))); return {positions,width:Math.max(620,columns.size*225+35),height:Math.max(310,rows*110+45)}; }
  function renderGraph(data) {
    state.selectedEdge=null;
    $('callsiteDetail').replaceChildren();
    $('callsiteDetail').hidden=true;
    const view=JjamGraphView.projectGraph(data,{includePrivate:state.includePrivate});
    if (!view.methods.length) {
      setState('graphState','표시할 선언이 없습니다. 조회 범위와 분석 제한을 확인하세요.');
      return;
    }
    const drawn=layout(view.methods,[...view.edges,...view.collapsedEdges],data.rootId);
    const plane=$('graphPlane'), svg=$('graphEdges');
    plane.style.width=drawn.width+'px';
    plane.style.height=drawn.height+'px';
    svg.setAttribute('viewBox','0 0 '+drawn.width+' '+drawn.height);
    svg.setAttribute('width',drawn.width);
    svg.setAttribute('height',drawn.height);
    const hidden=view.hiddenNodes?' · private '+view.hiddenNodes+'개 숨김 · 경유 연결 '+view.collapsedEdges.length+'개':'';
    setState('graphState',(data.status==='PARTIAL'?'부분 결과 · ':'')+view.methods.length+'개 선언 · '+view.edges.length+'개 직접 호출 후보'+hidden);
    const defs=document.createElementNS(SVG,'defs');
    for (const [id,color] of [['service-arrow','#739454'],['private-path-arrow','#815825']]) {
      const marker=document.createElementNS(SVG,'marker');
      Object.entries({id,viewBox:'0 0 10 10',refX:'9',refY:'5',markerWidth:'7',markerHeight:'7',orient:'auto'}).forEach(([key,value])=>marker.setAttribute(key,value));
      marker.append(path({d:'M 0 0 L 10 5 L 0 10 z',fill:color}));
      defs.append(marker);
    }
    svg.replaceChildren(defs);
    for (const edge of view.edges) {
      const from=drawn.positions.get(edge.source), to=drawn.positions.get(edge.target);
      svg.append(path({class:'graph-edge',d:'M '+(from.x+170)+' '+(from.y+32)+' L '+to.x+' '+(to.y+32),'marker-end':'url(#service-arrow)'}));
    }
    for (const edge of view.collapsedEdges) {
      const from=drawn.positions.get(edge.source), to=drawn.positions.get(edge.target);
      const y=from.y+58, targetY=to.y+58;
      let d;
      if (from.x===to.x) {
        const right=from.x+170, bend=right+28, endY=edge.source===edge.target?targetY-36:targetY;
        d=`M ${right} ${y} C ${bend} ${y}, ${bend} ${endY}, ${right} ${endY}`;
      } else {
        const outgoingRight=from.x<to.x, x=outgoingRight?from.x+170:from.x, targetX=outgoingRight?to.x:to.x+170;
        d=`M ${x} ${y} Q ${(x+targetX)/2} ${(y+targetY)/2+25}, ${targetX} ${targetY}`;
      }
      svg.append(path({class:'graph-edge graph-edge-collapsed',d,'marker-end':'url(#private-path-arrow)'}));
    }
    $('privateGraphLegend').hidden=!view.collapsedEdges.length;
    $('graphNodes').replaceChildren(...view.methods.map(method=>{
      const point=drawn.positions.get(method.id), root=method.id===data.rootId;
      const node=el('button',{type:'button',class:'graph-node'+(root?' root':'')+(method.id===state.selected?.id?' selected':''),
        style:'left:'+point.x+'px;top:'+point.y+'px',
        title:method.className+'.'+method.name+method.signature+' · '+sourceLocation(method.path,method.line)},[
        el('b',{text:short(method.className)+'.'+method.name+(root&&method.visibility==='private'?' · root (private 예외)':'')}),
        el('small',{text:text(method.visibility||'—')+' · '+sourceLocation(null,method.line)})]);
      node.addEventListener('click',()=>select(method,true));
      return node;
    }));
    renderCallsites(view.edges,view.methods,data.boundaries||[]);
    renderPrivatePaths(view.collapsedEdges,data.methods);
    const limits=view.collapsedTruncated?[{code:'GRAPH_VIEW_LIMIT',message:'화면의 표시 한도에 도달해 일부 관계를 생략했습니다.'}]:[];
    notices($('graphNotes'),[...(data.reasons||[]),...(data.diagnostics||[]),...limits]);
    fitGraph();
  }
  const methodLabel = (method,id) => method ? short(method.className)+'.'+method.name : id;
  function renderPrivatePaths(edges,methods) {
    if (!edges.length) return;
    const byId=new Map(methods.map(method=>[method.id,method])), list=$('callsiteList');
    const label=id=>methodLabel(byId.get(id),id);
    for (const edge of edges) {
      const title=label(edge.source)+' → '+label(edge.target)+' · private '+(edge.witness.methodIds.length-2)+'개 경유';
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
  function applyScale(value){state.scale=Math.max(.5,Math.min(1.7,value));$('graphPlane').style.transform='scale('+state.scale+')';}
  function fitGraph(){const view=$('graphViewport'),plane=$('graphPlane'),width=parseFloat(plane.style.width)||900,height=parseFloat(plane.style.height)||580;applyScale(Math.max(.85,Math.min(1,(view.clientWidth-24)/width,(view.clientHeight-24)/height)));view.scrollTo({left:0,top:0,behavior:'smooth'});}
  function reset(message){clearTimeout(searchTimer);state.q=$('search').value;loadList(state.tab,true,message);}
  function activateTab(tab){state.tab=tab;document.querySelectorAll('.tab').forEach(button=>{const active=button.dataset.tab===tab;button.classList.toggle('active',active);button.setAttribute('aria-selected',String(active));});$('endpointsPane').hidden=tab!=='endpoints';$('methodsPane').hidden=tab!=='methods';$('search').placeholder=tab==='methods'?'클래스 · 메서드 · 시그니처 검색':'API 경로 · HTTP 메서드 · 컨트롤러 검색';reset('탐색 범위가 바뀌었습니다. 목록에서 다시 선택하세요.');}
  let searchTimer;
  function queueSearch() {
    clearTimeout(searchTimer);
    state.q=$('search').value;
    begin(state.tab+'List');
    const methods=state.tab==='methods';
    $(methods?'methodList':'endpointList').hidden=true;
    $(methods?'moreMethods':'moreEndpoints').hidden=true;
    if (methods) methodSearchScope.hidden=true;
    retry(state.tab,false);
    setState(methods?'methodState':'endpointState','서버에서 검색하는 중…','loading');
    begin('methodDetail'); begin('graph');
    searchTimer=setTimeout(()=>loadList(state.tab,true,'검색 조건이 바뀌었습니다. 목록에서 다시 선택하세요.'),220);
  }
  function bind(){ $('retryAll').addEventListener('click',loadSummary);$('retryEndpoints').addEventListener('click',()=>loadList('endpoints',true));$('retryMethods').addEventListener('click',()=>loadList('methods',true));$('retryGraph').addEventListener('click',()=>state.graphMethodId&&loadGraph(state.graphMethodId));$('moduleFilter').addEventListener('change',event=>{state.module=event.target.value;reset('모듈 범위가 바뀌었습니다. 목록에서 다시 선택하세요.');});$('search').addEventListener('input',queueSearch);$('includePrivate').addEventListener('change',event=>{state.includePrivate=event.target.checked;if(state.graph)renderGraph(state.graph);if(state.tab==='methods')loadList('methods',true);});document.querySelectorAll('.tab').forEach(button=>button.addEventListener('click',()=>activateTab(button.dataset.tab)));document.querySelectorAll('[data-focus]').forEach(button=>button.addEventListener('click',()=>{state.focus=button.dataset.focus;document.querySelectorAll('[data-focus]').forEach(candidate=>candidate.setAttribute('aria-pressed',String(candidate===button)));loadList('methods',true,'메서드 범위가 바뀌었습니다. 목록에서 다시 선택하세요.');}));$('moreEndpoints').addEventListener('click',()=>loadList('endpoints',false));$('moreMethods').addEventListener('click',()=>loadList('methods',false));$('zoomIn').addEventListener('click',()=>applyScale(state.scale+.1));$('zoomOut').addEventListener('click',()=>applyScale(state.scale-.1));$('fitGraph').addEventListener('click',fitGraph);$('rootGraph').addEventListener('click',()=>document.querySelector('.graph-node.root')?.scrollIntoView({behavior:'smooth',block:'center',inline:'center'}));$('navigateMethod').addEventListener('click',()=>{activateTab('methods');document.querySelector('.result.selected')?.focus();});const view=$('graphViewport');let drag;const stop=()=>{drag=null;view.classList.remove('dragging');};view.addEventListener('pointerdown',event=>{if(event.target!==view&&event.target!==$('graphPlane')&&event.target!==$('graphEdges'))return;drag={id:event.pointerId,x:event.clientX,y:event.clientY,left:view.scrollLeft,top:view.scrollTop};view.classList.add('dragging');view.setPointerCapture(event.pointerId);});view.addEventListener('pointermove',event=>{if(!drag||drag.id!==event.pointerId)return;view.scrollLeft=drag.left-(event.clientX-drag.x);view.scrollTop=drag.top-(event.clientY-drag.y);});view.addEventListener('pointerup',stop);view.addEventListener('pointercancel',stop); }
  bind();new ResizeObserver(()=>{if(state.graph)fitGraph();}).observe($('graphViewport'));loadSummary();
})();
