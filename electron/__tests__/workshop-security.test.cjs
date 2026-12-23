const { describe, it } = require("node:test");
const assert = require("node:assert/strict");

const {
  createWorkshopSessionToken,
  isAllowedWorkshopDownload,
  isAllowedWorkshopIpcSender,
  isAllowedWorkshopPermission,
  isAllowedWorkshopPopup,
  isAllowedWorkshopRequest,
  isAllowedWikiUrl,
  isWorkshopFrameProcessIsolated,
  resolveCommunityPageUrl,
  resolveWorkshopRuntimeRequest,
  shouldBlockWorkshopNavigation,
  shouldBlockWorkshopRedirect,
  shouldRetryFrontendLoad,
} = require("../workshop-security.cjs");

const HOST_URL = "http://127.0.0.1:4174/";
const MODULE_URL =
  "lumina-workshop://fixture.hello/1.0.0/ui/index.html";
const WIKI_ZH_URL =
  "https://wiki.luminastudio.com.cn/zh/docs/reference/converter-basic/source-type/#anchor";
const WIKI_EN_URL =
  "https://wiki.luminastudio.com.cn/en/docs/reference/converter-basic/source-type/";

describe("Workshop desktop runtime security", () => {
  it("creates a unique non-empty per-launch token", () => {
    const first = createWorkshopSessionToken();
    const second = createWorkshopSessionToken();
    assert.match(first, /^[A-Za-z0-9_-]{43}$/);
    assert.notEqual(first, second);
  });

  it("resolves only a canonical module runtime URL", () => {
    assert.deepEqual(resolveWorkshopRuntimeRequest(MODULE_URL), {
      moduleId: "fixture.hello",
      version: "1.0.0",
      backendUrl:
        "http://127.0.0.1:8000/api/workshop/v1/modules/" +
        "fixture.hello/1.0.0/runtime",
    });
    for (const invalid of [
      "lumina-workshop://fixture.hello/1.0.0/ui/other.html",
      "lumina-workshop://fixture.hello/%2F/ui/index.html",
      "lumina-workshop://fixture.hello/1.0.0/ui/index.html?token=x",
      "lumina-workshop://Fixture.Hello/1.0.0/ui/index.html",
      "lumina-workshop://fixture.hello@evil/1.0.0/ui/index.html",
      "https://fixture.hello/1.0.0/ui/index.html",
    ]) {
      assert.equal(resolveWorkshopRuntimeRequest(invalid), null);
    }
  });

  it("blocks network requests initiated by an opaque module origin", () => {
    assert.equal(
      isAllowedWorkshopRequest({
        initiator: "null",
        frameUrl: MODULE_URL,
        resourceType: "fetch",
        url: "https://example.com/collect",
      }),
      false,
    );
    assert.equal(
      isAllowedWorkshopRequest({
        initiator: "null",
        frameUrl: MODULE_URL,
        resourceType: "webSocket",
        url: "wss://example.com/socket",
      }),
      false,
    );
  });

  it("allows the host to create a module frame but blocks module navigation", () => {
    assert.equal(
      isAllowedWorkshopRequest({
        initiator: HOST_URL,
        frameUrl: HOST_URL,
        resourceType: "subFrame",
        url: MODULE_URL,
      }),
      true,
    );
    assert.equal(
      isAllowedWorkshopRequest({
        initiator: HOST_URL,
        frameUrl: MODULE_URL,
        resourceType: "subFrame",
        url: MODULE_URL,
      }),
      true,
    );
    assert.equal(
      isAllowedWorkshopRequest({
        initiator: null,
        frameUrl: "about:blank",
        parentFrameUrl: HOST_URL,
        resourceType: "subFrame",
        url: MODULE_URL,
      }),
      true,
    );
    assert.equal(
      isAllowedWorkshopRequest({
        initiator: "null",
        frameUrl: MODULE_URL,
        resourceType: "subFrame",
        url: MODULE_URL,
      }),
      false,
    );
    assert.equal(
      isAllowedWorkshopRequest({
        initiator: "null",
        frameUrl: MODULE_URL,
        resourceType: "subFrame",
        url: "lumina-workshop://other.module/1.0.0/ui/index.html",
      }),
      false,
    );
  });

  it("retries only a failed top-level host frontend load", () => {
    assert.equal(
      shouldRetryFrontendLoad({
        isMainFrame: true,
        validatedUrl: HOST_URL,
      }),
      true,
    );
    assert.equal(
      shouldRetryFrontendLoad({
        isMainFrame: false,
        validatedUrl: MODULE_URL,
      }),
      false,
    );
    assert.equal(
      shouldRetryFrontendLoad({
        isMainFrame: true,
        validatedUrl: MODULE_URL,
      }),
      false,
    );
  });

  it("allows only explicit non-network worker and media resources", () => {
    for (const [resourceType, url] of [
      ["worker", "blob:null/9fcd0b53-69a4-4d35-97ca-a19d61bc9c40"],
      ["worker", "data:text/javascript,self.close()"],
      ["image", "data:image/png;base64,AA=="],
      ["media", "blob:null/media"],
      ["font", "data:font/woff2;base64,AA=="],
    ]) {
      assert.equal(
        isAllowedWorkshopRequest({
          initiator: "null",
          frameUrl: MODULE_URL,
          resourceType,
          url,
        }),
        true,
      );
    }
    assert.equal(
      isAllowedWorkshopRequest({
        initiator: "null",
        frameUrl: MODULE_URL,
        resourceType: "other",
        url: "blob:null/download",
      }),
      false,
    );
    assert.equal(
      isAllowedWorkshopRequest({
        initiator: "null",
        frameUrl: MODULE_URL,
        resourceType: "mainFrame",
        url: "data:text/html,escaped",
      }),
      false,
    );
  });

  it("fails closed when a renderer request has no frame identity", () => {
    assert.equal(
      isAllowedWorkshopRequest({
        initiator: "null",
        frameUrl: null,
        resourceType: "fetch",
        url: "https://example.com/collect",
      }),
      false,
    );
    assert.equal(
      isAllowedWorkshopRequest({
        initiator: null,
        frameUrl: null,
        resourceType: "subFrame",
        url: MODULE_URL,
      }),
      false,
    );
  });

  it("leaves ordinary host-frame requests unaffected", () => {
    assert.equal(
      isAllowedWorkshopRequest({
        initiator: HOST_URL,
        frameUrl: HOST_URL,
        resourceType: "xhr",
        url: "http://127.0.0.1:8000/api/health",
      }),
      true,
    );
    assert.equal(
      isAllowedWorkshopRequest({
        initiator: null,
        frameUrl: null,
        resourceType: "mainFrame",
        url: HOST_URL,
      }),
      true,
    );
  });

  it("allows only the exact loopback runtime for trusted main-process proxying", () => {
    assert.equal(
      isAllowedWorkshopRequest({
        initiator: null,
        frameUrl: null,
        resourceType: "other",
        trustedInternal: true,
        url:
          "http://127.0.0.1:8000/api/workshop/v1/modules/" +
          "fixture.hello/1.0.0/runtime",
      }),
      true,
    );
    assert.equal(
      isAllowedWorkshopRequest({
        initiator: null,
        frameUrl: null,
        resourceType: "other",
        trustedInternal: true,
        url: "http://127.0.0.1:8000/api/health",
      }),
      false,
    );
    assert.equal(
      isAllowedWorkshopRequest({
        initiator: null,
        frameUrl: null,
        method: "GET",
        resourceType: "other",
        trustedInternal: true,
        url:
          "http://127.0.0.1:8000/api/system/machine-registry/bed-model" +
          "?device_profile_id=OrcaSlicer%3Abbl%3Abambu-lab-h2d%3A0.4",
      }),
      true,
    );
    for (const url of [
      "http://127.0.0.1:8000/api/system/machine-registry/bed-model",
      "http://127.0.0.1:8000/api/system/machine-registry/bed-model?device_profile_id=../bed.stl",
      "http://127.0.0.1:8000/api/system/machine-registry/bed-model?device_profile_id=valid&other=1",
      "http://127.0.0.1:8001/api/system/machine-registry/bed-model?device_profile_id=valid",
    ]) {
      assert.equal(
        isAllowedWorkshopRequest({
          initiator: null,
          frameUrl: null,
          method: "GET",
          resourceType: "other",
          trustedInternal: true,
          url,
        }),
        false,
      );
    }
  });

  it("blocks module navigation and redirect escape paths", () => {
    assert.equal(
      shouldBlockWorkshopNavigation({
        frameUrl: MODULE_URL,
        initiatorUrl: "null",
        targetUrl: "https://example.com",
        isMainFrame: false,
      }),
      true,
    );
    assert.equal(
      shouldBlockWorkshopNavigation({
        frameUrl: "about:blank",
        initiatorUrl: HOST_URL,
        targetUrl: MODULE_URL,
        isMainFrame: false,
      }),
      false,
    );
    assert.equal(
      shouldBlockWorkshopRedirect({
        frameUrl: MODULE_URL,
        targetUrl: "data:text/html,redirect",
      }),
      true,
    );
  });

  it("opens only the configured contribution pages and still denies anonymous popups to them", () => {
    const root = "https://registry.example/community/";
    const server = root + "api/material-registry/v1";
    for (const route of ["#/submissions", "#/luts"]) {
      const targetUrl = root + route;
      assert.equal(resolveCommunityPageUrl(targetUrl, server), targetUrl);
      assert.equal(isAllowedWorkshopPopup({ openerUrl: null, targetUrl }), false);
    }
    for (const target of [
      root + "#/submissions?x=1", root + "#/luts/extra", root + "#/evil",
      root + "?x=1#/submissions", "https://registry.example/#/luts",
      "https://example.com/community/#/submissions", "https://user@registry.example/community/#/luts",
      "http://registry.example/community/#/submissions",
    ]) {
      assert.equal(resolveCommunityPageUrl(target, server), null, target);
    }
  });

  it("rejects community pages when the contribution registry is the read-only mirror", () => {
    for (const host of ["materials.luminastudio.com.cn", "MATERIALS.LUMINASTUDIO.COM.CN.:8443"]) {
      const root = `https://${host}/`;
      for (const route of ["#/submissions", "#/luts"]) {
        assert.equal(resolveCommunityPageUrl(root + route, root + "api/material-registry/v1"), null);
      }
    }
  });

  it("denies module popups, permissions, and downloads", () => {
    assert.equal(
      isAllowedWorkshopPopup({
        openerUrl: MODULE_URL,
        targetUrl: "https://example.com",
      }),
      false,
    );
    assert.equal(
      isAllowedWorkshopPopup({
        openerUrl: null,
        targetUrl: WIKI_ZH_URL,
      }),
      false,
    );
    assert.equal(
      isAllowedWorkshopPermission({
        frameUrl: MODULE_URL,
        requestingOrigin: "null",
      }),
      false,
    );
    assert.equal(
      isAllowedWorkshopDownload({
        frameUrl: MODULE_URL,
        url: "blob:null/download",
      }),
      false,
    );
    assert.equal(
      isAllowedWorkshopDownload({
        frameUrl: HOST_URL,
        url: "blob:null/download",
      }),
      false,
    );
  });

  it("allows only same-origin host blobs alongside ordinary file downloads", () => {
    assert.equal(isAllowedWorkshopDownload({
      frameUrl: HOST_URL,
      url: `blob:${new URL(HOST_URL).origin}/svg-result`,
    }), true);
    for (const url of ["blob:null/result", "blob:http://127.0.0.1:9000/result", "blob:https://example.com/result"]) {
      assert.equal(isAllowedWorkshopDownload({ frameUrl: HOST_URL, url }), false);
    }
    assert.equal(isAllowedWorkshopDownload({
      frameUrl: "file:///app/index.html", url: "blob:null/result",
    }), false);
  });

  it("allows Workshop IPC only from the trusted host frame", () => {
    assert.equal(isAllowedWorkshopIpcSender(HOST_URL), true);
    assert.equal(isAllowedWorkshopIpcSender(MODULE_URL), false);
    assert.equal(isAllowedWorkshopIpcSender("null"), false);
    assert.equal(
      isAllowedWorkshopIpcSender("https://example.com/"),
      false,
    );
  });

  it("allows only official HTTPS Wiki documentation URLs", () => {
    assert.equal(isAllowedWikiUrl(WIKI_ZH_URL), true);
    assert.equal(isAllowedWikiUrl(WIKI_EN_URL), true);
    for (const invalid of [
      "http://wiki.luminastudio.com.cn/zh/docs/reference/converter-basic/source-type/",
      "https://evil.example/zh/docs/reference/converter-basic/source-type/",
      "https://wiki.luminastudio.com.cn/zh/",
      "https://wiki.luminastudio.com.cn/zh/docs/../admin/",
      "https://user:pass@wiki.luminastudio.com.cn/zh/docs/reference/",
      "https://wiki.luminastudio.com.cn:8443/zh/docs/reference/",
      "",
      null,
    ]) {
      assert.equal(isAllowedWikiUrl(invalid), false, String(invalid));
    }
  });

  it("requires the real main window and main frame for Wiki IPC", () => {
    const { isTrustedMainFrameSender } = require("../generated-file-directory.cjs");
    const mainFrame = { url: HOST_URL };
    const webContents = { mainFrame };
    const window = { webContents };
    assert.equal(isTrustedMainFrameSender({ sender: webContents, senderFrame: mainFrame }, window, HOST_URL), true);
    assert.equal(isTrustedMainFrameSender({ sender: webContents, senderFrame: { url: HOST_URL } }, window, HOST_URL), false);
    assert.equal(isTrustedMainFrameSender({ sender: { mainFrame }, senderFrame: mainFrame }, window, HOST_URL), false);
    assert.equal(isTrustedMainFrameSender({ sender: webContents, senderFrame: mainFrame }, window, "http://127.0.0.1:8000/"), false);
  });

  it("requires a distinct renderer process for the module frame", () => {
    assert.equal(isWorkshopFrameProcessIsolated(41, 42), true);
    assert.equal(isWorkshopFrameProcessIsolated(41, 41), false);
    assert.equal(isWorkshopFrameProcessIsolated(41, null), false);
  });
});
