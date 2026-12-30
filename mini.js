// Shared by both pages. The Python server inlines this file before delivery.
const $ = id => document.getElementById(id);
const q = new URLSearchParams(location.search), C = q.get('c'), T = q.get('t') || '';
const app = () => window.Telegram && window.Telegram.WebApp;
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
let session = '', active = false, connecting = false, readyApp;
function telegramReady() {
  const tg = app();
  if (!tg || readyApp === tg) return;
  readyApp = tg;
  try { tg.ready(); } catch (_) {}
  try { tg.expand(); } catch (_) {}
}
function feedback() {
  try { app().HapticFeedback.notificationOccurred('success'); } catch (_) {}
}
function launchData() {
  // Take the current signed launch first. Never reuse another account's cached session.
  const hash = location.hash.slice(1).replace(/^.*?\?/, '');
  const data = new URLSearchParams(hash).get('tgWebAppData');
  if (data) return data;
  try { return (app() && app().initData) || ''; } catch (_) { return ''; }
}
async function api(path, extra) {
  const read = path === 'info' || path === 'repeat-info';
  const controller = typeof AbortController === 'function' ? new AbortController() : null;
  let timer;
  try {
    const timeout = new Promise((_, reject) => {
      timer = setTimeout(() => {
        if (controller) controller.abort();
        reject(new Error('Timeout'));
      }, read ? 12000 : 30000);
    });
    const request = fetch('/api/' + path, {
      method: 'POST', headers: {'Content-Type':'application/json'},
      signal: controller ? controller.signal : undefined,
      body: JSON.stringify(Object.assign({c:C, t:T, initData:session}, extra))
    }).then(async response => {
      const j = await response.json();
      if (!response.ok || !j.ok) {
        const e = new Error(j.error || 'Could not complete this request.');
        e.status = response.status;
        throw e;
      }
      return j;
    });
    return await Promise.race([request, timeout]);
  } catch (e) {
    if (e.status) throw e;
    throw new Error(read ? 'Connection interrupted. Check your internet and try again.'
                         : 'No confirmation received. Check the bot before trying again.');
  } finally { clearTimeout(timer); }
}
function bootstrap(path, show) {
  async function start() {
    if (connecting || active) return;
    connecting = true;
    $('retry').hidden = true;
    $('help').hidden = true;
    $('statusTitle').textContent = 'Connecting to Telegram…';
    $('status').textContent = 'Checking your session';
    try {
      if (!C) throw new Error('This link is incomplete. Open a new button from the bot.');
      for (let i = 0; i < 30; i++) {
        telegramReady();
        session = launchData();
        if (session) break;
        await pause(100);
      }
      if (!session) throw new Error('Telegram did not send your session. Reopen the latest button in the bot chat.');
      let j;
      try { j = await api(path, {}); }
      catch (e) {
        if (e.status && e.status < 500) throw e;
        await pause(700);
        j = await api(path, {}); // Read-only retry. Never auto-repeat a write.
      }
      show(j);
      active = true;
      $('launch').hidden = true;
      $('content').hidden = false;
    } catch (e) {
      $('statusTitle').textContent = 'Couldn’t open this page';
      $('status').textContent = e.message;
      $('help').hidden = false;
      $('retry').hidden = false;
    } finally { connecting = false; }
  }
  $('retry').onclick = start;
  $('backChat').onclick = () => {
    if (app() && app().close) { try { app().close(); return; } catch (_) {} }
    $('backChat').textContent = 'Tap × above to return to chat';
  };
  const sdk = $('sdk');
  sdk.addEventListener('load', () => { telegramReady(); if (launchData()) start(); });
  window.addEventListener('hashchange', () => {
    const next = launchData();
    if (next && session && next !== session) {
      $('content').hidden = true;
      location.reload();
    } else if (!active) start();
  });
  window.addEventListener('online', start);
  start();
}
