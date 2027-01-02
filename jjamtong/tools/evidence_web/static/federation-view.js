(function (root) {
  'use strict';
  function node(tag, text, className) {
    const item = document.createElement(tag);
    if (text != null) item.textContent = String(text);
    if (className) item.className = className;
    return item;
  }
  function graphView(target, data) {
    const graph = data.graph || {};
    target.replaceChildren(node('p', '정적 호출 후보 · 이 Trace에서 전부 실행됐다는 뜻은 아닙니다.', 'helper'));
    const methods = graph.methods || [];
    if (!methods.length) {
      target.append(node('p', '코드 연결을 확인할 수 없습니다. 다른 빌드로 대체하지 않았습니다.', 'list-state error'));
      return;
    }
    const visible = methods.slice(0, 20), shown = new Set(visible.map(x => x.id));
    const list = node('div', null, 'federated-code-nodes');
    visible.forEach(method => list.append(node('div', (method.className || '').split('.').pop() + '.' + method.name,
      'federated-code-node' + (method.id === graph.rootId ? ' root' : ''))));
    target.append(list);
    const edges = (graph.edges || []).filter(edge => shown.has(edge.source) && shown.has(edge.target));
    const labels = new Map(visible.map(x => [x.id, (x.className || '').split('.').pop() + '.' + x.name]));
    const relations = node('ul', null, 'federated-code-edges');
    edges.slice(0, 30).forEach(edge => relations.append(node('li', labels.get(edge.source) + ' → ' + labels.get(edge.target))));
    target.append(relations, node('p', '선언 ' + visible.length + '/' + methods.length + '개 · 직접 후보 ' + Math.min(edges.length, 30) + '개 표시 · 조회 상태 ' + (graph.status || 'UNKNOWN'), 'helper'));
  }
  function reattachGraph(target, memberKey, detail, restoreFocus) {
    const fold = [...target.querySelectorAll('.federated-member')].find(item => item.dataset.memberKey === memberKey);
    const list = fold?.querySelector('.federated-methods');
    if (!list || list.querySelector('.federated-code')) return;
    const button = [...list.querySelectorAll('button')].find(item => item.dataset.methodId === detail.dataset.methodId);
    if (!button) return;
    list.append(detail);
    fold.open = true;
    if (restoreFocus) button.focus();
  }
  function render(target, federation, navigate) {
    const previous = new Map();
    target.querySelectorAll('.federated-member').forEach(fold => previous.set(fold.dataset.memberKey, {
      open: fold.open,
      code: fold.querySelector('.federated-code')
    }));
    target.replaceChildren();
    target.hidden = !federation;
    if (!federation) return;
    const members = federation.members || [];
    target.append(node('h4', '이 Trace의 서비스별 실행·코드'), node('p',
      (federation.environment || '환경 미확인') + ' · ' + federation.status + ' · 서비스 ' + members.length + '개 · 각 서비스의 정확한 빌드로 조회합니다.', 'helper'));
    const gaps = {
      PEER_ACCESS_DENIED: '다른 서비스의 실행 근거에 대한 조회 권한이 제한됩니다. 허용된 서비스만 표시합니다.',
      SERVICE_NOT_REGISTERED: '예상한 서비스가 등록되지 않아 실행 여부를 확인할 수 없습니다.',
      BUILD_NOT_REGISTERED: '예상한 빌드에 연결된 분석본이 없습니다. 다른 빌드로 대체하지 않았습니다.',
      PARENT_TARGET_UNKNOWN: '부모 스팬의 출처가 불분명하거나 조회 범위에 없습니다.',
      SPAN_LINK_TARGET_UNKNOWN: '스팬 링크의 대상을 확인할 수 없습니다. 부모 관계로 해석하지 않습니다.'
    };
    for (const reason of federation.reasons || []) {
      if (gaps[reason]) target.append(node('p', gaps[reason], 'helper federation-reasons'));
    }
    if (!members.length) target.append(node('p', (federation.reasons || []).join(' · ') || '선택한 버전의 서비스 연결을 확인할 수 없습니다.', 'list-state error'));
    members.forEach(member => {
      const identity = member.buildIdentity || {}, trace = member.trace || {}, spans = trace.spans || [];
      const fold = node('details', null, 'federated-member');
      fold.dataset.memberKey = member.id + ':' + trace.traceId + ':' + JSON.stringify(member.ref || {});
      const prior = previous.get(fold.dataset.memberKey);
      fold.open = !!prior?.open;
      fold.append(node('summary', (identity.module || member.id) + ' · ' + spans.length + ' spans · ' + member.status));
      fold.append(node('p', (identity.build || '빌드 미확인') + ' · revision ' + (identity.revision || '미확인').slice(0, 12), 'helper'));
      const provenance = node('details');
      provenance.append(node('summary', '저장소·분석본 근거'), node('p', identity.repository || '저장소 미확인'), node('code', JSON.stringify(member.ref || {})));
      fold.append(provenance);
      const routes = [...new Set(spans.filter(x => x.spanKind === 'SERVER' && x.httpRoute).map(x => (x.httpMethod || '') + ' ' + x.httpRoute))];
      fold.append(node('p', routes.length ? '관측 API: ' + routes.join(' · ') : '관측된 HTTP SERVER 경로 없음 · 이벤트/내부 실행일 수 있습니다.', 'helper'));
      const reasons = [...new Set([...(member.reasons || []), ...(trace.reasons || [])])];
      if (reasons.length) fold.append(node('p', reasons.join(' · '), 'helper federation-reasons'));
      const list = node('div', null, 'federated-methods');
      (member.sourceMethods || []).forEach(method => {
        const button = node('button', (method.className || '').split('.').pop() + '.' + (method.name || method.methodId), 'btn');
        button.type = 'button';
        button.dataset.methodId = method.methodId;
        button.addEventListener('click', async () => {
          const detail = node('div', '정확한 버전의 코드 후보를 조회하는 중…', 'federated-code');
          detail.dataset.methodId = method.methodId;
          // Every activation revalidates access. A newer activation removes its predecessor's detail.
          list.querySelector('.federated-code')?.remove();
          list.append(detail);
          const activation = {
            button,
            current: () => detail.parentNode !== null,
            show(result, restoreFocus) {
              if (!detail.isConnected && result.graph)
                reattachGraph(target, fold.dataset.memberKey, detail, restoreFocus);
              if (detail.isConnected) graphView(detail, result);
            }
          };
          try {
            await navigate(member.id, method.methodId, activation);
          } catch (error) {
            if (detail.isConnected && error.name !== 'AbortError')
              detail.replaceChildren(node('p', error.message || '코드 조회 실패', 'list-state error'));
          }
        });
        list.append(button);
      });
      if (prior?.code && (member.sourceMethods || []).some(method => method.methodId === prior.code.dataset.methodId)) list.append(prior.code);
      if (!(member.sourceMethods || []).length) list.append(node('p', '정확한 소스 메서드 연결 없음 · 미수집·외부 호출·오버로드 불확실성은 추정하지 않습니다.', 'helper'));
      fold.append(list);
      const unresolved = member.unresolvedSourceMethods || [];
      if (unresolved.length) {
        const candidates = node('details');
        candidates.append(node('summary', '확정하지 못한 소스 메서드 ' + unresolved.length + '개'), node('code', JSON.stringify(unresolved)));
        fold.append(candidates);
      }
      if (spans.length) {
        const observed = node('details');
        observed.append(node('summary', '이 서비스의 관측 spans ' + spans.length + '개'));
        const spanList = node('ul', null, 'federated-span-list');
        spans.forEach(span => spanList.append(node('li', (span.httpRoute ? (span.httpMethod || '') + ' ' + span.httpRoute : (span.class || '').split('.').pop() + '.' + (span.method || '심볼 미수집')) + ' · span ' + span.spanId + ' · 관측 parent ' + (span.parentSpanId || '없음'))));
        observed.append(spanList, node('p', 'parent는 관측 문맥입니다. 소스 코드의 직접 호출을 뜻하지 않습니다.', 'helper'));
        fold.append(observed);
      }
      const links = trace.observedSpanLinks || [];
      if (links.length) {
        const linkFold = node('details');
        linkFold.append(node('summary', '관측 span link ' + links.length + '개 · 부모 관계와 구분'), node('code', JSON.stringify(links)));
        fold.append(linkFold);
      }
      target.append(fold);
    });
    target.append(node('p', '등록 범위 밖의 서비스는 미확인 상태입니다. 빈 결과는 미실행을 증명하지 않습니다.', 'helper'));
  }
  root.JjamFederation = {render};
})(typeof globalThis === 'object' ? globalThis : this);
