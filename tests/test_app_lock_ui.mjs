// Run: node tests/test_app_lock_ui.mjs (uses installed puppeteer-core and Edge).
import fs from 'node:fs';
import assert from 'node:assert/strict';
import puppeteer from 'puppeteer-core';

const root = new URL('../', import.meta.url);
const mock = fs.readFileSync(new URL('mock_bridge.js', import.meta.url), 'utf8');
const browser = await puppeteer.launch({
  executablePath: process.env.YHS_EDGE || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  headless: true,
  args: ['--allow-file-access-from-files'],
});

const installAuth = (configured, password) => {
  const api = window.pywebview.api;
  const original = api.bootstrap;
  let authed = false;
  let saved = configured;
  api.bootstrap = async () => {
    if (!authed) return { ok: true, locked: true, configured: saved, theme: 'light' };
    return original();
  };
  api.setup_password = async (pwd, confirm) => {
    if (saved) return { ok: false, error: '已设置过使用密码，不能重复设置' };
    if (!pwd) return { ok: false, error: '请设置使用密码' };
    if (pwd !== confirm) return { ok: false, error: '两次输入的密码不一致' };
    saved = true;
    password.value = pwd;
    authed = true;
    return { ok: true };
  };
  api.unlock = async (pwd) => {
    if (pwd !== password.value) return { ok: false, error: '密码错误，请重试' };
    authed = true;
    return { ok: true };
  };
};

try {
  // 1. First launch: must set a password before the app becomes usable.
  const first = await browser.newPage();
  await first.evaluateOnNewDocument(mock);
  await first.evaluateOnNewDocument(installAuth, false, { value: '' });
  await first.goto(new URL('web/index.html', root).href);
  await first.waitForSelector('#lock-screen:not(.hidden)');
  assert.equal(await first.$eval('#lock-title', (n) => n.textContent), '设置使用密码');
  assert.equal(await first.$eval('#lock-confirm-field', (n) => n.classList.contains('hidden')), false);
  assert.equal(await first.$eval('#sidebar', (n) => getComputedStyle(n).visibility), 'hidden');
  await first.type('#lock-password', 'abc123');
  await first.type('#lock-confirm', 'abc124');
  await first.click('#lock-submit');
  await first.waitForFunction(() => !document.querySelector('#lock-error').classList.contains('hidden'));
  assert.match(await first.$eval('#lock-error', (n) => n.textContent), /不一致/);
  assert.equal(await first.evaluate(() => window.__yhState.locked), true);
  await first.$eval('#lock-confirm', (n) => { n.value = ''; });
  await first.type('#lock-confirm', 'abc123');
  await first.click('#lock-submit');
  await first.waitForFunction(() => document.querySelector('#lock-screen').classList.contains('hidden'));
  assert.equal(await first.evaluate(() => window.__yhState.locked), false);
  assert.equal(await first.$eval('#sidebar', (n) => getComputedStyle(n).visibility), 'visible');
  assert.equal(await first.evaluate(() => window.__yhState.app.hosts.length > 0), true);
  await first.close();

  // 2. Later launches: must enter the saved password before use.
  const second = await browser.newPage();
  await second.evaluateOnNewDocument(mock);
  await second.evaluateOnNewDocument(installAuth, true, { value: 'abc123' });
  await second.goto(new URL('web/index.html', root).href);
  await second.waitForSelector('#lock-screen:not(.hidden)');
  assert.equal(await second.$eval('#lock-title', (n) => n.textContent), '输入使用密码');
  assert.equal(await second.$eval('#lock-confirm-field', (n) => n.classList.contains('hidden')), true);
  await second.type('#lock-password', 'wrong');
  await second.click('#lock-submit');
  await second.waitForFunction(() => !document.querySelector('#lock-error').classList.contains('hidden'));
  assert.match(await second.$eval('#lock-error', (n) => n.textContent), /密码错误/);
  assert.equal(await second.evaluate(() => window.__yhState.locked), true);
  await second.$eval('#lock-password', (n) => { n.value = ''; });
  await second.type('#lock-password', 'abc123');
  await second.click('#lock-submit');
  await second.waitForFunction(() => document.querySelector('#lock-screen').classList.contains('hidden'));
  assert.equal(await second.evaluate(() => window.__yhState.locked), false);
  assert.deepEqual(await second.evaluate(() => window.__yhErrors), []);
  await second.close();

  console.log('PASS app lock UI: first-run setup, mismatch validation, unlock gate, wrong password, unlocked boot');
} finally {
  await browser.close();
}
