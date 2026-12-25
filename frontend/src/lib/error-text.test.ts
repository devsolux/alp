import { describe, expect, it } from 'vitest';
import { errorText } from '@/lib/error-text';
import { translator } from '@/lib/locale';

const de = translator('de');
const ar = translator('ar');

describe('errorText', () => {
  it('translates ALP’s own messages, with the status the API client adds', () => {
    expect(errorText(new Error('Couldn’t load the team'), de)).toBe('Das Team konnte nicht geladen werden');
    expect(errorText(new Error('Couldn’t load the team (HTTP 503)'), de)).toBe(
      'Das Team konnte nicht geladen werden (HTTP 503)',
    );
    expect(errorText('Sync failed: 503', de)).toBe('Synchronisierung fehlgeschlagen (HTTP 503)');
    expect(
      errorText('Couldn’t add the text (HTTP 502). Check that the ALP server is running, then try again.', de),
    ).toBe('Der Text konnte nicht hinzugefügt werden (HTTP 502). Prüfe, ob der ALP-Server läuft, und versuche es erneut.');
  });

  it('keeps the reason a server sent behind the translated message', () => {
    expect(errorText(new Error('Failed to load model: out of memory'), de)).toBe(
      'Das Modell konnte nicht geladen werden: out of memory',
    );
    expect(errorText(new Error('Failed to load model: out of memory'), ar)).toContain('out of memory');
  });

  it('shows text from elsewhere as it came', () => {
    expect(errorText(new Error('invalid_auth: the token was revoked'), de)).toBe('invalid_auth: the token was revoked');
    expect(errorText('مرفوض', de)).toBe('مرفوض');
  });

  it('uses the fallback for an error that says nothing', () => {
    expect(errorText(new Error(''), de)).toBe(de('Something went wrong. Try again.'));
    expect(errorText(undefined, de, 'Ersatz')).toBe('Ersatz');
    expect(errorText({ status: 500 }, de, 'Ersatz')).toBe('Ersatz');
  });
});
