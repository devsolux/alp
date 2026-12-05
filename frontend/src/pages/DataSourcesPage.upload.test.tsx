import { beforeEach, describe, expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({ ingestText: vi.fn(), ingestFiles: vi.fn() }));

vi.mock('../lib/store', () => ({ useAppStore: vi.fn() }));
vi.mock('../lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/api')>()),
  ingestText: api.ingestText,
  ingestFiles: api.ingestFiles,
}));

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

    await expect(submitFiles(files, '  Notes  ', form)).resolves.toBe(true);

    expect(api.ingestFiles).toHaveBeenCalledWith(files, 'Notes');
    expect(form.setResult).toHaveBeenCalledWith('Added 4 chunks from 2 files.');
    expect(form.clear).toHaveBeenCalledOnce();
    expect(form.setError).not.toHaveBeenCalled();
  });

  it('sends no title when the field is blank', async () => {
    api.ingestFiles.mockResolvedValue({ chunks_added: 1 });
    const files = [new File(['a'], 'a.md')];

    await submitFiles(files, '   ', makeForm());

    expect(api.ingestFiles).toHaveBeenCalledWith(files, undefined);
  });

  it('keeps the chosen files and shows the server’s reason when the upload fails', async () => {
    api.ingestFiles.mockRejectedValue(new Error('Unsupported file type: .exe'));
    const form = makeForm();

    await expect(submitFiles([new File(['a'], 'a.exe')], '', form)).resolves.toBe(false);

    expect(form.setError).toHaveBeenCalledWith('Unsupported file type: .exe');
    expect(form.clear).not.toHaveBeenCalled();
    expect(form.setResult).not.toHaveBeenCalled();
  });
});

describe('Data Sources pasted text', () => {
  it('sends the text through the API client, then clears the form', async () => {
    api.ingestText.mockResolvedValue({ chunks_added: 1 });
    const form = makeForm();

    await expect(submitPastedText(' Title ', 'Body', form)).resolves.toBe(true);

    expect(api.ingestText).toHaveBeenCalledWith('Title', 'Body');
    expect(form.setResult).toHaveBeenCalledWith('Added 1 chunk to the knowledge base.');
    expect(form.clear).toHaveBeenCalledOnce();
  });

  it('keeps the text and says what to do when the request fails without a reason', async () => {
    api.ingestText.mockRejectedValue(new Error(''));
    const form = makeForm();

    await expect(submitPastedText('', 'Body', form)).resolves.toBe(false);

    expect(form.setError).toHaveBeenCalledWith(
      'Couldn’t add the text. Check that the ALP server is running, then try again.',
    );
    expect(form.clear).not.toHaveBeenCalled();
  });
});
