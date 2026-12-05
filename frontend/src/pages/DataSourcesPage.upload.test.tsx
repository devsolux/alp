import { beforeEach, describe, expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({ ingestText: vi.fn(), ingestFiles: vi.fn() }));

vi.mock('../lib/store', () => ({ useAppStore: vi.fn() }));
vi.mock('../lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/api')>()),
  ingestText: api.ingestText,
  ingestFiles: api.ingestFiles,
}));

import { translator } from '@/lib/locale';
import { submitFiles, submitPastedText } from './DataSourcesPage';

function makeForm() {
  return { setResult: vi.fn(), setError: vi.fn(), clear: vi.fn() };
}

beforeEach(() => {
  api.ingestText.mockReset();
  api.ingestFiles.mockReset();
});

describe('Data Sources file upload', () => {
  it('sends the files through the API client, then clears the form and file picker', async () => {
    api.ingestFiles.mockResolvedValue({ chunks_added: 4 });
    const files = [new File(['a'], 'a.md'), new File(['b'], 'b.pdf')];
    const form = makeForm();

    await expect(submitFiles(files, '  Notes  ', form, 'en')).resolves.toBe(true);

    expect(api.ingestFiles).toHaveBeenCalledWith(files, 'Notes');
    expect(form.setResult).toHaveBeenCalledWith('Added 4 chunks from 2 files.');
    expect(form.clear).toHaveBeenCalledOnce();
    expect(form.setError).not.toHaveBeenCalled();
  });

  it('sends no title when the field is blank', async () => {
    api.ingestFiles.mockResolvedValue({ chunks_added: 1 });
    const files = [new File(['a'], 'a.md')];

    await submitFiles(files, '   ', makeForm(), 'en');

    expect(api.ingestFiles).toHaveBeenCalledWith(files, undefined);
  });

  it('keeps the chosen files and shows the server’s reason when the upload fails', async () => {
    api.ingestFiles.mockRejectedValue(new Error('Unsupported file type: .exe'));
    const form = makeForm();

    await expect(submitFiles([new File(['a'], 'a.exe')], '', form, 'en')).resolves.toBe(false);

    expect(form.setError).toHaveBeenCalledWith('Unsupported file type: .exe');
    expect(form.clear).not.toHaveBeenCalled();
    expect(form.setResult).not.toHaveBeenCalled();
  });

  // Regression: the counts were pluralised by appending "s" and printed
  // without locale formatting, so every language read "Added 1234 chunks".
  it.each([
    ['en', 1, 1, 'Added 1 chunk from 1 file.'],
    ['en', 1, 3, 'Added 1 chunk from 3 files.'],
    ['en', 4, 1, 'Added 4 chunks from 1 file.'],
  ] as const)('picks the %s sentence for %i chunks from %i files', async (locale, chunks, fileCount, expected) => {
    api.ingestFiles.mockResolvedValue({ chunks_added: chunks });
    const form = makeForm();

    await submitFiles(Array.from({ length: fileCount }, (_, i) => new File(['a'], `${i}.md`)), '', form, locale);

    expect(form.setResult).toHaveBeenCalledWith(expected);
  });

  it('formats the counts and chooses the plural forms for the person’s language', async () => {
    api.ingestFiles.mockResolvedValue({ chunks_added: 1234 });
    const de = makeForm();
    await submitFiles([new File(['a'], 'a.md')], '', de, 'de');
    expect(de.setResult).toHaveBeenCalledWith(
      translator('de')('Added {1} chunks from {2} file.', { 1: 1234, 2: 1 }),
    );
    expect(de.setResult.mock.calls[0][0]).toContain('1.234');

    // French uses the singular for zero.
    api.ingestFiles.mockResolvedValue({ chunks_added: 0 });
    const fr = makeForm();
    await submitFiles([new File(['a'], 'a.md'), new File(['b'], 'b.md')], '', fr, 'fr');
    expect(fr.setResult).toHaveBeenCalledWith(
      translator('fr')('Added {1} chunk from {2} files.', { 1: 0, 2: 2 }),
    );
  });

  it('says what to do in the person’s language when the upload fails without a reason', async () => {
    api.ingestFiles.mockRejectedValue(new Error(''));
    const form = makeForm();

    await submitFiles([new File(['a'], 'a.md')], '', form, 'de');

    expect(form.setError).toHaveBeenCalledWith(translator('de')(
      'Couldn’t upload the files. Check that they are .txt, .md, .pdf, .docx or .csv, then try again.',
    ));
  });
});

describe('Data Sources pasted text', () => {
  it('sends the text through the API client, then clears the form', async () => {
    api.ingestText.mockResolvedValue({ chunks_added: 1 });
    const form = makeForm();

    await expect(submitPastedText(' Title ', 'Body', form, 'en')).resolves.toBe(true);

    expect(api.ingestText).toHaveBeenCalledWith('Title', 'Body');
    expect(form.setResult).toHaveBeenCalledWith('Added 1 chunk to the knowledge base.');
    expect(form.clear).toHaveBeenCalledOnce();
  });

  it('keeps the text and says what to do when the request fails without a reason', async () => {
    api.ingestText.mockRejectedValue(new Error(''));
    const form = makeForm();

    await expect(submitPastedText('', 'Body', form, 'en')).resolves.toBe(false);

    expect(form.setError).toHaveBeenCalledWith(
      'Couldn’t add the text. Check that the ALP server is running, then try again.',
    );
    expect(form.clear).not.toHaveBeenCalled();
  });

  it('counts the chunks with the language’s plural rules and number format', async () => {
    api.ingestText.mockResolvedValue({ chunks_added: 21 });
    const ru = makeForm();
    await submitPastedText('', 'Body', ru, 'ru');
    // Russian uses the singular form for 21.
    expect(ru.setResult).toHaveBeenCalledWith(
      translator('ru')('Added {1} chunk to the knowledge base.', { 1: 21 }),
    );

    api.ingestText.mockResolvedValue({ chunks_added: 12000 });
    const de = makeForm();
    await submitPastedText('', 'Body', de, 'de');
    expect(de.setResult.mock.calls[0][0]).toContain('12.000');
  });
});
