import { test, expect } from '@playwright/test';
import { DIGEST_FIXTURE_PATH, HOW_FIXTURE_PATH } from './digest-fixture-path';
import { serveRepo, serveErrors } from './serve-repo';

/**
 * Automated visual verification — never manual screenshots.
 *
 * The live digest page regenerates 4x daily, so its lede timestamp and every
 * .day card are masked.  The checked-in digest-2day fixture pins one
 * representative newest-day section plus one collapsed older-day <details>
 * and is snapshotted UNMASKED, so card markup regressions are visible.
 */
const viewports = [{ width: 1440, height: 1000 }, { width: 390, height: 844 }];

for (const viewport of viewports) {
  test(`digest header and repo legend ${viewport.width} (dynamic regions masked)`, async ({ page }) => {
    // The digest page is ~1.3 MB of generated HTML; give the first render room.
    test.setTimeout(120_000);
    await page.setViewportSize(viewport);
    await serveRepo(page);
    await page.goto(DIGEST_FIXTURE_PATH);
    await expect(page.locator('.legend')).toBeVisible();
    // The lede carries the digest "Created" timestamp and every .day card holds
    // date-bucketed activity that regenerates 4x daily via cron — mask them all.
    await expect(page).toHaveScreenshot(`digest-header-${viewport.width}.png`, {
      mask: [page.locator('.lede'), page.locator('.day')],
      // Baselines are generated on a Noto-Sans Linux host and CI installs
      // fonts-noto-core to match; the small allowance covers residual
      // subpixel/AA differences between hosts.
      maxDiffPixels: 200,
    });
    expect(serveErrors(page)).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  });

  test(`digest day cards render unmasked from fixture ${viewport.width}`, async ({ page }) => {
    // Keep the pinned fixture fully inside the viewport before its full-page capture.
    await page.setViewportSize({ ...viewport, height: viewport.width === 1440 ? 1137 : 1572 });
    await serveRepo(page);
    await page.goto(DIGEST_FIXTURE_PATH);
    await expect(page.locator('.day').first()).toBeVisible();
    // The fixture is byte-pinned: newest day expanded, older day collapsed.
    await expect(page.locator('section.day')).toHaveCount(1);
    await expect(page.locator('details.day')).toHaveCount(1);
    await expect(page).toHaveScreenshot(`digest-fixture-${viewport.width}.png`, {
      // No masks: the whole point of the fixture is deterministic pixels.
      // Full page so both the expanded card and the collapsed <details> pin.
      fullPage: true,
      // Runner instances drift by ~210 pixels (0.01 ratio) on this unmasked
      // full-page capture even with the Noto fonts pinned (recurring Nov 20-23
      // on unrelated PR branches while CI stayed green on the same SHAs), so
      // the allowance sits above that observed drift while a real markup
      // regression still dwarfs it.
      maxDiffPixels: 400,
    });
    expect(serveErrors(page)).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  });

  test(`how the fleet works page ${viewport.width}`, async ({ page }) => {
    // A static page (no generated dates), pinned by visual-tests/generate-digest-fixture.py.
    await page.setViewportSize(viewport);
    await serveRepo(page);
    await page.goto(HOW_FIXTURE_PATH);
    await expect(page.locator('h1')).toHaveText('How The Fleet Works');
    await expect(page.locator('main section')).toHaveCount(16);
    await expect(page).toHaveScreenshot(`how-the-fleet-works-${viewport.width}.png`, {
      fullPage: true,
      // Same allowance as the other unmasked full-page capture above.
      maxDiffPixels: 400,
    });
    expect(serveErrors(page)).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  });

  test(`operator start redirect fallback page ${viewport.width}`, async ({ page }) => {
    // Strip the instant meta refresh so the fallback page itself can be
    // screenshotted deterministically (the smoke spec covers the tag).
    await page.setViewportSize(viewport);
    await serveRepo(page, { stripMetaRefresh: true });
    await page.goto('/scripts/safari-start/public/index.html');
    await expect(page).toHaveScreenshot(`start-redirect-${viewport.width}.png`, { maxDiffPixels: 200 });
    expect(serveErrors(page)).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  });
}

test('how the fleet works page has no sideways scroll at 320', async ({ page }) => {
  // The resume commands must wrap, and the wake-route tables must stack, on the narrowest phones.
  await page.setViewportSize({ width: 320, height: 700 });
  await serveRepo(page);
  await page.goto(HOW_FIXTURE_PATH);
  await expect(page.locator('#wakes code.cmd')).toBeVisible();
  await expect(page.locator('table.wakes')).toHaveCount(3);
  for (const row of await page.locator('table.wakes tbody tr').all()) {
    expect(await row.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  expect(serveErrors(page)).toEqual([]);
});
