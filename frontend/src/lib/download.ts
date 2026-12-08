import { isTauri, saveTextFileOnDesktop } from '@/lib/api';

/**
 * Saves text as a file the person asked for. In a browser it downloads as
 * `fileName`; the desktop app's webview ignores download links, so there the
 * system's Save dialog asks where to put it. Resolves false when the person
 * cancelled the dialog.
 */
export async function saveTextFile(fileName: string, contents: string, type = 'text/plain'): Promise<boolean> {
  if (isTauri()) return saveTextFileOnDesktop(fileName, contents);
  const url = URL.createObjectURL(new Blob([contents], { type: `${type};charset=utf-8` }));
  try {
    const link = document.createElement('a');
    link.href = url;
    link.download = fileName;
    link.rel = 'noopener';
    document.body.appendChild(link);
    link.click();
    link.remove();
  } finally {
    // Revoke after the click has been handled, so the download can start.
    setTimeout(() => URL.revokeObjectURL(url), 0);
  }
  return true;
}
