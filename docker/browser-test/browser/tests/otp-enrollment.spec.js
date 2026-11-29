const crypto = require('node:crypto');
const { test, expect } = require('../console-audit');

const ADMIN_USERNAME = process.env.BROWSER_TEST_USERNAME || 'browser-admin';
const ADMIN_PASSWORD = process.env.BROWSER_TEST_PASSWORD || 'BrowserTest123!';
const OTP_USERNAME = 'browser-otp-enrollment-user';
const OTP_PASSWORD = 'BrowserOtp123!';

function basicAuthHeaders(username, password) {
  return {
    Authorization: `Basic ${Buffer.from(`${username}:${password}`).toString('base64')}`,
  };
}

function base32Decode(secret) {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
  const bytes = [];
  let bits = 0;
  let value = 0;

  for (const character of secret.replace(/=+$/, '')) {
    const index = alphabet.indexOf(character.toUpperCase());
    if (index === -1) {
      throw new Error('Invalid base32 secret');
    }
    value = (value << 5) | index;
    bits += 5;
    if (bits >= 8) {
      bytes.push((value >>> (bits - 8)) & 0xff);
      bits -= 8;
    }
  }
  return Buffer.from(bytes);
}

function totp(secret, timestamp = Date.now()) {
  const counter = Math.floor(timestamp / 1000 / 30);
  const counterBuffer = Buffer.alloc(8);
  counterBuffer.writeBigUInt64BE(BigInt(counter));
  const digest = crypto
    .createHmac('sha1', base32Decode(secret))
    .update(counterBuffer)
    .digest();
  const offset = digest[digest.length - 1] & 0x0f;
  const binary = (
    ((digest[offset] & 0x7f) << 24)
    | ((digest[offset + 1] & 0xff) << 16)
    | ((digest[offset + 2] & 0xff) << 8)
    | (digest[offset + 3] & 0xff)
  );
  return String(binary % 1_000_000).padStart(6, '0');
}

async function resetOtpUser(request) {
  const headers = basicAuthHeaders(ADMIN_USERNAME, ADMIN_PASSWORD);
  const userUrl = `/api/v1/pdnsadmin/users/${OTP_USERNAME}`;
  const existingResponse = await request.get(userUrl, { headers });

  if (existingResponse.status() === 404) {
    const created = await request.post('/api/v1/pdnsadmin/users', {
      headers,
      data: {
        username: OTP_USERNAME,
        plain_text_password: OTP_PASSWORD,
        email: `${OTP_USERNAME}@example.com`,
        confirmed: true,
        role_name: 'User',
      },
    });
    expect(created.status()).toBe(201);
    return;
  }

  expect(existingResponse.status()).toBe(200);
  const existingUser = await existingResponse.json();
  const reset = await request.put(`/api/v1/pdnsadmin/users/${existingUser.id}`, {
    headers,
    data: {
      username: OTP_USERNAME,
      plain_text_password: OTP_PASSWORD,
      confirmed: true,
      role_name: 'User',
      otp_secret: '',
    },
  });
  expect(reset.status()).toBe(204);
}

async function signIn(page, username, password) {
  await page.goto('/login', { waitUntil: 'networkidle' });
  await page.getByRole('textbox', { name: 'Username' }).fill(username);
  await page.locator('input[name="password"]').fill(password);
  await page.getByRole('button', { name: 'Sign In' }).click();
}

test('cancelled two-factor enrollment refreshes and restarted enrollment requires a generated code', async ({ page, request, consoleAudit }) => {
  await resetOtpUser(request);

  try {
    await page.goto('/logout', { waitUntil: 'networkidle' });
    await signIn(page, OTP_USERNAME, OTP_PASSWORD);
    await expect(page).toHaveURL(/\/dashboard\//);

    await page.goto('/user/profile', { waitUntil: 'networkidle' });
    await page.locator('a[href="#tabs-authentication"]').click();
    await page.evaluate(() => {
      window.otpEnrollmentNoReloadMarker = 'still-the-same-page';
    });

    const toggle = page.locator('#otp_toggle');
    const enrollment = page.locator('#otp_enrollment');
    const tokenInput = page.locator('#otp_confirmation_token');
    await expect(toggle).not.toBeChecked();
    await expect(enrollment).toBeHidden();

    await toggle.click();
    await expect(enrollment).toBeVisible();
    await expect(toggle).not.toBeChecked();
    const cancelledSecret = await page.locator('#otp_secret').inputValue();
    expect(cancelledSecret).toMatch(/^[A-Z2-7]{32}$/);

    await Promise.all([
      page.waitForEvent('framenavigated'),
      page.locator('#otp_cancel_enrollment').click(),
    ]);
    await page.waitForLoadState('networkidle');
    expect(await page.evaluate(() => window.otpEnrollmentNoReloadMarker)).toBeUndefined();

    await page.locator('a[href="#tabs-authentication"]').click();
    await toggle.click();
    await expect(enrollment).toBeVisible();
    await expect(toggle).not.toBeChecked();
    const secret = await page.locator('#otp_secret').inputValue();
    expect(secret).toMatch(/^[A-Z2-7]{32}$/);
    expect(secret).not.toBe(cancelledSecret);
    expect(await page.locator('#qrcode').getAttribute('src'))
      .toMatch(/\/user\/qrcode\?_=\d+/);
    await page.evaluate(() => {
      window.otpEnrollmentNoReloadMarker = 'still-the-same-page';
    });

    const currentToken = totp(secret);
    const wrongToken = currentToken === '000000' ? '000001' : '000000';
    consoleAudit.expectMessage(
      /Failed to load resource: the server responded with a status of 400 \(BAD REQUEST\)/,
      { source: 'console', type: 'error', url: /\/user\/profile$/ },
    );
    await tokenInput.fill(wrongToken);
    await page.locator('#otp_confirm_button').click();
    await expect(page.locator('#otp_enrollment_error')).toBeVisible();
    await expect(enrollment).toBeVisible();
    await expect(toggle).not.toBeChecked();

    await tokenInput.fill(totp(secret));
    await page.locator('#otp_confirm_button').click();
    await expect(enrollment).toBeHidden();
    await expect(toggle).toBeChecked();
    await expect(page.locator('#otp_enabled_status')).toBeVisible();
    await expect.poll(() => page.evaluate(() => window.otpEnrollmentNoReloadMarker))
      .toBe('still-the-same-page');

    await page.goto('/logout', { waitUntil: 'networkidle' });
    await signIn(page, OTP_USERNAME, OTP_PASSWORD);
    await expect(page.locator('input[name="otptoken"]')).toBeVisible();
    await page.locator('input[name="otptoken"]').fill(
      totp(secret, Date.now() + 30_000),
    );
    await page.getByRole('button', { name: 'Verify' }).click();
    await expect(page).toHaveURL(/\/dashboard\//);
  } finally {
    await resetOtpUser(request);
  }
});
