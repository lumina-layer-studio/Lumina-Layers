"use strict";

const flags = new Set(["--box-guide", "--box-panel", "--box-materials", "--box-stack"]);

function boxLaunchHash(argv) {
  const flag = argv.find(arg => flags.has(arg));
  return flag ? "#" + flag.slice(2) : "";
}

function navigateExistingBoxWindow(contents, argv) {
  const hash = boxLaunchHash(argv);
  if (!hash) return;
  const navigate = () => {
    if (!contents.isDestroyed()) contents.send("box-navigate", hash);
  };
  if (contents.isLoadingMainFrame()) contents.once("did-finish-load", navigate);
  else navigate();
}

module.exports = { boxLaunchHash, navigateExistingBoxWindow };
