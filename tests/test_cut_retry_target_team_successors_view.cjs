'use strict';
const assert = require('node:assert/strict');
const {createHash,webcrypto} = require('node:crypto');
globalThis.crypto ??= webcrypto;
const {targetSuccessorLines,recurrenceText} = require('../jjamtong/tools/evidence_web/static/unified.js');
const id = name=>createHash('sha256').update(name).digest('hex');
const recorded = {origin:'recorded',status:'unknown',reason:'missing_scope'};
const reported = (role,side)=>({status:'reported',predecessorSha256:id(role),teamSha256:id(side),
  sourceSha256:id(side+role),knownAt:20,validFrom:10,validUntil:21});
function fixture() {
  const teams = {origin:'synthetic',status:'complete',knownAt:12}, targets = {};
  const page = {origin:'synthetic',status:'complete',investigationAt:20,causation:'unknown',recovery:'unknown'};
  for (const side of ['prior','following']) {
    const request = {requestReferenceSha256:id(side+'request'),observation:'observed'};
    const call = {callReferenceSha256:id(side+'call'),callSourceSha256:id(side+'caller')};
    const access = {accessReferenceSha256:id(side+'access'),accessSourceSha256:id(side+'source')};
    teams[side] = {...request,teams:[{...call,assetOwner:{...access,status:'reported',teamSha256:id('asset')},
      deploymentOwner:{status:'reported',teamSha256:id('deployment')}}]};
    targets[side] = {accesses:[{endedAt:10}]};
    page[side] = {...request,successors:[{...access,...call,deployment:reported('deployment',side),
      asset:side === 'prior' ? {status:'unregistered'} : reported('asset',side)}]};
  }
  page.componentTeamsSha256 = id(recurrenceText(teams));
  return [{actual:{...recorded},converging:page},teams,targets];
}

(async()=>{
  const {lines} = await targetSuccessorLines(...fixture());
  for (const value of ['조사 시점 20초','실측은 조회 범위가 없어','10초 이상 21초 미만','인지 시각 20초',
    '배포 · 당시 담당 팀 '+id('deployment'),'자산 · 당시 담당 팀 '+id('asset'),'배포 · 인수 팀 '+id('prior'),
    '자산 · 이관 미등록 · 기존 팀이 계속 담당하는지는 알 수 없습니다.','이관 출처 '+id('followingasset')])
    assert.ok(lines.some(line=>line.includes(value)),value);
  assert.equal(lines.filter(line=>line.includes('인수 팀이 같습니다')).length,1);
  assert.equal(lines.filter(line=>line.includes('인수 팀 '+id('following'))).length,2);
  const [group,teams,targets] = fixture();
  teams.prior.teams[0].deploymentOwner = {status:'unregistered'};
  group.converging.componentTeamsSha256 = id(recurrenceText(teams));
  group.converging.prior.successors[0].deployment = {status:'unknown'};
  assert.ok((await targetSuccessorLines(group,teams,targets)).lines.includes('배포 · 당시 담당 미등록 · 인수 팀 미확인'));
  for (const [status,reason] of [['restricted'],['partial','transfer_gap'],['partial','late_transfer'],
    ['partial','predecessor_mismatch'],['partial','transfer_scope_mismatch'],['conflict','overlapping_transfers'],
    ['unknown','unverified_component_teams']]) {
    const converging = {origin:'synthetic',status};
    if (reason) converging.reason = reason;
    const result = await targetSuccessorLines({actual:recorded,converging},teams,targets);
    assert.deepEqual(Object.keys(result),['notice']);
    assert.ok(result.notice);
    converging.prior = group.converging.prior;
    await assert.rejects(targetSuccessorLines({actual:recorded,converging},teams,targets),/Invalid flow/);
  }
  for (const change of [
    (p,r,t,g)=>g.actual.status='complete',p=>p.componentTeamsSha256=id('other'),p=>p.investigationAt=11,
    p=>p.prior.requestReferenceSha256=p.following.requestReferenceSha256,p=>p.prior.observation='unobserved',
    p=>p.prior.successors=[],p=>p.prior.successors=p.following.successors,
    ...['callReferenceSha256','callSourceSha256','accessReferenceSha256','accessSourceSha256'].map(k=>(p,r)=>r[k]=id('other')),
    (p,r)=>r.asset.teamSha256=id('stale'),(p,r)=>r.asset.status='unknown',
    (p,r,t)=>t.predecessorSha256=id('asset'),(p,r,t)=>t.teamSha256=t.predecessorSha256,
    (p,r,t)=>t.sourceSha256='bad',(p,r,t)=>t.validFrom=9,(p,r,t)=>t.validFrom=21,
    (p,r,t)=>t.validUntil=20,(p,r,t)=>t.knownAt=21,(p,r,t)=>t.knownAt=0.5
  ]) {
    const args = fixture(), page = args[0].converging, item = page.prior.successors[0];
    change(page,item,item.deployment,args[0]);
    await assert.rejects(targetSuccessorLines(...args),/Invalid flow/,String(change));
  }
})().catch(error=>{ console.error(error); process.exitCode=1; });
