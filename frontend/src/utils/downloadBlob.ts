// The browser can resolve an anchor's Blob URL after click() has returned.
const DOWNLOAD_URL_LIFETIME_MS = 60_000;

export function downloadBlob(blob: Blob, filename: string): "download-started" {
  const anchor = document.createElement("a");
  anchor.download = filename;
  anchor.style.display = "none";
  const url = URL.createObjectURL(blob);
  try {
    anchor.href = url;
    document.body.appendChild(anchor);
    anchor.click();
  } catch (error) {
    URL.revokeObjectURL(url);
    throw error;
  } finally {
    anchor.remove();
  }
  window.setTimeout(() => URL.revokeObjectURL(url), DOWNLOAD_URL_LIFETIME_MS);
  return "download-started";
}
