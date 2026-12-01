import { Blob as NodeBlob, resolveObjectURL } from 'node:buffer';
import { URL as NodeURL } from 'node:url';
import { afterEach, expect, it, vi } from 'vitest';
import { saveGeneratedFile } from '../utils/saveGeneratedFile';

afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });
it('uses native bytes and preserves canceled versus saved', async () => {
  const save = vi.fn().mockResolvedValue({ status: 'canceled' });
  vi.stubGlobal('electronAPI', { saveGeneratedFile: save });
  const blob = new Blob(['{}'], { type: 'application/json' });
  expect(await saveGeneratedFile(blob, 'art.lumina.json', 'project')).toBe('canceled');
  expect(save.mock.calls[0][0]).toMatchObject({ filename: 'art.lumina.json', purpose: 'project' });
  save.mockResolvedValue({ status: 'saved' });
  expect(await saveGeneratedFile(blob, 'art.lumina.json', 'project')).toBe('saved');
});
it('surfaces native errors and limits before sending', async () => {
  const save = vi.fn().mockResolvedValue({ status: 'error', code: 'write-failed' });
  vi.stubGlobal('electronAPI', { saveGeneratedFile: save });
  await expect(saveGeneratedFile(new Blob(['x']), 'x.png', 'screenshot')).rejects.toThrow('file_save_failed');
  const large = new Blob(['x']);
  Object.defineProperty(large, 'size', { value: 128 * 1024 * 1024 + 1 });
  await expect(saveGeneratedFile(large, 'x.png', 'screenshot')).rejects.toThrow('file_save_too_large');
  expect(save).toHaveBeenCalledTimes(1);
});
it.each(['web', 'legacy desktop', 'above the desktop IPC limit'])('keeps a %s download readable for a delayed consumer, then releases it', async (platform) => {
  vi.useFakeTimers();
  vi.stubGlobal('Blob', NodeBlob);
  vi.stubGlobal('URL', NodeURL);
  const save = vi.fn();
  vi.stubGlobal('electronAPI', platform === 'web' ? undefined : {
    saveGeneratedFile: save,
    supportsGeneratedSvgSave: platform === 'above the desktop IPC limit',
  });
  const svg = '<svg xmlns="http://www.w3.org/2000/svg"/>';
  const padding = platform === 'above the desktop IPC limit'
    ? Array<Blob>(128).fill(new Blob([' '.repeat(1024 * 1024)]))
    : [];
  const file = new Blob([...padding, svg], { type: 'image/svg+xml' });
  let downloadUrl = '';
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
    expect(this.isConnected).toBe(true);
    expect(this.download).toBe('vectorized.svg');
    downloadUrl = this.href;
  });
  try {
    expect(await saveGeneratedFile(file, 'vectorized.svg', 'svg')).toBe('download-started');
    vi.advanceTimersByTime(5_000);
    const downloaded = resolveObjectURL(downloadUrl);
    expect(downloaded?.size).toBe(file.size);
    expect(await downloaded?.slice(-svg.length).text()).toBe(svg);
    expect(save).not.toHaveBeenCalled();
    expect(click).toHaveBeenCalledOnce();
    expect(document.querySelector('a[download]')).toBeNull();
    vi.runAllTimers();
    expect(resolveObjectURL(downloadUrl)).toBeUndefined();
  } finally {
    if (downloadUrl) NodeURL.revokeObjectURL(downloadUrl);
  }
});

it('releases a failed browser download immediately', async () => {
  vi.stubGlobal('Blob', NodeBlob);
  vi.stubGlobal('URL', NodeURL);
  vi.stubGlobal('electronAPI', undefined);
  let url = '';
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
    url = this.href;
    throw new Error('Browser refused the download');
  });
  try {
    await expect(saveGeneratedFile(new Blob(['png']), 'card.png', 'share-card')).rejects.toThrow('Browser refused');
    expect(url).toMatch(/^blob:/);
    expect(resolveObjectURL(url)).toBeUndefined();
    expect(document.querySelector('a[download]')).toBeNull();
  } finally {
    if (url) NodeURL.revokeObjectURL(url);
  }
});
