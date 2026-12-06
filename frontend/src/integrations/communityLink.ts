import type { MouseEvent } from "react";

export function openCommunityLink(event: MouseEvent<HTMLAnchorElement>, setLinkError: (failed: boolean) => void) {
  const openCommunityPage = (window as Window & {
    electronAPI?: { openCommunityPage?: (url: string) => Promise<void> };
  }).electronAPI?.openCommunityPage;
  const url = event.currentTarget.getAttribute("href");
  if (!openCommunityPage || !url) return;
  event.preventDefault();
  setLinkError(false);
  void openCommunityPage(url).catch(() => setLinkError(true));
}
