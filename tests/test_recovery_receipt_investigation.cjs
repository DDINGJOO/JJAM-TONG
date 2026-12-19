'use strict';
const assert = require('node:assert/strict');
const {createHash,webcrypto} = require('node:crypto');
const {readFileSync,statSync} = require('node:fs');
const {dirname,join} = require('node:path');
const {bindFlowInputs,compareJoinFiles,pairRecord,readFlow} = require('../jjamtong/tools/evidence_web/static/unified.js');

if (!globalThis.crypto) Object.defineProperty(globalThis,'crypto',{value:webcrypto});
const digest = raw => createHash('sha256').update(raw).digest('hex');
const encode = value => JSON.stringify(value, (_,v) => v && typeof v === 'object' && !Array.isArray(v)
  ? Object.fromEntries(Object.keys(v).sort().map(key => [key,v[key]])) : v);
const schema = 'jjamtong.flow.v1';
const receiptSchema = 'jjamtong.collection-recovery.v1';
const wrap = (stage,previous,evidence) => ({schema,stage,previous,evidence});

function example(status = 'matched', {origin = 'recorded', empty = false, build = 'build'} = {}) {
  const traces = (empty || ['unresolved','mismatch'].includes(status) ? [] :
    origin === 'synthetic' ? ['queue'] : ['queue','worker'])
    .map((name,i) => ({traceSha256:digest(name),spanCount:i+1,startUnixNano:'1700',endUnixNano:'1800'}));
  const stored = {status:empty && status === 'partial' ? 'unresolved' : status,
    traces,buildSha256:digest(build),sourceSha256:digest('source'),logSha256:digest('log'),
    matchedSpans:traces.reduce((n,row) => n+row.spanCount,0),
    rejectedBatches:status === 'partial' ? 1 : 0,mismatchedSpans:status === 'mismatch' ? 1 : 0,conflictingSpans:0};
  const collection = encode(wrap('collect',null,stored));
  const collectionSha256 = digest(collection);
  const store = encode(wrap('store',collectionSha256,stored));
  const storeSha256 = digest(store);
  const gap = reason => ({reason,status:'unknown'});
  const relations = traces.map(({traceSha256}) => origin === 'recorded' ? {
    traceSha256,observation:'unknown',deployment:gap('missing_scope'),assets:gap('unverified_deployment'),
    events:gap('missing_scope'),missing:['org','environment','service','deployment','resource']
  } : {
    traceSha256,observation:'candidate',deployment:{status:'match',reason:null,deploymentSha256:digest('deployment')},
    assets:{status:'unknown',count:0,sharedCount:0},events:{status:'restricted'}
  });
  const raw = encode(wrap('join',storeSha256,{collectionSha256,origin,relations,stored}));
  return {raw,receipt:{schema:receiptSchema,collectionSha256,storeSha256},traces,collection,store};
}

function screen() {
  const field = () => ({value:'',focus(){},addEventListener(type,fn){this[type]=fn;}});
  const file = field(), pin = field(), recoveryFile = field(), recoveryPin = field();
  const status = {}, download = field(), restart = field(), recoveryVerify = field();
  const receipt = field(), pairFile = field(), pairPin = field(), handoff = field();
  const view = {status,download,restart,pin,recoveryPin,recoveryFile,pairPin,data:null,saved:[]};
  view.verify = bindFlowInputs({file,pin,recoveryFile,recoveryPin,recoveryVerify,status,download,restart,
    receipt,pairFile,pairPin,handoff,refreshPin:field(),environment:field(),panel:{isConnected:true},
    result:{replaceChildren(){view.data=null;}}},
    data => {view.data=data;}, record => view.saved.push(record));
  function select(input, selected) {
    input.files = [selected];
    return input.change();
  }
  view.selectJoin = (selected,expected) => {
    pin.value = expected;
    return select(file,selected);
  };
  view.openJoin = (raw, expected = digest(raw)) => view.selectJoin(new Blob([raw]),expected);
  view.selectPair = (raw, expected = digest(raw)) => {
    pairPin.value = expected;
    return select(pairFile,new Blob([raw]));
  };
  view.selectHandoff = raw => select(handoff,new Blob([raw]));
  view.selectVerification = item => select(receipt,new Blob([JSON.stringify(item)]));
  view.selectRecovery = selected => {
    recoveryFile.value = 'selected';
    return select(recoveryFile,selected);
  };
  view.verifyRecovery = () => recoveryVerify.click();
  view.openRecovery = (raw, expected = digest(raw)) => {
    recoveryPin.value = expected;
    recoveryPin.input();
    view.selectRecovery(new Blob([raw]));
    return view.verifyRecovery();
  };
  view.blocked = pattern => {
    assert.equal(view.data,null);
    assert.equal(download.disabled,true);
    assert.match(status.textContent,pattern);
    const saves = view.saved.length;
    download.click();
    assert.equal(view.saved.length,saves);
  };
  return view;
}

async function ordinaryInvestigationBeforeRecovery(view, raw, expected) {
  await view.openJoin(raw,expected);
  const original = view.data;
  assert.ok(original?.rows.length);
  const saves = view.saved.length;

  // Dismissing the picker before a recovery selection keeps the completed investigation available.
  view.recoveryFile.click();
  view.recoveryFile.cancel();
  assert.equal(view.data,original);
  assert.equal(view.download.disabled,false);

  // Check both recovery controls before any file is selected, including cancellation of the first picker.
  view.recoveryPin.value = digest('draft receipt');
  view.recoveryPin.input();
  assert.equal(view.data,original);
  assert.equal(view.download.disabled,false);
  for (const attempt of [view.verifyRecovery,
    () => view.recoveryPin.keydown({key:'Enter',isComposing:false})]) {
    await attempt();
    assert.match(view.status.textContent,/대조할 복구 기록을 선택/);
    view.recoveryFile.click();
    view.recoveryFile.cancel();
    assert.equal(view.data,original);
    assert.equal(view.download.disabled,false);
  }
  view.pin.input();
  view.blocked(/근거 검증을 누르세요/);
  view.recoveryFile.click();
  view.recoveryFile.cancel();
  view.recoveryFile.files = [];
  view.recoveryFile.change();
  view.blocked(/근거 검증을 누르세요/);
  await view.verify();
  assert.deepEqual(view.data,original);
  assert.match(view.status.textContent,/파일 검증 성공/);
  view.download.click();
  assert.equal(view.saved.length,saves+1);
  assert.equal(view.saved[saves].fileSha256,original.digest);
  view.recoveryPin.value = '';
  view.recoveryPin.input();
}

async function syntheticCases() {
  const view = screen();
  const {raw,receipt,traces} = example();
  await ordinaryInvestigationBeforeRecovery(screen(),raw);
  const marker = encode(receipt);
  let reads = 0;
  let textReads = 0;
  const file = new Blob([marker]);
  const selectedReceipt = {
    size:file.size,
    async arrayBuffer(){reads++; return file.arrayBuffer();},
    async text(){textReads++; return file.text();}
  };
  view.selectRecovery(selectedReceipt);
  view.blocked(/근거 파일을 선택/);
  view.recoveryPin.value = digest(marker);
  await view.openJoin(raw,digest('different join'));
  assert.equal(reads,0);
  await view.verifyRecovery();
  view.blocked(/파일 지문이 일치하지/);
  assert.equal(reads,0);
  view.restart.click();
  await view.openJoin(raw,digest('different join'));
  view.blocked(/파일 지문이 일치하지/);
  await view.openJoin(raw);
  assert.equal(view.data.recovery,undefined);
  await view.verifyRecovery();
  assert.match(view.status.textContent,/대조할 복구 기록을 선택/);
  assert.equal(view.data.recovery,undefined);
  assert.equal(view.download.disabled,false);
  view.selectRecovery(selectedReceipt);
  view.blocked(/별도로 받은/);
  view.recoveryPin.value = 'invalid';
  view.recoveryPin.input();
  await view.recoveryPin.keydown({key:'Enter',isComposing:false});
  view.blocked(/별도로 받은/);
  assert.equal(reads,0);
  view.recoveryPin.value = digest(marker);
  view.recoveryPin.input();
  view.blocked(/복구 지문 대조를 누르세요/);
  await view.verify();
  await view.pin.keydown({key:'Enter',isComposing:false});
  view.blocked(/복구 지문 대조를 누르세요/);
  assert.equal(reads,0);
  await view.verifyRecovery();
  assert.equal(reads,1);
  assert.equal(textReads,0);
  const proof = {collectionSha256:receipt.collectionSha256,storeSha256:receipt.storeSha256,
    receiptSha256:digest(marker)};
  assert.deepEqual(view.data.recovery,proof);
  assert.deepEqual(view.data.rows.map(row => row.trace),traces);
  assert.match(view.data.rows[0].lines.join(' '),/배포 미확인.*자산 미확인.*사건 미확인/);
  view.download.click();
  assert.equal(view.saved.length,1);
  assert.equal(view.saved[0].fileSha256,digest(raw));

  view.recoveryPin.value = digest('different receipt');
  view.recoveryPin.input();
  await view.recoveryPin.keydown({key:'Enter',isComposing:false});
  view.blocked(/복구 기록 지문이 일치하지/);
  assert.equal(view.recoveryFile.value,'');
  view.recoveryPin.value = '';
  view.recoveryPin.input();
  view.recoveryFile.click();
  view.recoveryFile.cancel();
  await view.verify();
  view.blocked(/대조할 복구 기록을 선택/);
  view.recoveryPin.value = proof.receiptSha256;
  view.recoveryPin.input();
  await view.recoveryPin.keydown({key:'Enter',isComposing:false});
  view.blocked(/대조할 복구 기록을 선택/);
  assert.equal(reads,2);
  view.recoveryFile.click();
  view.selectRecovery(new Blob([marker]));
  view.blocked(/복구 지문 대조를 누르세요/);
  await view.verifyRecovery();
  assert.deepEqual(view.data.recovery,proof);

  const verification = JSON.stringify(view.saved[0]); // downloadRecord writes these bytes to verification.json.
  assert.equal(view.saved[0].schema,'jjamtong.verification.v1');
  assert.notEqual(verification,encode(view.saved[0]));
  const future = {schema:'future.recovery.v2',records:[{name:'복구'}, {name:'{"schema": "quoted"}'}]};
  const replacement = '{"schema":"\uFFFD"}';
  const damaged = /복구 기록이 손상/;
  const unsupported = /지원하지 않는 복구 기록/;
  for (const [candidate,notice] of [
    [encode({...receipt,collectionSha256:digest('other collection')}),/다른 복구 기록.*수집본 지문/],
    [encode({...receipt,storeSha256:digest('other store')}),/다른 복구 기록.*저장본 지문/],
    ['{',damaged],
    [marker.replace('{','{"schema":"duplicate",'),damaged],
    [marker.replace('"storeSha256"','"\\u0073chema":"future.recovery.v2","storeSha256"'),damaged],
    ['{"schema":"future.recovery.v2","records":[{"name":0,"\\u006eame":1}]}',damaged],
    ['\uFEFF'+marker,damaged],
    [JSON.stringify({schema:receiptSchema,...receipt}),damaged],
    [encode({...receipt,storeSha256:undefined}),damaged],
    [encode({...receipt,collectionSha256:receipt.collectionSha256.slice(1)}),damaged],
    [verification,unsupported],
    [JSON.stringify({collectionSha256:receipt.collectionSha256,storeSha256:receipt.storeSha256}),unsupported],
    [JSON.stringify([receipt]),unsupported],
    [encode({...receipt,schema:'future.recovery.v2'}),unsupported],
    [JSON.stringify(future,null,2),unsupported],
    [replacement,unsupported],
    ['',/비어 있지 않은/],
    [' '.repeat(4097),/4 KiB 이하/]
  ]) {
    await view.openRecovery(candidate);
    view.blocked(notice);
    await view.openRecovery(marker);
    assert.deepEqual(view.data.recovery,proof);
  }
  // A truncated UTF-8 sequence can decode to a replacement character of the same byte length.
  const invalidUtf8 = Buffer.concat([Buffer.from('{"schema":"'),Buffer.from([0xf0,0x9f,0x92]),Buffer.from('"}')]);
  assert.equal(invalidUtf8.length,Buffer.byteLength(replacement));
  await view.openRecovery(invalidUtf8);
  view.blocked(damaged);
  await view.openRecovery(invalidUtf8,digest(replacement));
  view.blocked(/복구 기록 지문이 일치하지/);
  view.recoveryPin.value = digest(marker);
  view.recoveryPin.input();
  view.selectRecovery({size:marker.length,arrayBuffer:() => new Blob([marker+' ']).arrayBuffer()});
  await view.verifyRecovery();
  view.blocked(damaged);
  await view.openRecovery(marker);
  assert.deepEqual(view.data.recovery,proof);

  for (const {name,notice} of [
    {name:'NotAllowedError',notice:/브라우저의 파일 읽기 권한/},
    {name:'NotFoundError',notice:/복구 기록을 읽지 못했습니다/}
  ]) {
    view.recoveryFile.click();
    view.blocked(/대조할 복구 기록을 선택/);
    view.selectRecovery({size:marker.length,async arrayBuffer(){throw new DOMException('unavailable',name);}});
    view.blocked(/복구 지문 대조를 누르세요/);
    await view.verifyRecovery();
    view.blocked(notice);
    assert.equal(view.recoveryFile.value,'');
    view.recoveryPin.value = '';
    view.recoveryPin.input();
    view.recoveryFile.click();
    view.recoveryFile.cancel();
    await view.verify();
    view.blocked(/대조할 복구 기록을 선택/);
    view.recoveryPin.value = proof.receiptSha256;
    view.recoveryPin.input();
    await view.recoveryPin.keydown({key:'Enter',isComposing:false});
    view.blocked(/대조할 복구 기록을 선택/);
    view.recoveryFile.click();
    view.selectRecovery(new Blob([marker]));
    await view.verifyRecovery();
    assert.deepEqual(view.data.recovery,proof);
  }

  let begin;
  /** @type {(bytes: ArrayBuffer) => void} */
  let finish;
  const started = new Promise(resolve => {begin=resolve;});
  view.selectRecovery({size:marker.length,arrayBuffer(){
    return new Promise(resolve => {finish=resolve; begin();});
  }});
  const pending = view.verifyRecovery();
  await Promise.race([started,pending.then(() => assert.fail('Expected a pending file read'))]);
  view.recoveryFile.click();
  view.blocked(/대조할 복구 기록을 선택/);
  finish(await file.arrayBuffer());
  await pending;
  view.blocked(/대조할 복구 기록을 선택/);
  await view.recoveryFile.cancel();
  view.blocked(/복구 기록을 선택/);
  view.selectRecovery(new Blob([marker]));
  await view.verifyRecovery();
  assert.deepEqual(view.data.recovery,proof);

  let beginDenied;
  /** @type {(error: DOMException) => void} */
  let rejectRead;
  const startedDenied = new Promise(resolve => {beginDenied=resolve;});
  view.selectRecovery({size:marker.length,arrayBuffer(){
    return new Promise((_,reject) => {rejectRead=reject; beginDenied();});
  }});
  const lateDenial = view.verifyRecovery();
  await Promise.race([startedDenied,lateDenial.then(() => assert.fail('Expected a pending denied read'))]);
  view.recoveryFile.click();
  view.selectRecovery(new Blob([marker]));
  await view.verifyRecovery();
  rejectRead(new DOMException('unavailable','NotAllowedError'));
  await lateDenial;
  assert.equal(view.recoveryFile.value,'selected');
  assert.deepEqual(view.data.recovery,proof);

  // A different build can reuse the request identities, but it needs its own completion record.
  const next = example('matched',{build:'next build'});
  assert.deepEqual(next.traces,traces);
  await view.openJoin(next.raw);
  view.blocked(/복구 지문 대조를 누르세요/);
  await view.verifyRecovery();
  view.blocked(/다른 복구 기록.*수집본·저장본 지문/);
  await view.openRecovery(encode(next.receipt));
  assert.equal(view.data.stored.buildSha256,digest('next build'));

  // Even an independently hashed join cannot claim an older store fingerprint for a new build.
  const forged = JSON.parse(next.raw);
  forged.previous = receipt.storeSha256;
  await view.openJoin(encode(forged));
  await view.verifyRecovery();
  view.blocked(/파일을 읽지 못했습니다/);
  const unreadableJoin = {size:raw.length,async arrayBuffer(){
    throw new DOMException('unavailable','NotAllowedError');
  }};
  await view.selectJoin(unreadableJoin,digest(raw));
  await view.verifyRecovery();
  view.blocked(/^파일을 읽을 수 없습니다/);
  await view.openJoin(raw);
  await view.verifyRecovery();
  view.blocked(/다른 복구 기록/);
  await view.openRecovery(marker);
  assert.deepEqual(view.data.recovery,proof);

  for (const {other,notice} of [
    {other:example('partial'),notice:/부분 수집/},
    {other:example('partial',{empty:true}),notice:/부분 수집/},
    {other:example('unresolved'),notice:/연결할 요청이 없습니다/},
    {other:example('mismatch'),notice:/빌드 불일치/}
  ]) {
    await view.openJoin(other.raw);
    await view.verifyRecovery();
    view.blocked(/다른 복구 기록/);
    await view.openRecovery(encode(other.receipt));
    view.blocked(notice);
  }
  const synthetic = example('matched',{origin:'synthetic'});
  await view.openJoin(synthetic.raw);
  await view.openRecovery(encode(synthetic.receipt));
  assert.equal(view.data.origin,'synthetic');
  assert.match(view.data.rows[0].lines.join(' '),/사건 조회 권한 제한/);
  view.restart.click();
  view.blocked(/근거 파일을 선택/);
  assert.equal(view.recoveryPin.value,'');

  const {stored:collection,relations,origin} = JSON.parse(raw).evidence;
  const refresh = {collection,comparison:'unknown',missing:['deployment','beforeAfterSamples'],
    previousBuildSha256:collection.buildSha256,previousCount:traces.length,currentCount:traces.length,
    status:'reused',delta:{added:[],changed:[],removed:[]}};
  const ordered = [...traces].sort((a,b) => a.traceSha256 < b.traceSha256 ? -1 : 1);
  const history = {analysisSha256:digest('analysis'),refresh,
    sampleSha256:digest(encode([collection.buildSha256,ordered]))};
  const improve = (previous,evidence) => encode(wrap('improve',previous,evidence));
  const refreshSha256 = digest(improve(history.analysisSha256,refresh));
  await view.openJoin(improve(digest(improve(refreshSha256,history)),{origin,relations,refreshSha256,history}));
  assert.match(view.data.update,/기존 요청 재사용/);
  view.recoveryPin.value = digest(marker);
  view.selectRecovery({size:marker.length,arrayBuffer(){assert.fail('Read with a non-join file');}});
  await view.verifyRecovery();
  view.blocked(/연결 단계\(join\)의 파일과 대조/);
  view.restart.click();
  await view.openJoin(raw);
  assert.equal(view.data.recovery,undefined);
}

async function existingInvestigationsAfterRecovery() {
  const first = example();
  const second = example('partial');
  const marker = encode(first.receipt);
  const view = screen();
  await view.openJoin(first.raw);
  await view.openRecovery(marker);
  assert.ok(view.data.recovery);

  const trace = first.traces[1].traceSha256;
  const [firstInput,secondInput] = await Promise.all([first,second].map(({raw}) => readFlow(new Blob([raw]),digest(raw))));
  const pair = compareJoinFiles(firstInput,secondInput);
  const handoff = JSON.stringify(await pairRecord(pair,trace));
  await view.selectPair(second.raw);
  await view.selectHandoff(handoff);
  await view.verifyRecovery();
  view.blocked(/복구 기록은 연결 파일 한 개와 대조/);
  view.restart.click();
  view.blocked(/근거 파일을 선택/);
  assert.equal(view.pairPin.value,'');
  assert.equal(view.recoveryPin.value,'');
  assert.equal(view.recoveryFile.value,'');

  // A valid handoff was created for the original order. After reset, the regular chooser
  // must verify both selected files and reach the handoff reader, which rejects the reverse order.
  await view.openJoin(second.raw);
  assert.equal(view.data.stored.status,'partial');
  assert.equal(view.data.recovery,undefined);
  await view.verifyRecovery();
  await view.selectPair(first.raw,digest(second.raw));
  view.blocked(/파일 지문이 일치하지/);
  await view.selectHandoff(handoff);
  await view.selectPair(first.raw);
  view.blocked(/비교 기록과 파일이 다릅니다/);

  view.restart.click();
  await view.openJoin(first.raw);
  await view.openRecovery(marker);
  view.restart.click();
  await view.openJoin(first.raw);
  view.recoveryPin.value = digest('unselected receipt');
  view.recoveryPin.input();
  await view.verifyRecovery();
  view.recoveryFile.click();
  view.recoveryFile.cancel();
  const verification = {schema:'jjamtong.verification.v1',fileSha256:digest(first.raw),
    verification:'verified',coverage:'full'};
  await view.selectVerification({...verification,coverage:'partial'});
  view.blocked(/자료 범위 불일치/);
  await view.selectVerification(verification);
  assert.equal(view.data.recovery,undefined);
  assert.deepEqual(view.data.rows.map(row => row.trace),first.traces);
  assert.match(view.status.textContent,/참고 기록과 파일 지문 및 자료 범위 일치/);
  assert.equal(view.download.disabled,false);
  view.download.click();
  assert.deepEqual(view.saved,[verification]);
}

function readBounded(path, optional = false) {
  try {
    const stat = statSync(path);
    assert.ok(stat.isFile() && stat.size <= 512*1024);
    return readFileSync(path);
  } catch (error) {
    if (optional && error.code === 'ENOENT') return undefined;
    throw error;
  }
}

async function inspectEvidence(raw, readCompanion) {
  const doc = JSON.parse(raw);
  const view = screen();
  if (doc.schema === schema && doc.stage === 'join') {
    await view.openJoin(raw);
    assert.ok(view.data?.joinPins);
    const {rows,origin,stored} = view.data;
    return {input:'join',joinSource:'input-file',join:'parsed',requests:rows.length,origin,coverage:stored.status,
      recovery:'independent-receipt-pin-absent'};
  }
  await assert.rejects(() => readFlow(new Blob([raw]),digest(raw)), /지원하지 않는 형식/);
  const proof = {input:'unsupported-container',joinSource:'absent',join:'absent',recovery:'join-absent'};
  const joinFile = readCompanion('join.json');
  const embedded = doc.evidence?.join;
  const joinBytes = joinFile ?? (embedded && encode(embedded));
  if (!joinBytes) return proof;
  const independentJoinPin = doc.evidence?.review?.joinSha256;
  await view.openJoin(joinBytes,independentJoinPin);
  assert.ok(view.data?.joinPins,'The selected join must pass the investigation reader');
  const {joinPins,rows,origin,stored} = view.data;
  Object.assign(proof,{joinSource:joinFile ? 'companion-file' : 'embedded-object',
    join:independentJoinPin ? (joinFile ? 'fingerprint-matched' : 'embedded-fingerprint-matched') : 'parsed',
    requests:rows.length,origin,coverage:stored.status});
  if (!joinFile || !independentJoinPin) {
    proof.recovery = joinFile ? 'independent-join-pin-absent' : 'join-file-absent';
    return proof;
  }
  if (rows.length) {
    await ordinaryInvestigationBeforeRecovery(view,joinFile,independentJoinPin);
    proof.initialPickerCancellation = 'ordinary-verification-and-download-available';
    proof.missingReceiptAttempt = 'ordinary-verification-and-download-available';
  }

  const receipt = readCompanion('receipt');
  // Use the separately retained completion metadata as the expected digest. The reader hashes the selected bytes.
  const references = new Set(Object.values(doc.evidence?.parallel ?? {}).filter(ref => ref?.status === 'complete' &&
    ref.collectionSha256 === joinPins.collectionSha256 && ref.storeSha256 === joinPins.storeSha256 &&
    typeof ref.receiptSha256 === 'string' && /^[0-9a-f]{64}$/.test(ref.receiptSha256)).map(ref => ref.receiptSha256));
  if (!receipt || references.size !== 1) {
    proof.recovery = !receipt ? 'receipt-absent' :
      references.size ? 'independent-receipt-pin-ambiguous' : 'independent-receipt-pin-absent';
    return proof;
  }
  const [receiptPin] = references;
  await view.openRecovery(receipt,receiptPin);
  const recovery = {...joinPins,receiptSha256:receiptPin};
  assert.deepEqual(view.data?.recovery,recovery);
  assert.deepEqual(view.data.rows,rows);

  assert.notEqual(receiptPin,independentJoinPin);
  // Keep the completion digest fixed when the selected bytes change without changing the JSON values.
  const alteredReceipt = Buffer.concat([receipt,Buffer.from('\n')]);
  for (const {bytes,expected} of [
    {bytes:alteredReceipt,expected:receiptPin},
    {bytes:receipt,expected:independentJoinPin}
  ]) {
    await view.openRecovery(bytes,expected);
    view.blocked(/복구 기록 지문이 일치하지/);
    assert.equal(view.recoveryPin.value,expected);
    assert.equal(view.recoveryFile.value,'');
    if (expected !== receiptPin) {
      view.recoveryPin.value = receiptPin;
      view.recoveryPin.input();
    }
    await view.recoveryPin.keydown({key:'Enter',isComposing:false});
    view.blocked(/대조할 복구 기록을 선택/);
    view.recoveryFile.click();
    view.selectRecovery(new Blob([receipt]));
    view.blocked(/복구 지문 대조를 누르세요/);
    await view.verifyRecovery();
    assert.deepEqual(view.data?.recovery,recovery);
    assert.deepEqual(view.data.rows,rows);
    assert.equal(view.download.disabled,false);
  }

  let reads = 0;
  let fallbackReads = 0;
  function chooseReceipt() {
    const file = new Blob([receipt]);
    return {
      size:file.size,
      async arrayBuffer() {
        if (++reads === 1) throw new DOMException('unavailable','NotAllowedError');
        return file.arrayBuffer();
      },
      text() {
        fallbackReads++;
        return file.text();
      }
    };
  }
  view.recoveryFile.click();
  view.selectRecovery(chooseReceipt());
  assert.equal(reads,0);
  view.blocked(/복구 지문 대조를 누르세요/);
  await view.verifyRecovery();
  view.blocked(/브라우저의 파일 읽기 권한/);
  assert.equal(fallbackReads,0);
  assert.equal(view.recoveryFile.value,'');
  assert.equal(view.recoveryPin.value,receiptPin);
  await view.recoveryPin.keydown({key:'Enter',isComposing:false});
  view.blocked(/대조할 복구 기록을 선택/);
  assert.equal(reads,1);
  view.recoveryFile.click();
  view.blocked(/대조할 복구 기록을 선택/);
  // A fresh selection supplies a new readable object for the same receipt bytes.
  view.selectRecovery(chooseReceipt());
  assert.equal(reads,1);
  view.blocked(/복구 지문 대조를 누르세요/);
  await view.verifyRecovery();
  assert.equal(reads,2);
  assert.equal(fallbackReads,0);
  assert.deepEqual(view.data?.recovery,recovery);
  assert.deepEqual(view.data.rows,rows);
  assert.equal(view.download.disabled,false);

  proof.recovery = 'both-references-matched';
  proof.receiptPinSource = 'completion-record';
  proof.changedReceiptBytes = 'reselected-with-same-completion-pin';
  proof.wrongReceiptPin = 'reselected-after-rejection';
  proof.deniedReceiptRead = 'reselected-after-injected-denial';
  for (const [name,key] of [['collection','collectionSha256'],['store','storeSha256']]) {
    const bytes = readCompanion(name);
    if (bytes) assert.ok(digest(bytes) === view.data.recovery[key]);
    proof[name+'Bytes'] = bytes ? 'matched' : 'absent';
  }
  return proof;
}

async function syntheticProvenanceCases() {
  const {raw,receipt,collection,store} = example('matched',{origin:'synthetic'});
  const marker = encode(receipt);
  const container = record => encode(wrap('example-completion',digest('other stage'),record));
  const evidence = {join:JSON.parse(raw), review:{joinSha256:digest(raw)},
    parallel:{completion:{...receipt,status:'complete',receiptSha256:digest(marker)}}};
  const companions = new Map([['receipt',Buffer.from(marker)],['collection',Buffer.from(collection)],
    ['store',Buffer.from(store)]]);
  const readCompanion = name => companions.get(name);

  const absent = await inspectEvidence(container({}),readCompanion);
  assert.equal(absent.join,'absent');
  assert.equal(absent.recovery,'join-absent');
  const embedded = await inspectEvidence(container(evidence),readCompanion);
  assert.equal(embedded.input,'unsupported-container');
  assert.equal(embedded.joinSource,'embedded-object');
  assert.equal(embedded.join,'embedded-fingerprint-matched');
  assert.equal(embedded.recovery,'join-file-absent');
  assert.equal(embedded.receiptPinSource,undefined);
  assert.equal(embedded.wrongReceiptPin,undefined);
  assert.equal(embedded.collectionBytes,undefined);
  assert.equal(embedded.storeBytes,undefined);

  companions.set('join.json',Buffer.from(example().raw));
  await assert.rejects(() => inspectEvidence(container(evidence),readCompanion), /selected join must pass/);
  companions.set('join.json',Buffer.from(raw));
  const unpinned = await inspectEvidence(container({...evidence,review:{}}),readCompanion);
  assert.equal(unpinned.join,'parsed');
  assert.equal(unpinned.recovery,'independent-join-pin-absent');
  const checked = await inspectEvidence(container(evidence),readCompanion);
  assert.equal(checked.joinSource,'companion-file');
  assert.equal(checked.join,'fingerprint-matched');
  assert.equal(checked.recovery,'both-references-matched');
  assert.equal(checked.receiptPinSource,'completion-record');
  assert.equal(checked.origin,'synthetic');
  assert.equal(checked.missingReceiptAttempt,'ordinary-verification-and-download-available');
  assert.equal(checked.changedReceiptBytes,'reselected-with-same-completion-pin');
  assert.equal(checked.wrongReceiptPin,'reselected-after-rejection');
  assert.equal(checked.deniedReceiptRead,'reselected-after-injected-denial');
  assert.equal(checked.collectionBytes,'matched');
  assert.equal(checked.storeBytes,'matched');
  const companionOnly = await inspectEvidence(container({...evidence,join:undefined}),readCompanion);
  assert.deepEqual(companionOnly,checked);

  companions.delete('collection');
  companions.delete('store');
  const missingSources = await inspectEvidence(container(evidence),readCompanion);
  assert.equal(missingSources.recovery,'both-references-matched');
  assert.equal(missingSources.collectionBytes,'absent');
  assert.equal(missingSources.storeBytes,'absent');
  const noCompletion = await inspectEvidence(container({...evidence,parallel:{}}),readCompanion);
  assert.equal(noCompletion.recovery,'independent-receipt-pin-absent');
  const malformedPin = {...evidence.parallel.completion,receiptSha256:'invalid'};
  const invalidCompletion = await inspectEvidence(container({...evidence,parallel:{completion:malformedPin}}),readCompanion);
  assert.equal(invalidCompletion.recovery,'independent-receipt-pin-absent');
  const otherCompletion = {...evidence.parallel.completion,receiptSha256:digest('other completion')};
  const ambiguous = await inspectEvidence(container({...evidence,parallel:{...evidence.parallel,otherCompletion}}),readCompanion);
  assert.equal(ambiguous.recovery,'independent-receipt-pin-ambiguous');
  companions.delete('receipt');
  const missingReceipt = await inspectEvidence(container(evidence),readCompanion);
  assert.equal(missingReceipt.recovery,'receipt-absent');
}

async function main() {
  await syntheticCases();
  await existingInvestigationsAfterRecovery();
  await syntheticProvenanceCases();
  if (process.env.FLOW_PROOF_INPUT === undefined) return;
  let proof;
  try {
    const path = process.env.FLOW_PROOF_INPUT;
    const companions = path.endsWith('.flow.json') ? path.slice(0,-10)+'.private' : dirname(path);
    proof = await inspectEvidence(readBounded(path),name => readBounded(join(companions,name),true));
  } catch {
    throw new Error('Private evidence did not satisfy the expected recovery investigation checks.');
  }
  await new Promise(resolve => process.stdout.write('FLOW_PROOF '+JSON.stringify(proof)+'\n',resolve));
}
main().catch(error => {console.error(error); process.exitCode=1;});
