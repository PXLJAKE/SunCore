// SPDX-License-Identifier: Apache-2.0
import { expect, test } from '@playwright/test';
import { expectNoAxeViolations, resetDemo } from './helpers';

test.describe.configure({ mode: 'serial' });

test.describe('Settings overview', () => {
  test.beforeEach(async ({ page, request }) => {
    await resetDemo(request);
    await page.goto('/#/settings/system');
    await expect(page.getByRole('heading', { name: 'Settings', level: 2 })).toBeVisible();
    await expect(page.getByTestId('overview')).toContainText('sensor.sim_grid_power');
  });
  test.afterAll(async ({ request }) => resetDemo(request));

  test('lists all sections with edit links into single steps', async ({ page }) => {
    // 7-G: the ten steps are spread over three sub-pages (6 + 1 + 3).
    const items = page.getByTestId('overview').getByRole('listitem');
    await expect(items).toHaveCount(6);
    await expect(page.getByTestId('overview')).toContainText('One signed sensor');
    await expect(page.getByTestId('overview')).toContainText('1 solar array');
    await expect(page.getByTestId('overview')).toContainText('Battery: sensor.sim_battery_power');
    await expect(page.getByTestId('wizard-status')).toContainText('The setup is finished');
    await page.goto('/#/settings/devices');
    await expect(items).toHaveCount(1);
    await expect(page.getByTestId('overview')).toContainText('6 devices');
    await expect(page.getByRole('link', { name: /Edit Devices/ })).toHaveAttribute(
      'href',
      '#/setup/devices',
    );
    await page.goto('/#/settings/goals');
    await expect(items).toHaveCount(3);
    await expect(page.getByRole('link', { name: /Open Summary and check/ })).toHaveAttribute(
      'href',
      '#/setup/summary',
    );
  });

  test('goals: a one-off goal starts at once, standing goals are saved together', async ({
    page,
    request,
  }) => {
    await page.goto('/#/settings/goals');
    await expect(page.getByTestId('goals-now')).toContainText('Every day: 30 % at 06:00');
    await page.getByTestId('goal-preset-outage').click();
    await expect(page.getByTestId('goal-once-grid')).toBeChecked();
    await page.getByTestId('goal-once-start').click();
    await expect(page.getByTestId('goals-now').locator('[data-goal="one_off"]')).toContainText(
      'Once: 100',
    );
    const goals = async () => (await request.get('/api/v1/config/goals')).json();
    expect((await goals()).one_off).toMatchObject({ soc_pct: 100, allow_grid: true });
    // Another goal is an edit until it is saved, and keeps the one-off goal.
    await page.getByTestId('goal-daily').uncheck();
    await page.getByTestId('goals-grid').getByRole('radio', { name: 'Off' }).check();
    await page.getByTestId('goals-save').click();
    await expect(page.getByTestId('goals-saved')).toBeVisible();
    expect(await goals()).toMatchObject({ battery_target: null, one_off: { soc_pct: 100 } });
    await page.getByTestId('goal-once-end').click();
    await expect(page.getByTestId('goal-once-start')).toBeVisible();
    await expect(page.getByTestId('goals-now')).toContainText('No goal of your own');
    expect((await goals()).one_off).toBeNull();
  });

  test('labs: switched on under Advanced, set up in a tab of its own', async ({
    page,
    request,
  }, testInfo) => {
    const headers = { 'X-SunCore-Request': '1' };
    await request.post('/api/v1/lab/reset', { headers });
    // The old address of the page leads to the switch.
    await page.goto('/#/settings/labs');
    await expect(page).toHaveURL(/#\/settings\/advanced$/);
    await expect(page.getByTestId('settings-link-labs')).toHaveCount(0);
    await expect(page.getByTestId('nav-lab')).toHaveCount(0);
    const toggle = page.getByTestId('lab-toggle');
    await expect(toggle).toHaveAttribute('aria-checked', 'false');
    await toggle.click();
    await expect(toggle).toHaveAttribute('aria-checked', 'true');
    await expect(page.getByTestId('nav-lab')).toHaveText('Labs');
    await expectNoAxeViolations(page);

    await page.getByTestId('nav-lab').click();
    await expect(page).toHaveTitle('SunCore Labs');
    await expect(page.getByTestId('lab-banner')).toContainText('Nothing real is switched');
    await expect(page.getByTestId('mode-badge')).toHaveText('Automatic mode');
    // A stop in here would stop nothing real.
    await expect(page.locator('.estop')).toHaveCount(0);
    await expect(page.getByTestId('connection')).toHaveAttribute('data-status', 'live');

    // Everything about the lab is in the lab.
    await page.goto('/lab/#/settings/labs');
    await expect(page.getByTestId('lab-status')).toContainText('Running since');
    await expect(page.getByTestId('lab-toggle')).toHaveCount(0);
    // The settings survive a reset: loads of an earlier run on this server are still listed.
    const loads = page.getByTestId('lab-load');
    while ((await loads.count()) > 0) await loads.first().getByRole('button').last().click();
    await page.getByTestId('lab-load-add').click();
    await page.getByTestId('lab-apply').click();
    await expect(page.getByTestId('lab-error')).toContainText('Please fill in every field');
    await loads.getByLabel('Name').fill('Pump');
    await loads.getByLabel('Power').fill('800');
    await page.getByTestId('lab-apply').click();
    await expect(page.getByTestId('lab-apply')).toBeEnabled();
    await expect(page.getByTestId('lab-error')).toHaveCount(0);
    // A price of its own, and the real tariff stays as it is.
    const realTariff = await (await request.get('/api/v1/config/tariff')).json();
    const tariff = page.getByTestId('lab-tariff');
    await tariff.getByLabel('Dynamic price from the power exchange').check();
    await page.getByTestId('lab-tariff-save').click();
    await expect(tariff.getByRole('alert')).toBeVisible();
    await tariff.getByLabel('Fixed price').check();
    await tariff.getByLabel(/Price per kWh/).fill('0.28');
    await page.getByTestId('lab-tariff-save').click();
    await expect(page.getByTestId('lab-tariff-saved')).toBeVisible();
    const labTariff = await (await request.get('/lab/api/v1/config/tariff')).json();
    expect(JSON.stringify(labTariff)).toContain('0.28');
    expect(await (await request.get('/api/v1/config/tariff')).json()).toEqual(realTariff);
    await expectNoAxeViolations(page);
    // The bar stays in sight on every page, also after scrolling down.
    for (const hash of ['#/', '#/plan', '#/history', '#/settings', '#/settings/labs']) {
      await page.goto(`/lab/${hash}`);
      await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
      await expect(page.getByTestId('lab-banner')).toBeInViewport({ ratio: 1 });
    }
    await expect(loads).toHaveCount(1);
    await page.screenshot({ path: testInfo.outputPath('labs.png'), fullPage: true });
    await page.getByTestId('lab-goals').getByRole('link').click();
    await expect(page.getByTestId('goals-battery')).toBeVisible();
    await expect(page.getByTestId('profiles')).toBeVisible();
    await expect(page.getByTestId('settings-page')).toContainText('Pump');
    // The battery step has the strategy, but nothing about sensors and connections.
    await page.goto('/lab/#/settings/labs');
    await page.getByTestId('lab-battery').getByRole('link').click();
    await expect(page.getByTestId('battery-strategy')).toBeVisible();
    await expect(page.getByTestId('battery-control')).toHaveCount(0);
    await expectNoAxeViolations(page);
    await expect(page.getByTestId('wizard-stages')).toHaveCount(0);
    await page.getByTestId('battery-strategy').getByLabel('Keep the battery').check();
    await page.getByTestId('wizard-next').click();
    await expect(page).toHaveURL(/#\/settings\/labs$/);
    await expect(page.getByTestId('lab-battery')).toContainText('Keep the battery');
    // Past days can be calculated again without the expert mode.
    await page.goto('/lab/#/whatif');
    await expect(page.getByTestId('whatif-view')).toBeVisible();
    await expect(page.getByTestId('whatif-expert-off')).toHaveCount(0);
    await expect(page.getByTestId('connection')).toHaveAttribute('data-status', 'live');

    await page.goto('/lab/#/settings/labs');
    await page.getByTestId('lab-reset').click();
    await page.getByTestId('lab-reset-yes').click();
    await expect(page.getByTestId('lab-status')).toContainText('Running since');
    await expect(page.getByTestId('lab-apply')).toBeEnabled();

    await page.getByTestId('nav-lab').click();
    await expect(page).toHaveTitle('SunCore');
    await expect(page.getByTestId('lab-banner')).toHaveCount(0);
    await page.goto('/#/settings/advanced');
    await expect(toggle).toHaveAttribute('aria-checked', 'true');
    await toggle.click();
    await expect(toggle).toHaveAttribute('aria-checked', 'false');
    await expect(page.getByTestId('nav-lab')).toHaveCount(0);
    await request.post('/api/v1/lab/reset', { headers });
  });

  test('the index leads to every group and back', async ({ page }) => {
    await page.goto('/#/settings');
    const index = page.getByTestId('settings-index');
    await expect(index.getByRole('link')).toHaveCount(5);
    await index.getByRole('link', { name: /Home Assistant/ }).click();
    await expect(page).toHaveURL(/#\/settings\/ha$/);
    await expect(page.getByTestId('settings-page')).toHaveAttribute('data-page', 'ha');
    await expect(
      page.getByRole('heading', { name: 'Home Assistant', level: 3, exact: true }),
    ).toBeFocused();
    await expect(page.getByTestId('ha-entities')).toBeVisible();
    await expect(page.getByTestId('notifications')).toBeVisible();
    // Phones and tablets show the page alone, with the way back in the title.
    const back = page.getByTestId('settings-back');
    if (await back.isVisible()) {
      await back.click();
      await expect(page).toHaveURL(/#\/settings$/);
      await expect(page.getByTestId('settings-page')).toHaveCount(0);
    } else {
      await expect(index.getByRole('link', { name: /Home Assistant/ })).toHaveAttribute(
        'aria-current',
        'page',
      );
    }
  });

  test('about shows the running version', async ({ page, request }) => {
    const info = await (await request.get('/api/v1/info')).json();
    await page.goto('/#/settings/advanced');
    await expect(page.getByTestId('about-version')).toHaveText(info.version);
    await expect(page.getByTestId('about')).toContainText('Apache License 2.0');
  });

  test('re-entry: edit one step, change a value, come back to the overview', async ({
    page,
    request,
  }) => {
    await page.getByRole('link', { name: /Edit Grid connection/ }).click();
    await expect(page).toHaveURL(/#\/setup\/grid$/);
    await expect(page.getByLabel('Grid power (positive = import)')).toHaveValue(
      'sensor.sim_grid_power',
    );
    await page.getByLabel('Connection limit for import').fill('11000');
    await page.getByTestId('wizard-next').click();
    await expect(page).toHaveURL(/#\/setup\/pv$/);
    expect((await (await request.get('/api/v1/config/site')).json()).grid.import_limit_w).toBe(
      11000,
    );
    await page.getByRole('button', { name: 'Leave setup' }).click();
    await expect(page).toHaveURL(/#\/settings$/);
  });

  test('history: restore the previous version of a section', async ({ page, request }) => {
    // the demo has `climate_before_export: true`; the replaced version is the one to get back
    await request.put('/api/v1/config/goals', {
      data: { schema_version: 2, climate_before_export: false },
    });
    await page.goto('/#/settings/advanced');
    await page.getByLabel('Section').selectOption({ label: 'Goals' });
    await page.getByRole('button', { name: 'Show versions' }).click();
    const history = page.getByTestId('history');
    await expect(history.getByRole('listitem').first()).toBeVisible();
    await history
      .getByRole('button', { name: /^Restore/ })
      .first()
      .click();
    await history.getByRole('button', { name: 'Really restore' }).click();
    await expect(page.getByText('The earlier version was restored.')).toBeVisible();
    expect((await (await request.get('/api/v1/config/goals')).json()).climate_before_export).toBe(
      true,
    );
  });

  test('export and import round trip', async ({ page, request }) => {
    await page.goto('/#/settings/advanced');
    const href = await page.getByTestId('export').getAttribute('href');
    expect(href).toMatch(/api\/v1\/config\/export$/);
    const exported = await (await request.get('/api/v1/config/export')).text();
    await request.put('/api/v1/config/goals', {
      data: { schema_version: 2, climate_before_export: false },
    });
    await page.getByTestId('import-file').setInputFiles({
      name: 'suncore-config.json',
      mimeType: 'application/json',
      buffer: Buffer.from(exported),
    });
    await expect(page.getByTestId('import-result')).toContainText('Imported');
    expect((await (await request.get('/api/v1/config/goals')).json()).climate_before_export).toBe(
      true,
    );
  });

  test('a rejected import file is reported', async ({ page }) => {
    await page.goto('/#/settings/advanced');
    await page.getByTestId('import-file').setInputFiles({
      name: 'bad.json',
      mimeType: 'application/json',
      buffer: Buffer.from('not json'),
    });
    await expect(page.getByTestId('import-result')).toContainText('not valid JSON');
  });
});
