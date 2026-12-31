"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const vm = require("node:vm");
const { EventEmitter } = require("node:events");
const { createRequire } = require("node:module");
const mainPath = path.join(__dirname, "../main.cjs");
const nativeRequire = createRequire(mainPath);

async function until(check) {
  const deadline = Date.now() + 2000;
  while (!check()) {
    assert.ok(Date.now() < deadline, "desktop must reach the expected state");
    await new Promise(resolve => setImmediate(resolve));
  }
}

async function fixture(t, platform, mode = "healthy", prepareUserData = () => {}, {
  pythonPaths,
  argv = ["electron"],
  contributionServer = "https://dan5.shmx.top/api/material-registry/v1",
} = {}) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "lumina-source-desktop-"));
  prepareUserData(root);
  const windows = [], children = [], dialogs = [], errors = [], commands = [], signals = [];
  const externalUrls = [];
  const timers = new Set();
  const ipcMain = new EventEmitter();
  const ipcHandlers = new Map();
  const nativeTheme = { themeSource: "system" };
  let applicationMenu;
  ipcMain.handle = (channel, handler) => { ipcHandlers.set(channel, handler); };
  ipcMain.removeHandler = channel => ipcHandlers.delete(channel);
  const event = () => ({ defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } });
  const app = new EventEmitter();
  Object.assign(app, {
    getPath: () => root, requestSingleInstanceLock(data) { this.lockData = data; return true; },
    whenReady: () => Promise.resolve(), getVersion: () => "2.0.0", setName() {}, setAboutPanelOptions() {},
    quit() {
      const before = event();
      this.emit("before-quit", before);
      if (before.defaultPrevented) return;
      this.closingForQuit = true;
      for (const window of windows.filter(w => !w.isDestroyed())) window.close();
      this.closingForQuit = false;
      this.emit("will-quit", event());
      this.quitted = true;
    },
  });
  class Window extends EventEmitter {
    constructor(options) {
      super(); this.options = options; windows.push(this);
      this.webContents = new EventEmitter();
      this.webContents.setWindowOpenHandler = () => {};
      this.webContents.mainFrame = {};
      this.webContents.zoomFactor = options.webPreferences?.zoomFactor ?? 1;
      this.webContents.getZoomFactor = () => this.webContents.zoomFactor;
      this.webContents.setZoomFactor = factor => { this.webContents.zoomFactor = factor; };
      this.webContents.send = () => {};
    }
    loadURL(url) { this.loadedUrl = url; this.webContents.mainFrame.url = new URL(url).href; return Promise.resolve(); }
    loadFile() { return Promise.resolve(); }
    focus() {}
    getBounds() { return { x: this.options.x, y: this.options.y, width: this.options.width, height: this.options.height }; }
    setMinimumSize(width, height) { this.minimumSize = { width, height }; }
    setBounds(bounds) { Object.assign(this.options, bounds); }
    isMaximized() { return Boolean(this.maximized); }
    isMinimized() { return false; }
    isFullScreen() { return false; }
    maximize() { this.maximized = true; this.show(); }
    show() { this.visible = true; this.emit('show'); }
    isVisible() { return !!this.visible; }
    isDestroyed() { return Boolean(this.destroyed); }
    setTitleBarOverlay(overlay) { (this.overlays ??= []).push(overlay); }
    close() {
      const closing = event();
      this.emit("close", closing);
      if (!closing.defaultPrevented) {
        this.destroyed = true; this.emit("closed");
        if (!app.closingForQuit && windows.every(w => w.isDestroyed())) app.emit("window-all-closed");
      }
    }
  }
  const defaultSession = new EventEmitter();
  Object.assign(defaultSession, {
    webRequest: { onBeforeRequest() {} }, setPermissionRequestHandler() {}, setPermissionCheckHandler() {},
  });
  // A 1920x1080 screen at 100% system scaling with a 48 px taskbar.
  const display = {
    bounds: { x: 0, y: 0, width: 1920, height: 1080 },
    size: { width: 1920, height: 1080 },
    workArea: { x: 0, y: 0, width: 1920, height: 1032 },
  };
  const screen = new EventEmitter();
  screen.getPrimaryDisplay = () => display;
  screen.getDisplayMatching = () => display;
  const healthRequests = [];
  let keychainProbes = 0;
  const modules = {
    electron: {
      shell: { async openExternal(url) { externalUrls.push(url); } },
      app, BrowserWindow: Window, ipcMain, nativeTheme, Menu: { setApplicationMenu(menu) { applicationMenu = menu; }, buildFromTemplate: template => template }, screen,
      safeStorage: { isEncryptionAvailable() { keychainProbes += 1; return false; } },
      dialog: {
        showErrorBox(...args) { errors.push(args); },
        showMessageBox(_window, options) { return new Promise(resolve => dialogs.push({ options, resolve })); },
      },
      protocol: { registerSchemesAsPrivileged() {}, handle() {} },
      session: { defaultSession },
      net: {
        async fetch() { throw new Error("net::ERR_BLOCKED_BY_CLIENT"); },
      },
      webFrameMain: {},
    },
    "./backend-endpoint.cjs": {
      ...nativeRequire("./backend-endpoint.cjs"),
      assertPortsAvailable: async () => {},
      async readCommunityServerConfiguration(port) {
        assert.equal(port, 8001);
        return contributionServer;
      },
      selectBackendEndpoint: async (options) => {
        if (mode === "port-busy") throw new Error("port_in_use");
        return { port: 8001, origin: "http://127.0.0.1:8001", healthUrl: "http://127.0.0.1:8001/api/health", instanceId: "source-test", previousPort: null, previousOrigin: null };
      },
    },
    child_process: {
      spawn(command, args, options) {
        const child = new EventEmitter();
        Object.assign(child, { command, args, options, stdout: new EventEmitter(), stderr: new EventEmitter(),
          pid: 24680 + children.length, exitCode: null, signalCode: null, killed: false });
        children.push(child);
        queueMicrotask(() => child.emit("spawn"));
        return child;
      },
      execSync(command) { commands.push(command); return "node\n"; },
    },
    http: { get(_url, callback) {
      const request = new EventEmitter();
      request.setTimeout = () => {}; request.destroy = () => {};
      healthRequests.push({ request, callback });
      return request;
    } },
    net: { connect(_port, _host, connected) {
      const socket = new EventEmitter();
      socket.destroy = () => {}; socket.setTimeout = () => {};
      queueMicrotask(connected);
      return socket;
    } },
    fs: {
      ...fs,
      existsSync(file) {
        if (pythonPaths && /^python(?:3|\.exe)?$/.test(path.basename(file))) {
          return pythonPaths.includes(file);
        }
        return fs.existsSync(file);
      },
      createWriteStream: () => ({ write() {} }),
    },
  };
  t.after(() => {
    for (const timer of timers) clearTimeout(timer);
    for (const child of children) { child.exitCode = 0; child.emit("exit", 0); }
    fs.rmSync(root, { recursive: true, force: true });
  });
  vm.runInNewContext(fs.readFileSync(mainPath, "utf8"), {
    require: name => modules[name] || nativeRequire(name),
    __dirname: path.dirname(mainPath), console: { log() {} }, URL, Response, Headers, AbortSignal,
    setTimeout(callback, delay) { const timer = setTimeout(callback, delay); timers.add(timer); return timer; },
    clearTimeout,
    process: { platform, argv, env: { LOCALAPPDATA: path.join(root, "Local"), LUMINA_MATERIAL_REGISTRY_URL: "https://custom.example/materials" },
      kill(pid, signal) { signals.push({ pid, signal }); } },
  }, { filename: mainPath });
  await until(() => healthRequests.length || app.quitted);
  if (platform === "darwin") {
    assert.equal(keychainProbes, 0, "macOS startup must never probe safeStorage before Studio opens");
  }
  const mainWindow = () => windows.find(w => w.options.title === "Lumina Studio 2");
  return { app, children, dialogs, errors, commands, signals, ipcMain, ipcHandlers, nativeTheme, mainWindow, externalUrls, healthRequests,
    menu: () => applicationMenu,
    portStatePath: path.join(root, "backend-port.json"),
    interfaceScalePath: path.join(root, "interface-scale.json"),
    async healthy() {
      const response = new EventEmitter();
      Object.assign(response, { statusCode: 200, headers: { "content-type": "application/json" } });
      healthRequests.at(-1).callback(response);
      response.emit("data", Buffer.from(JSON.stringify({ status: "ok", service: "lumina-studio", desktop_instance_id: "source-test" })));
      response.emit("end");
      await until(mainWindow);
      mainWindow().emit("ready-to-show");
      const splash = windows.find(w => w.options.webPreferences?.preload?.endsWith('splash-preload.cjs'));
      assert.equal(mainWindow().visible, undefined, 'main stays hidden until Studio finishes its own animation');
      ipcMain.emit('studio-splash-finished', { sender: splash.webContents, senderFrame: splash.webContents.mainFrame });
      await until(() => mainWindow().visible);
    },
  };
}

test('an existing Studio opens the requested file once when Electron groups switches before their values', async t => {
  const primary = await fixture(t, 'darwin');
  await primary.healthy();
  const file = path.join(path.dirname(primary.portStatePath), 'Mosaic example.lum');
  const bytes = Buffer.from([0x50, 0x4b, 0x03, 0x04]);
  fs.writeFileSync(file, bytes);
  const id = 'second-project';
  const secondary = await fixture(t, 'darwin', 'healthy', undefined, {
    argv: ['electron', '--open-project', file, '--project-request-id', id],
  });
  const contents = primary.mainWindow().webContents;
  const opened = [];
  contents.send = (channel, value) => { if (channel === 'project-open') opened.push(value); };
  await primary.ipcHandlers.get('projects-ready')({ sender: contents, senderFrame: contents.mainFrame });
  const forwarded = ['electron', '--open-project', '--project-request-id', '--original-process-start-time=42', file, id];
  primary.app.emit('second-instance', {}, forwarded, path.dirname(file), secondary.app.lockData);
  await until(() => opened.length);
  assert.equal(opened.length, 1);
  assert.equal(opened[0].state, 'opening', opened[0].error);
  assert.equal(opened[0].requestId, id);
  assert.equal(opened[0].result.path, file);
  assert.deepEqual(opened[0].result.bytes, bytes);
});

test('macOS installs a menu during startup and accepts state only from its trusted main frame', async t => {
  const f = await fixture(t, 'darwin');
  const item = id => f.menu().flatMap(entry => entry.submenu).find(entry => entry.id === id);
  assert.equal(item('settings').enabled, false);
  await f.healthy();
  const contents = f.mainWindow().webContents;
  const payload = { commands: { settings: true } };
  f.ipcMain.emit('application-menu-state', { sender: contents, senderFrame: { url: contents.mainFrame.url } }, payload);
  assert.equal(item('settings').enabled, false);
  f.ipcMain.emit('application-menu-state', { sender: contents, senderFrame: contents.mainFrame }, payload);
  assert.equal(item('settings').enabled, true);
  contents.emit('did-start-navigation', {}, 'http://127.0.0.1:4174/', false, false);
  assert.equal(item('settings').enabled, true);
  contents.emit('did-start-navigation', {}, 'http://127.0.0.1:4174/', false, true);
  assert.equal(item('settings').enabled, true, 'a canceled unload keeps the live menu');
  contents.emit('did-navigate', {}, 'http://127.0.0.1:4174/');
  assert.equal(item('settings').enabled, false);
});

for (const platform of ['darwin', 'win32', 'linux']) {
test(`a dirty renderer reload on ${platform} waits for save/discard and cancellation keeps the page`, async t => {
  const f = await fixture(t, platform);
  await f.healthy();
  const contents = f.mainWindow().webContents;
  const sender = { sender: contents, senderFrame: contents.mainFrame };
  const sent = [];
  contents.send = (...args) => sent.push(args);
  let reloads = 0;
  contents.reload = () => { reloads++; };
  await f.ipcHandlers.get('projects-ready')(sender);
  await f.ipcHandlers.get('projects-dirty')(sender, true);
  const blocked = { preventDefault: () => assert.fail('the unapproved navigation must stay blocked') };
  contents.emit('will-prevent-unload', blocked);
  assert.equal(reloads, 0);
  await f.ipcHandlers.get('projects-close-answer')(sender, sent.at(-1)[1], false);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(reloads, 0);
  contents.emit('will-prevent-unload', blocked);
  await f.ipcHandlers.get('projects-close-answer')(sender, sent.at(-1)[1], true);
  await until(() => reloads === 1);
  let allowed = false;
  contents.emit('will-prevent-unload', { preventDefault() { allowed = true; } });
  assert.equal(allowed, true);
});

test(`a dirty project on ${platform} owns the close decision and cancels duplicate requests`, async t => {
  const f = await fixture(t, platform);
  await f.healthy();
  const window = f.mainWindow();
  const contents = window.webContents;
  const sender = { sender: contents, senderFrame: contents.mainFrame };
  const sent = [];
  contents.send = (...args) => sent.push(args);
  await f.ipcHandlers.get('projects-ready')(sender);
  await f.ipcHandlers.get('projects-dirty')(sender, true);
  window.close();
  window.close();
  assert.equal(sent.filter(([channel]) => channel === 'project-close-request').length, 1);
  assert.equal(f.dialogs.length, 0);
  assert.equal(window.isDestroyed(), false);
  await f.ipcHandlers.get('projects-close-answer')(sender, sent.at(-1)[1], false);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.app.quitted, undefined);
  assert.equal(window.isDestroyed(), false);
  window.close();
  await f.ipcHandlers.get('projects-dirty')(sender, false);
  await f.ipcHandlers.get('projects-close-answer')(sender, sent.at(-1)[1], true);
  await until(() => f.app.quitted);
  assert.equal(window.isDestroyed(), true);
  assert.equal(f.dialogs.length, 0, 'saving before close does not ask for a second quit confirmation');
});
}

test("win32 window buttons stay visible but subdued while a modal is open", async t => {
  const f = await fixture(t, "win32");
  await f.healthy();
  const window = f.mainWindow();
  const page = { sender: window.webContents, senderFrame: window.webContents.mainFrame };
  const workshopFrame = { sender: window.webContents, senderFrame: { url: "lumina-workshop://module/" } };

  f.ipcMain.emit("set-titlebar-theme", page, "light", true);
  f.ipcMain.emit("set-titlebar-theme", page, "light", false);
  f.ipcMain.emit("set-titlebar-theme", page, "dark", true);
  f.ipcMain.emit("set-titlebar-theme", page, "dark");
  f.ipcMain.emit("set-titlebar-theme", workshopFrame, "light", true);
  f.ipcMain.emit("set-titlebar-theme", page, "sepia", true);
  // main.cjs runs in its own context, so compare plain data rather than prototypes.
  assert.deepEqual(JSON.parse(JSON.stringify(window.overlays)), [
    { color: "#6c7381", symbolColor: "#0f172a" },
    { color: "#e2e8f0", symbolColor: "#334155" },
    { color: "#020617", symbolColor: "#64748b" },
    { color: "#020617", symbolColor: "#cbd5e1" },
  ]);
});

for (const platform of ["win32", "darwin", "linux"]) {
  test(`native popups on ${platform} follow the app theme`, async t => {
    const f = await fixture(t, platform);
    await f.healthy();
    const window = f.mainWindow();
    const page = { sender: window.webContents, senderFrame: window.webContents.mainFrame };
    const workshopFrame = { sender: window.webContents, senderFrame: { url: "lumina-workshop://module/" } };

    f.ipcMain.emit("set-titlebar-theme", page, "dark", false);
    assert.equal(f.nativeTheme.themeSource, "dark");
    f.ipcMain.emit("set-titlebar-theme", workshopFrame, "light", false);
    f.ipcMain.emit("set-titlebar-theme", page, "sepia", false);
    assert.equal(f.nativeTheme.themeSource, "dark");
    f.ipcMain.emit("set-titlebar-theme", page, "light", false);
    assert.equal(f.nativeTheme.themeSource, "light");
    assert.equal((window.overlays ?? []).length, platform === "win32" ? 2 : 0);
  });

  test(`source desktop on ${platform} uses the project Python 3.12 environment before PATH`, async t => {
    const python = path.join(path.dirname(mainPath), "..", ".venv312",
      ...(platform === "win32" ? ["Scripts", "python.exe"] : ["bin", "python"]));
    const f = await fixture(t, platform, "healthy", undefined, { pythonPaths: [python] });
    assert.equal(f.children[0].command, python);
    await f.healthy();
    assert.equal(f.errors.length, 0);
    assert.equal(f.mainWindow().visible, true);
  });

  test(`source desktop on ${platform} launches Python and Vite, then confirms and cleans up on exit`, async t => {
    const f = await fixture(t, platform);
    assert.equal(path.basename(f.children[0].args[0]), "api_server.py");
    assert.equal(f.children[0].options.env.LUMINA_API_PORT, "8001");
    const userData = f.app.getPath("userData");
    assert.equal(f.children[0].options.env.LUMINA_OUTPUT_DIR, platform === "win32"
      ? path.join(userData, "Local", "Lumina Studio", "output")
      : path.join(userData, "output"));
    assert.equal(f.children[0].options.env.LUMINA_MATERIAL_REGISTRY_URL, "https://custom.example/materials");
    assert.equal(fs.existsSync(f.portStatePath), false);
    await f.healthy();
    assert.deepEqual(JSON.parse(fs.readFileSync(f.portStatePath, "utf8")), { schemaVersion: 1, port: 8001 });
    assert.equal(f.children.length, 2);
    assert.equal(path.basename(f.children[1].args[0]), "vite.js");
    assert.equal(f.children[1].options.env.VITE_API_PROXY_TARGET, "http://127.0.0.1:8001");
    assert.equal(f.mainWindow().loadedUrl, "http://127.0.0.1:4174");
    assert.equal(f.mainWindow().visible, true);
    f.ipcMain.emit("set-language", {}, "en");
    f.mainWindow().close();
    await until(() => f.dialogs.length === 1);
    assert.deepEqual(Array.from(f.dialogs[0].options.buttons), ["Cancel", "Quit"]);
    f.dialogs[0].resolve({ response: 0 });
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(f.mainWindow().isDestroyed(), false);
    assert.equal(f.app.quitted, undefined);
    f.mainWindow().close();
    await until(() => f.dialogs.length === 2);
    f.dialogs[1].resolve({ response: 1 });
    await until(() => f.app.quitted);
    assert.equal(f.mainWindow().isDestroyed(), true);
    if (platform === "win32") assert.equal(f.commands.filter(c => c.startsWith("taskkill /T /F /PID ")).length, 2);
    else assert.deepEqual(f.signals, [{ pid: -24680, signal: "SIGTERM" }, { pid: -24681, signal: "SIGTERM" }]);
  });
}

test("source desktop reports port conflicts before spawning children", async t => {
  const f = await fixture(t, "darwin", "port-busy");
  assert.equal(f.children.length, 0);
  assert.equal(f.errors.length, 1);
  assert.equal(f.app.quitted, true);
});

test("source desktop commits its port only after retrying failed health probes", async t => {
  const f = await fixture(t, "win32");
  const valid = JSON.stringify({ status: "ok", service: "lumina-studio", desktop_instance_id: "source-test" });
  const responses = [
    [503, valid],
    [200, valid.slice(0, -1)],
    [200, valid.replace("source-test", "other-instance")],
  ];
  for (const [index, [statusCode, body]] of responses.entries()) {
    const response = new EventEmitter();
    Object.assign(response, { statusCode, headers: { "content-type": "application/json" } });
    f.healthRequests[index].callback(response);
    response.emit("data", Buffer.from(body));
    response.emit("end");
    await until(() => f.healthRequests.length === index + 2);
    assert.equal(fs.existsSync(f.portStatePath), false);
  }
  f.healthRequests.at(-1).request.emit("error", Object.assign(new Error("socket reset"), { code: "ECONNRESET" }));
  await until(() => f.healthRequests.length === 5);
  assert.equal(f.children.length, 1);
  assert.equal(f.mainWindow(), undefined);
  assert.equal(fs.existsSync(f.portStatePath), false);
  await f.healthy();
  assert.deepEqual(JSON.parse(fs.readFileSync(f.portStatePath, "utf8")), { schemaVersion: 1, port: 8001 });
  assert.equal(f.mainWindow().visible, true);
});

test("source desktop reports an exited backend and quits", async t => {
  const f = await fixture(t, "darwin");
  f.children[0].exitCode = 1;
  f.children[0].emit("exit", 1);
  await until(() => f.app.quitted);
  assert.equal(f.errors[0][0], "Backend Unavailable");
  assert.equal(f.mainWindow(), undefined);
});

test("source desktop opens on the shared layout room and only its page may change it", async t => {
  const f = await fixture(t, "win32");
  await f.healthy();
  const window = f.mainWindow();
  // A 1920×1080 display at 100% needs 125% zoom to give the page the shared
  // 1536×864 room, where the old 1440x900 window no longer fits.
  assert.equal(window.options.webPreferences.zoomFactor, 1.25);
  assert.equal(window.options.minWidth, 1200);
  assert.equal(window.options.minHeight, 775);
  assert.equal(window.maximized, true);
  assert.equal(window.visible, true);

  const page = { sender: window.webContents, senderFrame: window.webContents.mainFrame };
  const workshopFrame = { sender: window.webContents, senderFrame: { url: "lumina-workshop://module/" } };
  const getScale = f.ipcHandlers.get("get-interface-scale");
  const setScale = f.ipcHandlers.get("set-interface-scale");
  assert.deepEqual(await getScale(page), { status: "ok", preference: "100" });
  assert.deepEqual(await setScale(workshopFrame, "150"), { status: "error", code: "denied" });
  assert.deepEqual(await setScale(page, "150"), { status: "ok", preference: "150" });
  assert.equal(window.webContents.zoomFactor, 1.664);
  assert.deepEqual(window.minimumSize, { width: 1598, height: 1032 });
  assert.deepEqual(JSON.parse(fs.readFileSync(f.interfaceScalePath, "utf8")), { schemaVersion: 1, preference: "150" });
});

test("source desktop reopens at the interface scale saved last time", async t => {
  const f = await fixture(t, "win32", "healthy", root => {
    fs.writeFileSync(path.join(root, "interface-scale.json"), JSON.stringify({ schemaVersion: 1, preference: "80" }));
  });
  await f.healthy();
  const window = f.mainWindow();
  // 80% of the 125% room cancels out to no page zoom, and 1440x900 fits, so
  // the window opens centered instead of maximized.
  assert.equal(window.options.webPreferences.zoomFactor, 1);
  assert.deepEqual(
    [window.options.x, window.options.y, window.options.width, window.options.height],
    [240, 66, 1440, 900],
  );
  assert.equal(window.maximized, undefined);
});

test("community account links open from the trusted main frame when the default session blocks the configuration request", async t => {
  const f = await fixture(t, "win32");
  await f.healthy();
  const contents = f.mainWindow().webContents;
  const sender = { sender: contents, senderFrame: contents.mainFrame };
  const open = f.ipcHandlers.get("open-community-page");
  const registry = "https://dan5.shmx.top";
  const urls = [registry + "/#/studio-connect?code=ABCDEFGH23", registry + "/#/account"];
  for (const url of urls) await open(sender, url);
  await assert.rejects(open({ sender: contents, senderFrame: { url: contents.mainFrame.url } }, urls[0]), /denied/);
  await assert.rejects(open(sender, "https://example.com/#/account"), /denied/);
  await assert.rejects(open(sender, registry + "/#/catalog"), /denied/);
  await assert.rejects(open(sender, registry + "/#/studio-connect?code="), /denied/);
  assert.deepEqual(f.externalUrls, urls);
});

test("community account links honor the Registry configured in the local backend", async t => {
  const f = await fixture(t, "darwin", "healthy", undefined, {
    contributionServer: "http://localhost:8018/materials/api/material-registry/v1",
  });
  await f.healthy();
  const contents = f.mainWindow().webContents;
  const sender = { sender: contents, senderFrame: contents.mainFrame };
  const open = f.ipcHandlers.get("open-community-page");
  const url = "http://localhost:8018/materials/#/account";
  await open(sender, url);
  await assert.rejects(open(sender, "http://localhost:8018/#/account"), /denied/);
  await assert.rejects(open(sender, "https://dan5.shmx.top/#/account"), /denied/);
  assert.deepEqual(f.externalUrls, [url]);
});

test("gradient model links open externally only for trusted UI and approved URLs", async t => {
  const f = await fixture(t, "darwin");
  await f.healthy();
  const contents = f.mainWindow().webContents;
  const sender = { sender: contents, senderFrame: contents.mainFrame };
  const open = f.ipcHandlers.get("open-gradient-model");
  const urls = [
    "https://makerworld.com.cn/zh/models/2394753-lumina2-0-ti-xing-xiao-se-se-qia-0-08ceng-gao-15ce#profileId-2721317",
    "https://makerworld.com.cn/zh/models/2400920-can-shu-hua-lumina-2-0ti-du-se-qia-zi-ding-yi-shou#profileId-2729620",
  ];
  for (const url of urls) await open(sender, url);
  assert.deepEqual(f.externalUrls, urls);
  await assert.rejects(open(sender, "https://example.com"), /denied/);
  await assert.rejects(open({ sender: contents, senderFrame: { url: contents.mainFrame.url } }, urls[0]), /denied/);
  assert.equal(f.externalUrls.length, 2);
});
