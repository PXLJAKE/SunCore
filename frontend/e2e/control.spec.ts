// SPDX-License-Identifier: Apache-2.0
import { expect, test, type Page } from '@playwright/test';
import { expectNoAxeViolations, resetDemo } from './helpers';

test.describe.configure({ mode: 'serial' });

const card = (page: Page, id: string) => page.getByTestId(`device-${id}`);

async function openNow(page: Page): Promise<void> {
  await page.goto('/');
  await expect(page.getByTestId('connection')).toHaveAttribute('data-status', 'live');
  await expect(page.getByTestId('device-cards')).toBeVisible();
}

test.describe('Now view: devices', () => {
  test.afterEach(async ({ request }) => {
    await request.post('/api/v1/control/emergency-stop/clear');
    await resetDemo(request);
  });

  test('a card per controlled device with state, power and the reasons', async ({ page }) => {
    await openNow(page);
    const cards = page.getByTestId('device-cards').locator('article');
    // pool pump, AC, heating rod and the demo's flexible loads (wallbox, washer, heat pump)
    await expect(cards).toHaveCount(6);
    const pump = card(page, 'pool_pump');
    await expect(pump.getByRole('heading', { name: 'Pool pump' })).toBeVisible();
    await expect(pump.getByTestId('power')).toContainText('≈');
    await expect(pump.getByTestId('power')).toContainText('±');
    await expect(pump.getByTestId('effective-mode')).toHaveText('Shadow mode');
    await expect(pump.getByTestId('mode-shadow')).toHaveAttribute('aria-pressed', 'true');
    await expect(page.getByTestId('site-summary')).toContainText('Free surplus');
    await expect(page.getByTestId('site-summary')).toContainText('Devices beyond the surplus');
    // Everything is in shadow. (With the flexible loads the plan gives the battery the surplus
    // first, so "would run" levels are covered by the component tests, not by this demo.)
    await expect(page.getByTestId('site-running')).toBeVisible();
    await expect(card(page, 'heating_rod').getByTestId('effective-mode')).toHaveText('Shadow mode');

    // the reasons are rendered through the catalogue, never as raw keys
    await pump.getByText('Why?').click();
    await expect(pump.getByTestId('why')).not.toContainText('controller.');
    await expect(pump.getByTestId('why').locator('li').first()).not.toBeEmpty();
  });

  test('the demo shows the flexible loads: car, washing machine and heat pump', async ({
    page,
  }) => {
    await openNow(page);
    const car = card(page, 'wallbox');
    await expect(car.getByRole('heading', { name: 'Garage wallbox' })).toBeVisible();
    await expect(car.getByTestId('effective-mode')).toHaveText('Shadow mode');
    await expect(car.getByTestId('ev-section-wallbox')).toBeVisible();
    await expect(car.getByTestId('ev-soc')).toContainText('30');
    await expect(car.getByTestId('ev-mode-target')).toHaveAttribute('aria-pressed', 'true');
    await expect(car.getByTestId('ev-target')).toContainText('80');

    const washer = card(page, 'washer');
    await expect(washer.getByRole('heading', { name: 'Washing machine' })).toBeVisible();
    await expect(washer.getByTestId('program-job-state')).toBeVisible();
    await expect(washer.getByTestId('program-deadline')).toBeVisible();

    const pump = card(page, 'heat_pump');
    await expect(pump.getByRole('heading', { name: 'Heat pump', level: 3 })).toBeVisible();
    await expect(pump.getByTestId('hp-section-heat_pump')).toBeVisible();
    await expect(pump.getByTestId('effective-mode')).toHaveText('Shadow mode');
    await expectNoAxeViolations(page);
  });

  test('switching one device to automatic asks first and then takes effect', async ({ page }) => {
    await openNow(page);
    const pump = card(page, 'pool_pump');
    await pump.getByTestId('mode-automatic').click();
    const dialog = page.getByTestId('auto-dialog-pool_pump');
    await expect(dialog).toBeVisible();
    await expect(dialog).toContainText('really switches Pool pump');
    await expectNoAxeViolations(page);

    // cancel: nothing changes
    await dialog.getByRole('button', { name: 'Cancel' }).click();
    await expect(dialog).toBeHidden();
    await expect(pump.getByTestId('mode-shadow')).toHaveAttribute('aria-pressed', 'true');

    // the overall mode must allow it too
    await page.request.put('/api/v1/operation/mode', { data: { mode: 'automatic' } });
    await pump.getByTestId('mode-automatic').click();
    await dialog.getByRole('button', { name: 'Switch to automatic' }).click();
    await expect(pump.getByTestId('mode-automatic')).toHaveAttribute('aria-pressed', 'true');
    await expect(pump.getByTestId('effective-mode')).toHaveText('Automatic mode');
    await expect(page.getByTestId('mode-badge')).toHaveText('Automatic mode');
    expect(
      (await (await page.request.get('/api/v1/config/operation')).json()).device_modes,
    ).toEqual({ pool_pump: 'automatic' });

    // back to shadow needs no confirmation
    await pump.getByTestId('mode-shadow').click();
    await expect(pump.getByTestId('mode-shadow')).toHaveAttribute('aria-pressed', 'true');
    await expect(dialog).toBeHidden();
  });

  test('a stale identity answers 409 and the card says so', async ({ page }) => {
    await openNow(page);
    const pump = card(page, 'pool_pump');
    // Mock: the demo never re-maps a device, so the server's 409 answer is made up here (the real
    // route is covered by the backend API tests).
    await page.route('**/api/v1/operation/devices/pool_pump', (route) =>
      route.fulfill({
        status: 409,
        contentType: 'application/json',
        body: JSON.stringify({ detail: 'api.error.device_identity_changed' }),
      }),
    );
    await pump.getByTestId('mode-assisted').click();
    await expect(pump.getByTestId('card-error')).toContainText('changed in the meantime');
    await expect(pump.getByTestId('mode-shadow')).toHaveAttribute('aria-pressed', 'true');
  });

  test('override form validates, holds the device and resumes', async ({ page }) => {
    await openNow(page);
    const pump = card(page, 'pool_pump');
    await pump.getByText('Take over manually').click();
    const form = pump.getByTestId('override-pool_pump');
    await form.getByLabel(/^Hands off for a while/).fill('0');
    await form.getByTestId('override-boost').click();
    await expect(form.getByRole('alert')).toContainText('whole minutes from 1 to 1440');

    await form.getByLabel(/^Pause SunCore until/).fill('2020-01-01T10:00');
    await form.getByTestId('override-pause').click();
    await expect(form.getByRole('alert').last()).toContainText('must be in the future');

    await form.getByLabel(/^Hands off for a while/).fill('30');
    await form.getByTestId('override-boost').click();
    await expect(pump.getByTestId('held-badge')).toContainText('Held until');
    await pump.getByTestId('resume-now').click();
    await expect(pump.getByTestId('held-badge')).toHaveCount(0);
  });
});

test.describe('emergency stop', () => {
  test.afterEach(async ({ request }) => {
    await request.post('/api/v1/control/emergency-stop/clear');
  });

  for (const hash of ['#/', '#/decisions', '#/settings']) {
    test(`is reachable from ${hash}`, async ({ page }) => {
      await page.goto(`/${hash}`);
      await expect(page.getByTestId('estop')).toBeVisible();
    });
  }

  test('stops without asking, shows the state, and ends only after a confirmation', async ({
    page,
  }) => {
    await openNow(page);
    await page.getByTestId('estop').click();
    await expect(page.getByTestId('estop-banner')).toContainText('Emergency stop active');
    await expect(page.getByTestId('estop')).toHaveCount(0);
    await expectNoAxeViolations(page);

    await page.getByTestId('estop-clear').click();
    const dialog = page.getByTestId('estop-dialog');
    await expect(dialog).toBeVisible();
    await dialog.getByRole('button', { name: 'Cancel' }).click();
    await expect(page.getByTestId('estop-banner')).toBeVisible();

    await page.getByTestId('estop-clear').click();
    await dialog.getByTestId('estop-dialog-confirm').click();
    await expect(page.getByTestId('estop-banner')).toHaveCount(0);
    await expect(page.getByTestId('estop')).toBeVisible();
    expect((await (await page.request.get('/api/v1/control/state')).json()).emergency_stop).toBe(
      false,
    );
  });

  test('the state is shared: a stop from elsewhere shows up', async ({ page, request }) => {
    await openNow(page);
    await request.post('/api/v1/control/emergency-stop');
    await expect(page.getByTestId('estop-banner')).toBeVisible();
  });
});

test.describe('assisted proposals', () => {
  // The demo does not produce a proposal on demand, so the live feed gets one injected; the
  // confirm and dismiss calls are answered like the server would.
  const soon = (s: number) => new Date(Date.now() + s * 1000).toISOString();
  const proposal = (id: string) => ({
    schema_version: 2,
    intent: {
      id,
      ts: new Date().toISOString(),
      asset_id: 'pool_pump',
      action: { kind: 'switch', on: true },
      reasons: [{ key: 'controller.surplus_on', args: { need_w: 750, surplus_w: 3800 } }],
      origin: 'controller',
    },
    kind: 'proposed',
    ts: new Date().toISOString(),
    reasons: [],
    mode: 'assisted',
    expires_at: soon(90),
    held_until: null,
    observed: null,
  });

  async function injectProposals(page: Page, ids: string[], handled: Set<string>): Promise<void> {
    await page.routeWebSocket('**/api/v1/live', (ws) => {
      const server = ws.connectToServer();
      server.onMessage((message) => {
        const frame = JSON.parse(String(message)) as {
          type: string;
          control?: { proposals: unknown[] };
        };
        if (frame.control)
          frame.control.proposals = ids.filter((id) => !handled.has(id)).map(proposal);
        ws.send(JSON.stringify(frame));
      });
    });
  }

  test('lists, counts down, confirms and dismisses', async ({ page }) => {
    const handled = new Set<string>();
    await injectProposals(page, ['p1', 'p2'], handled);
    const calls: string[] = [];
    await page.route('**/api/v1/proposals/*/*', (route) => {
      const url = new URL(route.request().url());
      calls.push(url.pathname.split('/').slice(-2).join('/'));
      handled.add(url.pathname.split('/').slice(-2)[0]!);
      return url.pathname.endsWith('dismiss')
        ? route.fulfill({ status: 204 })
        : route.fulfill({
            status: 200,
            contentType: 'application/json',
            body: JSON.stringify({ ...proposal('p1'), kind: 'accepted' }),
          });
    });
    await page.goto('/');
    const list = page.getByTestId('proposals');
    await expect(list.getByTestId('proposal')).toHaveCount(2);
    await expect(list.getByTestId('countdown').first()).toContainText(/Valid for 1:\d\d/);
    await expect(list.getByText('Pool pump').first()).toBeVisible();
    await expectNoAxeViolations(page);

    await list.getByTestId('proposal-confirm').first().click();
    await list.getByTestId('proposal-dismiss').last().click();
    await expect.poll(() => calls).toEqual(expect.arrayContaining(['p1/confirm', 'p2/dismiss']));
    // the UI follows: the gate's answer is shown and the handled proposals are gone
    await expect(page.getByTestId('confirm-result')).toContainText('Suggestion for Pool pump');
    await expect(page.getByTestId('confirm-result')).toContainText('Executed');
    await expect(page.getByTestId('proposals')).toHaveCount(0);
  });
});

test.describe('overall mode (setup step)', () => {
  test.afterEach(async ({ request }) => resetDemo(request));

  test('raising it to automatic is confirmed and names the devices already on automatic', async ({
    page,
    request,
  }) => {
    await page.goto('/');
    await expect(page.getByTestId('device-cards')).toBeVisible();
    await page.request.put('/api/v1/operation/mode', { data: { mode: 'assisted' } });
    await card(page, 'pool_pump').getByTestId('mode-automatic').click();
    await page
      .getByTestId('auto-dialog-pool_pump')
      .getByRole('button', { name: 'Switch to automatic' })
      .click();
    await expect(card(page, 'pool_pump').getByTestId('mode-automatic')).toHaveAttribute(
      'aria-pressed',
      'true',
    );

    await page.goto('/#/setup/mode');
    await expect(page.getByTestId('mode-devices')).toContainText('Pool pump');
    await expect(
      page.getByTestId('mode-devices').locator('li', { hasText: 'Pool pump' }),
    ).toContainText('Automatic mode');
    await page.getByRole('radio', { name: /Automatic mode/ }).check();
    await page.getByTestId('wizard-next').click();
    const dialog = page.getByTestId('mode-dialog');
    await expect(dialog.getByTestId('mode-dialog-devices')).toContainText('Pool pump');
    await expectNoAxeViolations(page);
    await dialog.getByRole('button', { name: 'Cancel' }).click();
    await expect(page.getByText('The overall mode was not changed')).toBeVisible();
    expect((await (await request.get('/api/v1/config/operation')).json()).mode).toBe('assisted');

    await page.getByTestId('wizard-next').click();
    await dialog.getByTestId('mode-dialog-confirm').click();
    await expect(page).toHaveURL(/#\/setup\/summary$/);
    expect((await (await request.get('/api/v1/config/operation')).json()).mode).toBe('automatic');
  });
});

test.describe('decision log', () => {
  test.afterEach(async ({ request }) => resetDemo(request));

  test('Now links to the log', async ({ page }) => {
    await page.goto('/');
    await page.getByRole('link', { name: 'Open the decision log' }).click();
    await expect(page).toHaveURL(/#\/decisions$/);
    await expect(page.getByTestId('decision-log')).toBeVisible();
  });
});
