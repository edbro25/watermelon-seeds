// Drive the real UI (served by server.py against the demo home) through a full run in headless
// Chrome, saving screenshots and a log of when each was taken. Usage: node capture.mjs <youtube url>
import { spawn } from 'node:child_process';
import { mkdirSync, writeFileSync, rmSync, readFileSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';

const URL_IN = process.argv[2];
const POST_ONLY = URL_IN === '--post-only';
const OUT = fileURLToPath(new URL('./.work/frames/', import.meta.url));
if (!POST_ONLY) { rmSync(OUT, { recursive: true, force: true }); mkdirSync(OUT, { recursive: true }); }
const PROFILE = fileURLToPath(new URL('./.work/chrome', import.meta.url)); rmSync(PROFILE, { recursive: true, force: true });
const chrome = spawn('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  ['--headless=new', '--remote-debugging-port=9333', `--user-data-dir=${PROFILE}`, '--hide-scrollbars', '--autoplay-policy=no-user-gesture-required',
   '--window-size=1600,1000', 'about:blank'], { stdio: 'ignore' });
let pages;
for (let i = 0; i < 50; i++) { try { pages = await (await fetch('http://127.0.0.1:9333/json/list')).json(); if (pages.length) break; } catch {} await sleep(200); }
const ws = new WebSocket(pages.find((p) => p.type === 'page').webSocketDebuggerUrl);
await new Promise((r) => ws.addEventListener('open', r));
let id = 0; const waiting = new Map();
ws.addEventListener('message', (m) => { const d = JSON.parse(m.data); if (d.id && waiting.has(d.id)) { waiting.get(d.id)(d); waiting.delete(d.id); } });
const cdp = (method, params = {}) => new Promise((r) => { const i = ++id; waiting.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
const js = async (expr) => (await cdp('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true })).result?.result?.value;

await cdp('Emulation.setDeviceMetricsOverride', { width: 1600, height: 1000, deviceScaleFactor: 2, mobile: false });
const POST_LABELS = ['approved-list', 'dialog', 'dialog-instagram', 'dialog-tiktok', 'dialog-youtube', 'dialog-later', 'scheduled-top', 'scheduled', 'scheduled-open'];
const log = POST_ONLY ? JSON.parse(readFileSync(OUT + 'log.json', 'utf8')).filter((x) => !POST_LABELS.includes(x.label)) : [];
const T0 = Date.now() - (POST_ONLY ? (log.at(-1).t + 1) * 1000 : 0); let n = POST_ONLY ? Math.max(...log.map((x) => +x.file.slice(0, 4))) : 0;
async function shot(label) {
  const r = await cdp('Page.captureScreenshot', { format: 'jpeg', quality: 88 });
  const file = `${String(++n).padStart(4, '0')}.jpg`;
  writeFileSync(OUT + file, Buffer.from(r.result.data, 'base64'));
  log.push({ file, label, t: (Date.now() - T0) / 1000 });
  writeFileSync(OUT + 'log.json', JSON.stringify(log, null, 1));
}
const shots = async (label, secs, every = 0.25) => { const end = Date.now() + secs * 1000; while (Date.now() < end) { await shot(label); await sleep(every * 1000); } };
const scrollTo = (sel, off = 120) => js(`(() => { const m = document.querySelector('main'), t = document.querySelector(${JSON.stringify(sel)}); if (t) m.scrollTop = t.getBoundingClientRect().top + m.scrollTop - ${off}; })()`);

await cdp('Page.navigate', { url: 'http://127.0.0.1:8799/' });
await sleep(3500);
if (!POST_ONLY) {
await shots('empty', 1.5);

// paste the link, character by character
await js(`document.getElementById('fUrl').focus()`);
for (let i = 1; i <= URL_IN.length; i += 3) {
  await js(`(() => { const e = document.getElementById('fUrl'); e.value = ${JSON.stringify(URL_IN)}.slice(0, ${i}); })()`);
  await shot('type-url');
}
await js(`(() => { const e = document.getElementById('fUrl'); e.value = ${JSON.stringify(URL_IN)}; e.dispatchEvent(new Event('input', { bubbles: true })); e.dispatchEvent(new Event('change', { bubbles: true })); })()`);
for (let i = 0; i < 120; i++) { await shot('preview'); if (await js(`!document.getElementById('run').disabled`)) break; await sleep(300); }
if (await js(`document.getElementById('run').disabled`)) { console.error('link preview never finished'); process.exit(1); }
await shots('preview', 1.5);
await js(`(() => { const s = document.getElementById('fNiche'); s.value = 'BUSINESS'; s.dispatchEvent(new Event('change', { bubbles: true })); const c = document.getElementById('fCount'); c.value = '4'; c.dispatchEvent(new Event('input', { bubbles: true })); })()`);
await shots('ready', 1.2);

// run it and watch
await js(`document.getElementById('run').click()`);
await sleep(1500);
while (true) {
  await scrollTo('#loop', 30);
  await shot('process');
  const st = await (await fetch('http://127.0.0.1:8799/status')).json();
  if (!st.job) break;
  await sleep(1500);
}
await sleep(3000);
await scrollTo('#loop', 30);
await shots('done', 2);

// review
await scrollTo('#filter', 140); await shots('list', 2);
await js(`document.querySelectorAll('#clips .rowMain')[0].click()`); await sleep(800);
await scrollTo('.clip.row.open', 110);
await js(`(() => { const v = document.querySelector('.clip.row.open video'); if (v) { v.muted = true; v.currentTime = 1; v.play(); } })()`);
await sleep(600);
await shots('play', 7, 0.12);
await js(`document.querySelectorAll('details.qc').forEach((d) => d.open = true)`); await sleep(400);
await shots('qc', 2.5);
await js(`document.querySelector('.clip.row.open .acts .ap')?.click()`); await sleep(1500);
await scrollTo('#filter', 140); await shots('approved1', 1.5);
await js(`(() => { const r = [...document.querySelectorAll('#clips .clip.row')]; const b = r[0]?.querySelector('.q.ap'); b?.click(); })()`); await sleep(1500);
await shots('approved2', 1.5);

}
// schedule the first approved clip on all three platforms
await js(`document.querySelector('#filter [data-f="approved"]').click()`); await sleep(1200);
await scrollTo('#filter', 140); await shots('approved-list', 1.5);
await js(`document.querySelector('#clips .q.post').click()`); await sleep(800);
await shots('dialog', 1);
for (const p of ['instagram', 'tiktok', 'youtube']) {
  await js(`(() => { const i = document.querySelector('#postTargets .tgt[data-platform="${p}"] .head input'); i.checked = true; i.dispatchEvent(new Event('change', { bubbles: true })); })()`);
  await sleep(400); await shots('dialog-' + p, 0.8);
}
await js(`(() => { const l = document.querySelector('input[name=when][value=later]'); l.checked = true; l.dispatchEvent(new Event('change', { bubbles: true })); })()`);
await js(`(() => { const d = new Date(); d.setDate(d.getDate() + 1); d.setHours(19, 0, 0, 0); const e = document.getElementById('postAt'); e.value = new Date(d - d.getTimezoneOffset() * 60e3).toISOString().slice(0, 16); e.dispatchEvent(new Event('input', { bubbles: true })); })()`);
await shots('dialog-later', 1.2);
await js(`document.querySelector('#postForm button[type=submit], #postForm .primary').click()`); await sleep(2000);
await js(`document.querySelector('#filter [data-f="approved"]').click()`); await sleep(1000);
await scrollTo('#loop', 30); await shots('scheduled-top', 1.5);
await scrollTo('#filter', 140); await shots('scheduled', 2);
await js(`document.querySelectorAll('#clips .rowMain')[0].click()`); await sleep(900);
await scrollTo('.clip.row.open', 110); await shots('scheduled-open', 2);
console.log(JSON.stringify({ frames: n, seconds: (Date.now() - T0) / 1000 }));
ws.close(); chrome.kill();
