// Run: node tests/test_tab_drag.mjs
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

  for (const index of [0, 1, 2]) {
    await page.click('#side-nav [data-view="hosts"]');
    await page.click(`#host-cards .host-card:nth-child(${index + 1}) [data-act="connect"]`);
  }
  await page.waitForFunction(() => window.__yhState.sessions.size === 3);
  await page.waitForFunction(() => [...window.__yhState.sessions.values()].every(s => s.status === 'connected'));

  const order = () => page.$$eval('#tabs .tab', nodes => nodes.map(n => n.dataset.gid));
  const activeGid = () => page.evaluate(() => window.__yhState.activeTabId);
  const centers = () => page.$$eval('#tabs .tab', nodes => nodes.map(n => {
    const r = n.getBoundingClientRect();
    return { gid: n.dataset.gid, x: r.left + r.width / 2, y: r.top + r.height / 2, width: r.width };
  }));
  const drag = async (fromGid, toX) => {
    const c = await centers();
    const from = c.find(item => item.gid === fromGid);
    await page.mouse.move(from.x, from.y);
    await page.mouse.down();
    await page.mouse.move(from.x + 8, from.y, { steps: 2 });
    await page.mouse.move(toX, from.y, { steps: 8 });
    const dragging = await page.evaluate((gid) => {
      const tab = document.querySelector(`#tabs .tab[data-gid="${gid}"]`);
      const ghost = document.querySelector('.tab-ghost');
      return tab.classList.contains('tab-placeholder') && !!ghost
        && ghost.textContent === tab.textContent;
    }, fromGid);
    await page.mouse.up();
    return dragging;
  };
  const settled = () => page.waitForFunction(() => !document.querySelector('.tab-ghost, .tab-placeholder'));

  assert.deepEqual(await order(), ['s1', 's2', 's3']);
  assert.equal(await activeGid(), 's3');

  // Drag the first tab past the last tab.
  let c = await centers();
  assert.equal(await drag('s1', c[2].x + c[2].width / 2 + 2), true);
  assert.deepEqual(await order(), ['s2', 's3', 's1']);
  await settled();
  assert.equal(await activeGid(), 's3');
  assert.equal(await page.$$eval('#tabs .tab-placeholder, .tab-ghost', nodes => nodes.length), 0);

  // Drag the middle tab to the front.
  c = await centers();
  assert.equal(await drag('s3', c[0].x - c[0].width / 2 + 2), true);
  assert.deepEqual(await order(), ['s3', 's2', 's1']);
  await settled();

  // A plain click (below the drag threshold) still activates the tab.
  c = await centers();
  const s2 = c.find(item => item.gid === 's2');
  await page.mouse.move(s2.x, s2.y);
  await page.mouse.down();
  await page.mouse.move(s2.x + 2, s2.y);
  await page.mouse.up();
  assert.equal(await activeGid(), 's2');

  // Small pointer jitter during a click keeps the original order.
  assert.deepEqual(await order(), ['s3', 's2', 's1']);
  console.log('PASS: terminal tabs drag reorder, drag suppresses click, plain click still activates');
} finally {
  await browser.close();
}
