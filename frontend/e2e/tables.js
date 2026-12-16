// Dirty-table timing end-to-end: enable analytics, outline a table, Mark clean, analyse a table left dirty then
// cleared, and check the Tables card and the detections filter.
// Usage (stack running, demo data, models fetched): SV_BASE_URL=http://localhost:3000 node e2e/tables.js [screenshot_dir]
const { chromium } = require('playwright');
const { execFileSync } = require('child_process');
const path = require('path');
const BACKEND = path.resolve(__dirname, '../../backend');
const fixture = (...args) => execFileSync(path.join(BACKEND, '.venv/bin/python'), [path.resolve(__dirname, 'tables_fixture.py'), ...args],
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
  const step = async (name) => { await p.waitForTimeout(800); await p.screenshot({ path: `${OUT}/tb_${name}.png`, fullPage: true }); console.log('ok', name); };
  const dialog = () => p.locator('[role=dialog]');

  await p.goto(BASE + '/login');
  await p.fill('input[type=email]', 'demo.owner@storevision.local');
  await p.fill('input[type=password]', 'StoreVision-Demo-2026!');
  await p.click('button[type=submit]');
  await p.waitForURL(BASE + '/', { timeout: 15000 });

  await p.goto(BASE + '/analytics');
  await p.getByRole('tab', { name: 'Cameras & zones' }).click();
  const card = p.getByTestId(`analytics-camera-${cam}`);
  await card.getByRole('button', { name: 'Enable analytics' }).click();
  await dialog().locator('input[type=checkbox]').check();
  await dialog().getByRole('button', { name: 'Enable', exact: true }).click();
  await card.getByText('Analytics on').waitFor();

  // outline the table top and mark it clean
  await card.getByRole('button', { name: 'Zones' }).click();
  const frame = dialog().locator('.aspect-video');
  await frame.locator('img').waitFor();
  await dialog().locator('select').first().selectOption('table');
  await dialog().getByText('Outline just the table top').waitFor();
  const bb = await frame.boundingBox();
  for (const [x, y] of [[0.3125, 0.5556], [0.6875, 0.5556], [0.6875, 0.8333], [0.3125, 0.8333]])
    await p.mouse.click(bb.x + bb.width * x, bb.y + bb.height * y);
  await dialog().locator('input').first().fill('Table 4');
  await dialog().getByRole('button', { name: 'Save zone' }).click();
  const zoneRow = dialog().locator('li').filter({ hasText: 'Table 4' });
  await zoneRow.getByText('Not marked clean yet').waitFor();
  await zoneRow.getByRole('button', { name: 'Mark clean' }).click();
  await dialog().getByText('Table 4: clean picture saved from the latest recording.').waitFor();
  await zoneRow.getByText(/Clean picture from/).waitFor();
  await step('zone_marked_clean');
  await p.keyboard.press('Escape');
  await dialog().waitFor({ state: 'detached' });

  console.log('analysis', fixture('record', cam));
  await p.reload();
  await p.getByRole('tab', { name: 'Overview' }).click();
  const row = p.locator('tr').filter({ hasText: 'Table 4' }).first();
  await row.waitFor({ timeout: 15000 });
  const cells = await row.locator('td').allTextContents();
  console.log('tables row', cells);
  if (cells[1] !== '1' || cells[2] !== '1' || !/min/.test(cells[3]) || cells[6] !== 'OK') throw new Error('unexpected Tables row: ' + cells);
  await p.getByText('Tables (experimental)').scrollIntoViewIfNeeded();
  await step('overview_tables');

  await p.getByRole('tab', { name: 'Detections' }).click();
  await p.locator('select').filter({ has: p.locator('option[value=table_dirty]') }).selectOption('table_dirty');
  await p.locator('tbody tr').filter({ hasText: 'Table not cleared (experimental)' }).first().waitFor();
  await step('detections_tables');

  await b.close();
  if (errors.length) { console.error(errors.join('\n')); process.exit(1); }
  console.log('tables e2e passed');
})().catch((e) => { console.error(e); process.exit(1); });
