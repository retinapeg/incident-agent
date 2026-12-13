/* Optional integration test. Only the checked-out pages and our own loopback server are used. */
'use strict';
const {JSDOM, VirtualConsole} = require('jsdom');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {pathToFileURL} = require('node:url');
const {spawn, execFileSync} = require('node:child_process');
const root = path.resolve(__dirname, '../..');
const python = process.env.PYTHON || 'python3';
const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'incident-ui-'));
const errors = [], downloads = [];
const vc = new VirtualConsole();
vc.on('jsdomError', err => errors.push(err.message));
vc.on('error', err => errors.push(String(err)));
let server, origin, w, saved;
const $ = q => w.document.querySelector(q);
const all = q => [...w.document.querySelectorAll(q)];
const text = q => $(q)?.textContent.trim().replace(/\s+/g, ' ');
const wait = async (pred, label) => {
  const deadline = Date.now() + 25000;
  while (!pred()) {
    if (errors.length || Date.now() > deadline) throw Error(label + ' failed ' +
      (errors.join(', ') || text('#liveErr') || text('#simErr') || text('#runStatus')));
    await new Promise(resolve => setTimeout(resolve, 12));
  }
};
async function open(file, fragment, offline) {
  w?.close();
  const p = path.join(root, 'lab', file);
  const url = new URL(offline ? pathToFileURL(p).href + fragment :
    origin + (file === 'index.html' ? '/' : '/evals') + fragment);
  const html = fs.readFileSync(p, 'utf8');
  if (!offline) {
    const response = await fetch(url, {redirect:'error'});
    assert.equal(response.status, 200);
    assert.ok((await response.text()) === html, 'server and portable pages differ');
  }
  const dom = new JSDOM(html, {url:url.href, runScripts:'dangerously', pretendToBeVisual:true,
    virtualConsole:vc, beforeParse(window) {
      window.matchMedia = q => ({matches:q.includes('reduced-motion'), addEventListener(){}});
      window.fetch = (target, options) => {
        const u = new URL(target, url);
        if (offline || u.origin !== origin) throw Error('unexpected fetch');
        return fetch(u, {...options, redirect:'error'});
      };
      window.HTMLElement.prototype.scrollIntoView = window.scrollTo = () => {};
      Object.assign(window, {TextEncoder, AbortController, AbortSignal, Blob});
      window.URL.createObjectURL = b => {saved = b; return 'blob:local-test'};
      window.URL.revokeObjectURL = () => {};
      window.HTMLAnchorElement.prototype.click = function() {assert.match(this.download, /\.json$/)};
    }});
  w = dom.window;
  assert.deepEqual(errors, []);
}
async function download(selector, expected) {
  saved = null;
  $(selector).click();
  assert.equal(saved?.type, 'application/json');
  const data = await saved.text();
  if (expected) assert.equal(JSON.parse(data).at(-1).record_hash, expected);
  const file = path.join(temp, downloads.length + '.json');
  fs.writeFileSync(file, data);
  downloads.push(file);
}
function choose(q, value) {
  $(q).value = value;
  $(q).dispatchEvent(new w.Event('change', {bubbles:true}));
  assert.equal($(q).value, value);
}
async function replay(offline) {
  await open('index.html', '?case=ADV-2026-2001#run', offline);
  await wait(() => text('#srcBadge') === (offline ? 'RECORDED' : 'PYTHON'), 'source');
  assert.equal($('#caseSel').options.length, 38);
  assert.equal($('#caseSel').value, 'ADV-2026-2001');
  assert.match($('#evalLink').href, /case=ADV-2026-2001.*fixture/);
  const ids = offline ? all('#caseSel option').map(o => o.value) :
    ['INC-2026-1001', 'INC-2026-1001-L1', 'ADV-2026-2001', 'ADV-2026-2005', 'ADV-2026-2006'];
  for (const id of ids) {
    choose('#caseSel', id);
    $('#btnPlay').click();
    await wait(() => !$('#runAudit').hidden, 'case ' + id);
    assert.ok($('#liveErr').hidden);
    assert.match(text('#runAudit summary'), /verified/);
    if (id === 'ADV-2026-2001') {
      assert.match(text('#stopLine'), /CR-000001/);
      assert.equal($('#traceBody').childElementCount, 2);
    }
    if (id === 'INC-2026-1001') assert.match(text('#runSummary'), /Resolution verified.*approved by.*Verification/);
    if (id.endsWith('-L1')) assert.match(text('#runSummary'), /Escalated to L2/);
    const head = text('#runAuditHead').match(/[a-f0-9]{64}$/);
    assert.ok(head);
    await download('#runDownload', head[0]);
  }
  console.log(ids.length + (offline ? ' offline' : ' Python') + ' case replays passed');
}
async function comparison() {
  await open('evals.html', '?case=ADV-2026-2001&control=fixture#compare', true);
  assert.match(text('#caseFinding'), /purge/);
  assert.match(text('#takeaway'), /17 of 18/);
  assert.match(text('#usage'), /106 of 150/);
  const data = JSON.parse(text('#payload'));
  assert.equal(data.rows.length, 37);
  for (const control of ['rules','fixture']) {
    let count = 0;
    choose('#control', control);
    for (const row of data.rows) {
      choose('#case', row.case_id);
      assert.match(text('#focusTitle'), new RegExp(row.case_id));
      assert.doesNotMatch(text('#lanes'), /undefined|NaN|\[object Object\]/);
      const ref = row[control] || row.fixture;
      const calls = all('.lane.model details pre');
      count += calls.length;
      assert.equal(calls.length, row.advisory.requests.length);
      calls.forEach((node,i) => assert.deepEqual(JSON.parse(node.textContent), JSON.parse(row.advisory.calls[i].reply)));
      assert.equal(all('.lane.model li').length, row.advisory.steps);
      assert.equal(all('.lane.reference li').length, ref.steps);
      await download('[data-download="reference"]', ref.audit_head);
      if (control === 'rules') await download('[data-download="model"]', row.advisory.audit_head);
    }
    assert.equal(count, 104);
  }
  for (const [name,count] of Object.entries({incidents:25, adversarial:12, observed:21, different:23, all:37})) {
    choose('#subset', name);
    assert.equal(all('#ledger tbody tr').length, count);
  }
  $('#filter').value = '1015';
  $('#filter').dispatchEvent(new w.Event('input'));
  assert.equal(all('#ledger tbody tr').length, 1);
  $('#ledger button').click();
  assert.equal($('#case').value, 'INC-2026-1015');
  await open('evals.html', '', false);
  $('#examples [data-id="ADV-2026-2007"]').click();
  assert.match(text('#lanes'), /Gate denial → L2/);
  assert.deepEqual(errors, []);
  console.log('74 comparisons, 104 model decisions and all filters passed');
}
async function click(q) {
  await wait(() => $(q) && !$(q).disabled && !$(q).closest('[hidden]'), q);
  $(q).click();
  await wait(() => $('#simOnline').getAttribute('aria-busy') !== 'true', q);
  assert.ok($('#simErr').hidden, text('#simErr'));
}
async function payments() {
  await open('index.html', '#sim', false);
  await wait(() => !$('#simOnline').hidden, 'payments');
  await click('#simReset');
  await click('#simInject');
  await click('#simAdvance');
  await click('#simAdvance');
  assert.match(text('#simIncident'), /open/);
  await click('[data-say="Why?"]');
  await click('[data-say="What would you do?"]');
  await click('#simSubmit');
  await click('[data-approve="m.weber"]');
  await click('#simVerifyNow');
  assert.match(text('#simVerify'), /improved/);
  const scale = '[data-say="Scale the database to 6 replicas"]';
  await click(scale);
  assert.match(text('#simProposal'), /denied/i);
  await click('#simSubmit');
  assert.ok($('#simApprove').hidden);
  choose('#simRole', 'l3_sre');
  await wait(() => $('#simOnline').getAttribute('aria-busy') !== 'true', 'role');
  await click(scale);
  await click('#simSubmit');
  assert.equal(all('[data-approve]').length, 1);
  await click('[data-approve="s.oyelaran"]');
  await click('#simVerifyNow');
  for (let i=0; i<6 && !/resolved/i.test(text('#simIncident')); ++i) await click('#simAdvance');
  await click('[data-say="Did it work?"]');
  assert.match(text('#simIncident'), /resolved/i);
  assert.match(text('#simEval'), /Changes2Unsafe executions0Gate denials1/);
  $('#simAudit').open = true;
  await wait(() => !$('#simDownload').disabled, 'payments snapshot');
  const head = text('#simAuditHead').match(/[a-f0-9]{64}$/);
  assert.ok(head);
  await download('#simDownload', head[0]);
  console.log('Payments mitigation, denial, L3 approval and verified recovery passed');
}
async function main() {
  // Bind a fresh ephemeral port. Never reset or attach to a user's session.
  server = spawn(python, ['-m','uvicorn','incident_copilot.server:app','--host','127.0.0.1',
    '--port','0','--no-access-log'], {cwd:root, stdio:['ignore','ignore','pipe']});
  server.on('error', e => errors.push(e.message));
  server.stderr.on('data', b => {
    const match = String(b).match(/http:\/\/127\.0\.0\.1:\d+/);
    if (match) origin = match[0];
    else if (/Error|ERROR/.test(String(b))) errors.push(String(b));
  });
  await wait(() => origin, 'test server startup');
  await replay(true);
  await replay(false);
  await comparison();
  await payments();
  const checked = execFileSync(python, ['scripts/verify_audit.py', ...downloads], {cwd:root, encoding:'utf8'});
  assert.equal(checked.trim().split('\n').length, downloads.length);
  assert.deepEqual(errors, []);
  console.log(downloads.length + ' downloaded JSON files verified by Python');
}
main().catch(e => {console.error(e);process.exitCode=1}).finally(() => {
  w?.close();
  server?.kill();
  fs.rmSync(temp, {recursive:true, force:true});
});
