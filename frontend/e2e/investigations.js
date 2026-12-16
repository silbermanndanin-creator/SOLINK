// Phase 3 end-to-end: case from an exception, note, clip, redaction, evidence package, external share link, finding, reports.
// Usage: SV_BASE_URL=http://localhost:3000 SV_E2E_EXCEPTION_ID=<id> node e2e/investigations.js [screenshot_dir]
// The exception's location needs at least one ready saved clip (see docs/TESTING.md).
const { chromium } = require('playwright');
(async () => {
  const BASE = process.env.SV_BASE_URL || 'http://localhost:3000';
  const EXC = process.env.SV_E2E_EXCEPTION_ID;
  const OUT = process.argv[2] || 'e2e-screenshots';
  require('fs').mkdirSync(OUT, { recursive: true });
  const b = await chromium.launch();
  const ctx = await b.newContext({ viewport: { width: 1440, height: 1000 }, acceptDownloads: true });
  const p = await ctx.newPage();
  const errors = [];
  p.on('pageerror', e => errors.push('PAGEERROR ' + e.message));
  p.on('response', r => { if (r.url().includes('/api/') && r.status() >= 400) errors.push(`HTTP ${r.status()} ${r.url()}`); });
  const step = async (name) => { await p.waitForTimeout(800); await p.screenshot({ path: `${OUT}/inv_${name}.png`, fullPage: true }); console.log('ok', name); };
  const dialog = () => p.locator('[role=dialog]');

  await p.goto(BASE + '/login');
  await p.fill('input[type=email]', 'demo.owner@storevision.local');
  await p.fill('input[type=password]', 'StoreVision-Demo-2026!');
  await p.click('button[type=submit]');
  await p.waitForURL(BASE + '/', { timeout: 15000 });

  // 1. Start a case from the exception detail
  await p.goto(`${BASE}/exceptions?id=${EXC}`);
  await p.getByRole('button', { name: 'Add to investigation' }).click();
  await dialog().getByRole('button', { name: 'New case' }).click();
  await dialog().locator('textarea').fill('Deleted cash order flagged for review');
  await dialog().getByRole('button', { name: 'Create case' }).click();
  await dialog().waitFor({ state: 'detached' });
  const chip = p.locator('a[href^="/investigations?id="]').first();
  await chip.waitFor();
  await step('exception_linked');
  await chip.click();
  const detail = p.getByTestId('case-detail');
  await detail.waitFor();
  const ref = (await detail.locator('.font-mono').first().textContent()).split(' ')[0];
  if (!/^INV-\d{4}-\d{5}$/.test(ref)) throw new Error('bad reference ' + ref);

  // 2. Note, then a saved clip
  await detail.locator('textarea').fill('Checked the register journal; order deleted after cash tendered.');
  await detail.getByRole('button', { name: 'Add', exact: true }).click();
  await detail.getByText('order deleted after cash tendered').waitFor();
  await detail.getByRole('button', { name: 'Add saved clip' }).click();
  await dialog().getByText('E2E counter clip').first().waitFor();
  await dialog().locator('div.rounded.border').filter({ has: p.getByText('E2E counter clip', { exact: true }) }).getByRole('button', { name: 'Add' }).first().click();
  await dialog().waitFor({ state: 'detached' });
  await detail.locator('video').first().waitFor();
  await step('case_with_evidence');

  // 3. Redact: draw a rectangle on the clip and create a derivative
  await detail.getByRole('button', { name: 'Redact' }).first().click();
  const area = dialog().locator('.aspect-video');
  const bb = await area.boundingBox();
  await p.mouse.move(bb.x + bb.width * 0.2, bb.y + bb.height * 0.2);
  await p.mouse.down(); await p.mouse.move(bb.x + bb.width * 0.5, bb.y + bb.height * 0.6, { steps: 5 }); await p.mouse.up();
  await dialog().getByText('1 region(s)').waitFor();
  await dialog().locator('input').last().fill('Customer faces obscured for insurer');
  await dialog().getByLabel(/blur faces automatically/).check();  // Phase 4: on-premises face detector as well as the drawn region
  await step('redact_dialog');
  await dialog().getByRole('button', { name: 'Create redacted copy' }).click();
  await dialog().waitFor({ state: 'detached', timeout: 60000 });
  await detail.getByText('Redacted copy', { exact: true }).waitFor();
  const red = detail.locator('video').nth(1);
  await red.evaluate(v => new Promise((res, rej) => { if (v.readyState >= 2) res(); v.onloadeddata = res; v.onerror = () => rej(new Error('redacted clip failed to load')); v.load(); }));
  if (!(await red.evaluate(v => v.videoWidth > 0))) throw new Error('redacted clip has no video');
  await detail.getByText(/\+ automatic face blur/).first().waitFor();

  // 4. Export package and create a passcode-protected share link
  await detail.getByRole('button', { name: 'Export package' }).click();
  await dialog().locator('input').first().fill('Insurance claim review');
  await dialog().getByRole('button', { name: 'Export' }).click();
  await dialog().waitFor({ state: 'detached', timeout: 60000 });
  await detail.getByText(/^SHA-256 [0-9a-f]{64}$/).first().waitFor();
  const dl = p.waitForEvent('download');
  await detail.getByRole('link', { name: 'Download' }).first().click();
  const zip = await dl; const zipPath = `${OUT}/package.zip`; await zip.saveAs(zipPath);
  await detail.getByRole('button', { name: 'Share' }).first().click();
  const ins = dialog().locator('input');
  await ins.nth(0).fill('Example Insurance - claims officer');
  await ins.nth(1).fill('Claim reference 12345');
  await dialog().locator('input[type=password]').fill('correct horse battery');
  await dialog().locator('input[type=checkbox]').check();
  await dialog().getByRole('button', { name: 'Create link' }).click();
  const urlBox = dialog().locator('input[readonly]');
  await urlBox.waitFor();
  const shareUrl = await urlBox.inputValue();
  await step('share_link_created');
  await dialog().getByRole('button', { name: 'Done' }).click();

  // 5. Recipient opens the link without a session
  const anon = await b.newContext({ acceptDownloads: true });
  const q = await anon.newPage();
  q.on('pageerror', e => errors.push('SHARE PAGEERROR ' + e.message));
  await q.goto(shareUrl.replace(/^https?:\/\/[^/]+/, BASE));
  await q.getByText(ref, { exact: true }).waitFor();
  await q.fill('input[type=password]', 'wrong passcode');
  await q.getByRole('button', { name: 'Download package' }).click();
  await q.getByText('Incorrect passcode').waitFor();
  await q.fill('input[type=password]', 'correct horse battery');
  const d2 = q.waitForEvent('download');
  await q.getByRole('button', { name: 'Download package' }).click();
  await (await d2).saveAs(`${OUT}/shared.zip`);
  await q.getByText('Downloaded.').waitFor();
  await q.screenshot({ path: `${OUT}/inv_share_page.png`, fullPage: true });
  await anon.close();
  // the 403 for the wrong passcode above is expected
  const i = errors.findIndex(e => e.startsWith('HTTP 403') && e.includes('/api/share/evidence/')); if (i >= 0) errors.splice(i, 1);

  // 6. Resolve with a finding
  await p.reload(); await detail.waitFor();
  await detail.getByRole('button', { name: 'Resolve with finding' }).click();
  await dialog().locator('select').selectOption('operational_error');
  await dialog().locator('textarea').first().fill('Order was rung up twice; the duplicate was deleted before payment.');
  await dialog().getByRole('button', { name: 'Confirm' }).click();
  await dialog().waitFor({ state: 'detached' });
  await detail.getByText('Operational error').waitFor();
  await detail.getByText('Link downloaded').first().waitFor();
  await step('resolved');

  // 7. Reports: investigation summary and location comparison
  await p.goto(BASE + '/reports');
  await p.getByTestId('comparison').waitFor({ timeout: 20000 });
  await p.getByText('Investigations', { exact: true }).first().waitFor();
  await step('reports');
  await b.close();
  // the package must contain a manifest and the redacted clip
  const { execSync } = require('child_process');
  const list = execSync(`unzip -l ${zipPath}`).toString();
  for (const f of ['manifest.json', 'chain_of_custody.json', 'video/redacted/', 'video/original/', 'pos/transactions.json']) if (!list.includes(f)) errors.push('package missing ' + f);
  if (errors.length) { console.error('FAILED:', JSON.stringify(errors, null, 1)); process.exit(1); }
  console.log('investigations e2e passed', ref);
})().catch(e => { console.error(e); process.exit(1); });
