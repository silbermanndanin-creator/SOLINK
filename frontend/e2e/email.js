// Email report import end-to-end: create a Lightspeed source of type email, set the mailbox password (checked at
// once), check the mailbox and see both report attachments imported. Needs a test IMAP mailbox holding the emails
// from e2e/email_fixture.py, reachable by the API with a trusted certificate (see docs/TESTING.md).
// Usage: SV_BASE_URL=http://localhost:3000 SV_E2E_IMAP_PORT=11432 node e2e/email.js [screenshot_dir]
const { chromium } = require('playwright');
const fs = require('fs');
(async () => {
  const BASE = process.env.SV_BASE_URL || 'http://localhost:3000';
  const OUT = process.argv[2] || 'e2e-screenshots';
  const PORT = process.env.SV_E2E_IMAP_PORT || '11432';
  const USER = process.env.SV_E2E_IMAP_USER || 'reports@demo.test';
  const PASS = process.env.SV_E2E_IMAP_PASSWORD || 'app-pass-0123';
  fs.mkdirSync(OUT, { recursive: true });
  const b = await chromium.launch();
  const p = await (await b.newContext({ viewport: { width: 1440, height: 1000 } })).newPage();
  const errors = [];
  p.on('pageerror', e => errors.push('PAGEERROR ' + e.message));
  p.on('response', r => { if (r.url().includes('/api/') && r.status() >= 400) errors.push(`HTTP ${r.status()} ${r.url()}`); });
  const step = async (n) => { await p.waitForTimeout(500); await p.screenshot({ path: `${OUT}/mail_${n}.png`, fullPage: true }); console.log('ok', n); };
  const dialog = () => p.locator('[role=dialog]');

  await p.goto(BASE + '/login');
  await p.fill('input[type=email]', 'demo.owner@storevision.local');
  await p.fill('input[type=password]', 'StoreVision-Demo-2026!');
  await p.click('button[type=submit]');
  await p.waitForURL(BASE + '/', { timeout: 15000 });

  await p.goto(BASE + '/integrations');
  await p.getByRole('button', { name: /Add POS source/ }).click();
  await dialog().locator('select').first().selectOption('lightspeed_o_series');
  const name = `Lightspeed email ${String(Date.now()).slice(-5)}`;
  await dialog().getByLabel('Name', { exact: true }).fill(name);
  await dialog().getByLabel('Type', { exact: true }).selectOption('email');
  await dialog().getByLabel('Mail server (IMAP)', { exact: true }).fill('localhost');
  await dialog().getByLabel('Security', { exact: true }).selectOption('starttls');
  await dialog().getByLabel('Port', { exact: true }).fill(PORT);
  await dialog().getByLabel('Mailbox username (email address)', { exact: true }).fill(USER);
  await dialog().getByLabel('Only mail from (optional)', { exact: true }).fill('lightspeed.example');
  await step('create');
  await dialog().getByRole('button', { name: 'Create' }).click();
  await dialog().waitFor({ state: 'detached' });

  const card = p.locator('div.rounded-lg, div[class*=card]').filter({ hasText: name }).filter({ has: p.getByRole('button', { name: 'Check now' }) }).last();
  await card.getByText('Set the mailbox password to start.').waitFor();
  await card.getByRole('button', { name: 'Set mailbox password' }).click();
  await dialog().getByLabel('Password or app password', { exact: true }).fill('wrong-password');
  await dialog().getByRole('button', { name: 'Save and test' }).click();
  await dialog().getByText(/Not connected: the mail server rejected the username or password/).waitFor({ timeout: 20000 });
  await step('wrong_password');
  await dialog().getByLabel('Password or app password', { exact: true }).fill(PASS);
  await dialog().getByRole('button', { name: 'Save and test' }).click();
  await dialog().getByText(/Connected: connected; \d+ message\(s\) in INBOX/).waitFor({ timeout: 20000 });
  await step('password_ok');
  await dialog().waitFor({ state: 'detached', timeout: 5000 });
  await card.getByRole('button', { name: 'Change mailbox password' }).waitFor();

  await card.getByRole('button', { name: 'Check now' }).click();
  const history = p.locator('table').last();
  await history.getByText('email: sales_feed.csv').first().waitFor({ timeout: 30000 });
  await history.getByText('email: list_of_all_deleted_orders.csv').first().waitFor();
  await step('imported');
  const html = await p.content();
  if (html.includes(PASS)) throw new Error('mailbox password shown on the page');
  if (html.includes('Alex Example')) throw new Error('customer name shown');
  if (errors.filter(e => !e.includes('/secret') && !e.includes('/test')).length) { console.log(errors.join('\n')); process.exit(1); }
  console.log('PASS email import e2e');
  await b.close();
})().catch(e => { console.error(e); process.exit(1); });
