// SendBlue posts inbound texts to the address the UI registers, so that
// address must name the server's real route (`/webhooks/sendblue`).
import { describe, expect, it } from 'vitest';

import { sendblueWebhookUrl } from './api';

describe('sendblueWebhookUrl', () => {
  it('points at the server route SendBlue posts to', () => {
    expect(sendblueWebhookUrl('https://abc.ngrok.app')).toBe('https://abc.ngrok.app/webhooks/sendblue');
  });

  it('ignores trailing slashes and surrounding spaces', () => {
    expect(sendblueWebhookUrl('  https://abc.ngrok.app//  ')).toBe('https://abc.ngrok.app/webhooks/sendblue');
  });
});
