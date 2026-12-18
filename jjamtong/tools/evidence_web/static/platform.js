/* The query server identifies its evidence source. /demo is a separate tour. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const previewGuide = 'preview-b의 Trace 탭에서 실행 기록을 고른 뒤 preview-a로 바꿔 보세요. 같은 기록을 다른 빌드와 대조하면 불일치가 표시됩니다.';
  let evidence = { label: '출처 확인 중', summary: '데이터 출처 확인 중' };
  function describeContext(data) {
    if (data?.mode === 'synthetic-preview') {
      return { preview: true, label: '합성 예제', summary: '두 빌드와 한 건의 Trace를 예제로 만들었어요.' };
    }
    if (data?.mode === 'local-read-only') {
      const trace = data.traceSource === 'startup-file-capture' ? '저장된 캡처'
        : data.traceSource === 'not-configured' ? '미설정' : '출처 미확인';
      const source = data.readSource === 'streaming-replica' ? '스트리밍 복제본' : 'DB 분석본';
      return { local: true, label: '실제 로컬 근거', trace, summary: source + ' · Trace ' + trace };
    }
    return { label: '출처 미확인', summary: '데이터 출처를 확인할 수 없어요.' };
  }
  const pages = {
    services: ['SERVICE INTELLIGENCE', '서비스 분석', '빌드별로 코드상 호출 후보와 실행 기록을 대조합니다.', 'catalog'],
    overview: ['ORGANIZATION OVERVIEW', '전사 현황', '현재 확인할 수 있는 근거와 앞으로 연결할 영역을 살펴봅니다.', 'overview'],
    infra: ['INFRASTRUCTURE & ASSETS', '인프라·자산', '워크로드·네트워크·자산 관계를 연결할 영역입니다. 현재 데이터 연결 전이에요.', 'infra'],
    sre: ['RELIABILITY & SECURITY', '운영·보안', '서비스의 신뢰성과 보안 사건을 함께 조사할 영역입니다. 현재 데이터 연결 전이에요.', 'sre'],
    automation: ['CONTINUOUS AUTOMATION', '자동화', '발견·분석·갱신 작업의 흐름과 실행 이력을 연결할 영역입니다.', 'automation'],
    connectors: ['PLATFORM MANAGEMENT', '플랫폼 관리', '데이터 연결과 플랫폼 상태를 관리할 영역입니다.', 'connectors']
  };
  const node = (tag, text, className) => {
    const result = document.createElement(tag);
    if (text) result.textContent = text;
    if (className) result.className = className;
    return result;
  };
  function action(text, target, demo = false) {
    const result = node(demo ? 'a' : 'button', text, 'btn' + (demo ? '' : ' primary'));
    if (demo) result.href = '/demo#' + pages[target][3];
    else { result.type = 'button'; result.dataset.page = target; }
    return result;
  }
  function placeholder(key) {
    const host = $('platformPlaceholder');
    host.replaceChildren();
    const panel = node('div', '', 'panel');
    panel.append(node('span', key === 'overview' ? '⌁' : '⬡', 'placeholder-icon'));
    panel.append(node('span', key === 'overview' ? evidence.label : '데이터 연결 전', 'badge ' + (key === 'overview' && evidence.local ? 'green' : 'amber')));
    const heading = node('h2', key === 'overview' ? '서비스 분석에서 빌드별 근거를 확인하세요.' : pages[key][1] + '의 실제 데이터는 아직 연결 전이에요.');
    heading.id = 'placeholderTitle';
    panel.append(heading);
    panel.append(node('p', key === 'overview'
      ? (evidence.preview ? previewGuide : evidence.summary)
      : '이 영역도 JJAM-TONG의 구현 범위입니다. 지금은 실제 수집 결과가 없으며, 제품 데모에서 완성될 화면의 탐색 흐름을 확인할 수 있어요.'));
    const actions = node('div', '', 'actions');
    actions.append(action('서비스 분석 보기', 'services'), action('제품 데모로 보기 ↗', key, true));
    panel.append(actions);
    host.append(panel);
    if (key === 'overview') {
      const cards = node('div', '', 'platform-capabilities');
      for (const [title, status, description] of [
        ['버전별 코드 관계', evidence.label, '분석본을 직접 선택하고 메서드의 정적 호출 후보를 살펴봅니다.'],
        ['요청 실행 기록', evidence.trace || evidence.label, 'Trace가 있으면 선택한 빌드와 대조합니다. 실시간 유입 기록은 아닙니다.'],
        ['인프라·자산·보안', '연결 전', '제품 데모에서 전체 범위의 사용 흐름을 확인할 수 있습니다.']
      ]) {
        const card = node('article', '', 'panel');
        card.append(node('span', status, 'badge'), node('h3', title), node('p', description));
        cards.append(card);
      }
      host.append(cards);
    }
  }
  function show(key, updateUrl = true) {
    if (!pages[key]) key = 'services';
    const [eyebrow, title, description] = pages[key];
    $('platformTitle').textContent = title;
    $('platformDescription').textContent = evidence.preview && key === 'services' ? previewGuide : description;
    $('platformEyebrow').textContent = eyebrow;
    $('platformCrumb').textContent = title;
    document.title = 'JJAM-TONG · ' + title;
    for (const button of document.querySelectorAll('[data-page]')) {
      const active = button.dataset.page === key;
      if (button.closest('nav')) {
        button.classList.toggle('active', active);
        if (active) button.setAttribute('aria-current', 'page');
        else button.removeAttribute('aria-current');
      }
    }
    $('liveWorkspace').hidden = key !== 'services';
    $('platformPlaceholder').hidden = key === 'services';
    $('connectionBanner').hidden = key !== 'services';
    $('pageDataMode').textContent = evidence.preview || key === 'services' ? evidence.label : key === 'overview' ? '연결 현황' : '데이터 연결 전';
    $('pageDataMode').className = 'badge ' + (key === 'services' && evidence.local ? 'green' : 'amber');
    if (key !== 'services') placeholder(key);
    if (updateUrl) history.replaceState(null, '', '#' + key);
  }
  document.addEventListener('evidence-context', ({ detail }) => {
    evidence = describeContext(detail);
    $('navMode').textContent = evidence.preview ? '예제' : evidence.local ? '연결' : '조회';
    $('welcomeMode').textContent = evidence.label;
    $('modeBadge').textContent = evidence.label + ' · 읽기 전용';
    $('connectionBanner').className = detail ? 'connection-banner' : 'connection-banner unavailable';
    const account = detail?.authenticatedUser;
    $('sourceBadge').textContent = account ? evidence.summary + ' · 로그인 ' + account : evidence.summary;
    show(location.hash.slice(1), false);
  });
  document.addEventListener('click', event => {
    const button = event.target.closest('button[data-page]');
    if (button) show(button.dataset.page);
  });
  window.addEventListener('hashchange', () => show(location.hash.slice(1), false));
  show(location.hash.slice(1), false);
})();
