'use strict';
const assert = require('node:assert/strict');
const {serviceDestinations} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = c => c.repeat(64);
const peer = {deploymentSha256:hash('1'),buildIdentitySha256:hash('2'),assetKind:'observed'};
const owner = {selectedPeer:peer,selectedCall:{assetSha256:hash('6')},generationSha256:hash('3'),knownAt:12,
  selectedEvent:{referenceSha256:hash('4')},selectedPeerFailure:{referenceSha256:hash('5')}};
const old = {...peer,generationSha256:hash('3'),assetSha256:hash('6')};
const current = {...old,linkKnownAt:12,assetKnownAt:10,validFrom:12,validUntil:15,
  assetSourceSha256:hash('7'),linkSourceSha256:hash('8'),workloadSha256:hash('9')};
const moved = {...current,assetSha256:hash('a'),deploymentSha256:hash('b')};
const view = (change,rows,patch={}) => serviceDestinations(owner,{origin:'synthetic',status:'complete',
  change,atFailure:old,atInvestigation:rows,serviceTeam:'unknown',knownAt:12,selectedEvent:owner.selectedEvent,
  selectedPeerFailure:owner.selectedPeerFailure,...patch});
assert.match(view('retained',[current]).choices[0].title,/유지/);
assert.match(view('replaced',[{...current,generationSha256:hash('a')}]).choices[0].title,/교체/);
const result = view('concurrent',[current,moved]);
assert.match(result.title,/동시 배포/);
assert.match(result.choices[1].title,/이동/);
for (const field of ['assetSha256','generationSha256','deploymentSha256','buildIdentitySha256','linkSourceSha256','assetSourceSha256'])
  assert.ok(result.choices[1].lines.join(' ').includes(moved[field]));
for (const patch of [{status:'restricted'},{selectedEvent:{}},{selectedPeerFailure:{}},{knownAt:11},
  {atFailure:{...old,assetSha256:hash('a')}},{atFailure:{...old,generationSha256:hash('d')}},{change:'moved'}])
  assert.throws(()=>view('retained',[current],patch));
for (const patch of [{validUntil:12},{assetKnownAt:13},{linkSourceSha256:'bad'},{buildIdentitySha256:hash('c')},{extra:1}])
  assert.throws(()=>view('retained',[{...current,...patch}]));
assert.throws(()=>view('concurrent',[current,{...moved,assetSha256:current.assetSha256,generationSha256:hash('d')}]));
for (const [status,reason,text] of [['partial','service_history_gap','누락'],['partial','late_service_history','지연'],
  ['conflict','conflicting_service_history','상충']])
  assert.ok(serviceDestinations(owner,{origin:'synthetic',status,reason}).notice.includes(text));
