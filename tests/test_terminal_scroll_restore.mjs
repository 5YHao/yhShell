// Run: node tests/test_terminal_scroll_restore.mjs
import fs from 'node:fs';
import assert from 'node:assert/strict';
import puppeteer from 'puppeteer-core';

const browser = await puppeteer.launch({
  executablePath: process.env.YHS_EDGE || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  headless: true,
  args: ['--allow-file-access-from-files'],
});
try {
  const page = await browser.newPage();
  await page.evaluateOnNewDocument(fs.readFileSync(new URL('mock_bridge.js', import.meta.url), 'utf8'));
  await page.goto(new URL('../web/index.html', import.meta.url).href);
  await page.waitForFunction(() => window.__yhState?.booted);
  await page.click('#side-nav [data-view="hosts"]');
  await page.click('#host-cards .host-card [data-act="connect"]');
  await page.waitForFunction(() => [...window.__yhState.sessions.values()].some(s => s.status === 'connected'));

  const fill = () => page.evaluate(async () => {
    const session = [...window.__yhState.sessions.values()][0];
    window.__termSession = session;
    await new Promise((resolve) => session.term.write('row-line\r\n'.repeat(300), resolve));
    session.term.scrollToBottom();
    await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    const buffer = session.term.buffer.active;
    return { viewportY: buffer.viewportY, baseY: buffer.baseY };
  });
  const state = () => page.evaluate(() => {
    const buffer = window.__termSession.term.buffer.active;
    return { viewportY: buffer.viewportY, baseY: buffer.baseY };
  });
  const settle = async () => {
    await page.evaluate(() => new Promise((resolve) => setTimeout(() => requestAnimationFrame(resolve), 140)));
  };
  // Minimize/restore: blur captures the viewport intent, then the browser
  // corrupts the scroll position while hidden, and focus must restore it.
  const simulateRestore = async (corrupt) => {
    await page.evaluate((mode) => {
      window.dispatchEvent(new Event('blur'));
      const term = window.__termSession.term;
      if (mode === 'top') term.scrollToTop();
      window.dispatchEvent(new Event('focus'));
    }, corrupt);
    await settle();
  };

  const initial = await fill();
  assert.ok(initial.baseY > 100, 'scrollback exists');
  assert.equal(initial.viewportY, initial.baseY);

  // At bottom before minimize -> bottom after restore.
  await simulateRestore('top');
  let after = await state();
  assert.equal(after.viewportY, after.baseY, 'restores bottom when terminal was following output');

  // Scrolled up before minimize -> same line after restore.
  await page.evaluate(() => window.__termSession.term.scrollToLine(40));
  await page.waitForFunction(() => window.__termSession.term.buffer.active.viewportY === 40);
  await simulateRestore('top');
  after = await state();
  assert.equal(after.viewportY, 40, 'keeps scrollback position when terminal was scrolled up');

  // Returning without corruption keeps following new output at the bottom.
  await page.evaluate(() => window.__termSession.term.scrollToBottom());
  await simulateRestore('none');
  await page.evaluate(async () => {
    await new Promise((resolve) => window.__termSession.term.write('new-line\r\n'.repeat(20), resolve));
    await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
  after = await state();
  assert.equal(after.viewportY, after.baseY, 'continues following output after restore');
  console.log('PASS: terminal scroll position restores after minimize/focus without jumping to top');
} finally {
  await browser.close();
}
