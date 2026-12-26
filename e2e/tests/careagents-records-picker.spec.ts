import { test, expect } from '@playwright/test';
import { CARE_BASE_URL } from '../playwright.config';

/**
 * Change records, with two uploads that share a name, rendered by the real
 * home.js and careagents.css on a phone. An upload can't become active here
 * (the records service is a dead port), so the page is a fixture holding
 * what home.html renders; tests/test_careagents_calm_hub_view.py pins the
 * data it carries. Synthetic data.
 */

test.use({ baseURL: CARE_BASE_URL, viewport: { width: 375, height: 812 } });

const FIXTURE = `${CARE_BASE_URL}/__e2e-picker-fixture`;
const CHOICES = [
  { id: 'c-sample', label: 'Sample records' },
  { id: 'c-old', label: 'Uploaded records', note: 'Added Oct 1' },
  { id: 'c-new', label: 'Uploaded records', note: 'Added Oct 1 (2)' },
  { id: 'c-odd', label: '<b>Clinic</b>' },
];
const HTML = `<!doctype html>
<html><head><meta charset="utf-8"><title>picker fixture</title>
<meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/careagents.css"></head>
<body>
  <button id="new-agent-btn" type="button">new agent</button>
  <div id="agents" data-records='[]'><div class="agent-card">
    <button type="button" class="agent-move" data-agent="a1"
      data-conn="c-sample" data-records='${JSON.stringify(CHOICES)}'>Change records</button>
    <span class="agent-msg" hidden></span></div></div>
  <div class="modal sheet" id="records-picker" role="dialog" hidden>
    <div class="modal-card"><div id="records-rows"></div>
      <button type="button" id="records-cancel">Not now</button></div></div>
  <script src="/static/home.js"></script>
</body></html>`;

test('two uploads with one name can be told apart, and the tap picks that one',
  async ({ page }) => {
    await page.route(FIXTURE, (r) =>
      r.fulfill({ contentType: 'text/html', body: HTML }));
    const sent: unknown[] = [];
    await page.route('**/api/agents/a1/connection', (r) => {
      sent.push(r.request().postDataJSON());
      return r.fulfill({ contentType: 'application/json', body: '{}' });
    });
    await page.goto(FIXTURE);
    await page.locator('.agent-move').click();

    const rows = page.locator('#records-rows .picker-row');
    // Not the one it reads now; no note where no name is shared; and a
    // label is text, never markup.
    await expect(rows).toHaveText([
      'Uploaded records Added Oct 1', 'Uploaded records Added Oct 1 (2)',
      '<b>Clinic</b>']);
    await expect(rows.nth(1).locator('.picker-row-note')).toBeVisible();
    await expect(rows.nth(2).locator('.picker-row-note')).toHaveCount(0);
    await page.screenshot({ path: test.info().outputPath('picker-375.png') });

    await rows.nth(1).click();
    await expect.poll(() => sent).toEqual([{ connection_id: 'c-new' }]);
  });
