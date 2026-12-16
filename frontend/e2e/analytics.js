// Phase 4 end-to-end: enable analytics with the privacy acknowledgement, draw zones, analyse synthetic recordings,
// then check the overview (people, queue, line counts), detections with the playback deep link, and motion search.
// Usage (stack running, demo data, models fetched): SV_BASE_URL=http://localhost:3000 node e2e/analytics.js [screenshot_dir]
// Uses e2e/analytics_fixture.py (run inside backend/) to add synthetic recordings for the first demo camera.
const { chromium } = require('playwright');
const { execFileSync } = require('child_process');
const path = require('path');
const BACKEND = path.resolve(__dirname, '../../backend');
const fixture = (...args) => execFileSync(path.join(BACKEND, '.venv/bin/python'), [path.resolve(__dirname, 'analytics_fixture.py'), ...args],
  { cwd: BACKEND, env: { ...process.env, PYTHONPATH: '.' } }).toString().trim().split('\n').pop();

(async () => {
  const BASE = process.env.SV_BASE_URL || 'http://localhost:3000';
  const OUT = process.argv[2] || 'e2e-screenshots';
  require('fs').mkdirSync(OUT, { recursive: true });
  const cam = fixture('prepare');
  const b = await chromium.launch();
  const p = await (await b.newContext({ viewport: { width: 1440, height: 1000 } })).newPage();
  const errors = [];
  p.on('pageerror', e => errors.push('PAGEERROR ' + e.message));
  p.on('response', r => { if (r.url().includes('/api/') && r.status() >= 400 && !r.url().includes('/api/media/')) errors.push(`HTTP ${r.status()} ${r.url()}`); });
  const step = async (name) => { await p.waitForTimeout(800); await p.screenshot({ path: `${OUT}/an_${name}.png`, fullPage: true }); console.log('ok', name); };
  const dialog = () => p.locator('[role=dialog]');

  await p.goto(BASE + '/login');
  await p.fill('input[type=email]', 'demo.owner@storevision.local');
  await p.fill('input[type=password]', 'StoreVision-Demo-2026!');
  await p.click('button[type=submit]');
  await p.waitForURL(BASE + '/', { timeout: 15000 });

  // 1. Enable analytics: the acknowledgement checkbox gates the button
  await p.goto(BASE + '/analytics');
  await p.getByRole('tab', { name: 'Cameras & zones' }).click();
  const card = p.getByTestId(`analytics-camera-${cam}`);
  await card.getByRole('button', { name: 'Enable analytics' }).click();
  const enable = dialog().getByRole('button', { name: 'Enable', exact: true });
  if (!(await enable.isDisabled())) throw new Error('enable must wait for the acknowledgement');
  await step('enable_dialog');
  await dialog().locator('input[type=checkbox]').check();
  await enable.click();
  await card.getByText('Analytics on').waitFor();
  await card.getByText(/Enabled by .* Only footage recorded since then is analysed/).waitFor();

  // 2. Zones: a queue area over the lower half and a counting line down the middle ('in' = left of the downward arrow = right of screen)
  await card.getByRole('button', { name: 'Zones' }).click();
  const frame = dialog().locator('.aspect-video');
  await frame.locator('img').waitFor();
  const bb = await frame.boundingBox();
  const click = (x, y) => p.mouse.click(bb.x + bb.width * x, bb.y + bb.height * y);
  for (const [x, y] of [[0.02, 0.45], [0.98, 0.45], [0.98, 0.98], [0.02, 0.98]]) await click(x, y);
  await dialog().locator('input').first().fill('Front counter queue');
  await dialog().getByRole('button', { name: 'Save zone' }).click();
  await dialog().getByText('Front counter queue').waitFor();
  await dialog().locator('select').first().selectOption('counting_line');
  await click(0.5, 0.01); await click(0.5, 0.99);  // full height: the walker's feet are near the bottom edge
  await dialog().locator('input').first().fill('Entrance line');
  await dialog().getByRole('button', { name: 'Save zone' }).click();
  await dialog().getByText('Entrance line').waitFor();
  await step('zones');
  await p.keyboard.press('Escape');
  await dialog().waitFor({ state: 'detached' });
  await card.getByText('Front counter queue').waitFor();

  // 3. Record and analyse (as the worker would)
  console.log('analysis', fixture('record', cam));
  await p.reload();

  // 4. Overview: counts, queue and the line counts for today
  await p.getByRole('tab', { name: 'Overview' }).click();
  await p.locator('.recharts-surface').first().waitFor({ timeout: 15000 });
  const lineRow = p.locator('tr').filter({ hasText: 'Entrance line' }).first();
  await lineRow.waitFor();
  const entries = Number(await lineRow.locator('td').nth(2).textContent());
  if (!(entries >= 1)) throw new Error('expected the walker to be counted as an entry, got ' + entries);
  await step('overview');

  // 5. Detections: people, snapshot-free footage link to playback
  await p.getByRole('tab', { name: 'Detections' }).click();
  await p.locator('select').filter({ has: p.locator('option[value=person]') }).selectOption('person');
  const row = p.locator('tbody tr').first();
  await row.getByText('Person').first().waitFor();
  await step('detections');
  await row.getByRole('link', { name: 'Footage' }).click();
  await p.waitForURL(/\/playback\?camera=/);
  await p.waitForTimeout(1500);
  const selected = await p.locator('select').evaluateAll((els, id) => els.some(e => e.value === String(id)), cam);
  if (!selected) throw new Error('playback deep link did not select the camera');
  await step('playback_deeplink');

  // 6. Motion search over today
  await p.goto(BASE + '/analytics');
  await p.getByRole('tab', { name: 'Motion search' }).click();
  await p.getByRole('button', { name: 'Search for motion' }).click();
  const results = p.getByTestId('motion-results').locator('li');
  await results.first().waitFor({ timeout: 15000 });
  console.log('motion periods', await results.count());
  await step('motion_search');

  await b.close();
  if (errors.length) { console.log(errors.join('\n')); process.exit(1); }
  console.log('analytics e2e passed');
})().catch(e => { console.error(e); process.exit(1); });
