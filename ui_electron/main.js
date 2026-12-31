/* Poyo（XiaoAiBuddy）Electron 壳 · 主进程（2026-12-22 路线 B）
 *
 * 止损背景：C# Composition 壳的胶囊阴影在白底上呈矩形方框（宿主窗的
 * DWM 矩形影），用户 2026-12-22 真屏终验未过、亲定切 Electron。
 * 本壳的对策：窗口 hasShadow:false（系统不给矩形影）+ 完全透明窗，
 * 阴影只由页面元素自身的 CSS box-shadow 承担、跟随圆角；页面四周
 * 留足透明边距（见 renderer 的 #stage），阴影绝不被窗口边缘裁切。
 *
 * 分工与 C# 宿主一致：窗口/热键/生命周期归壳，业务全在 Python 后端
 * （ui_web/host_comp.py，BUDDY_NO_HOST=1 托管模式，本文件不改后端）。
 * 与 C# 版的差异：
 *  - F9/F10 用 globalShortcut（按下型，与 RegisterHotKey 语义一致）；
 *    Ctrl+Alt+空格「按住说话」globalShortcut 没有松开事件，改由后端
 *    的键态轮询承担（BUDDY_PTT_POLL=1，旧 pywebview 宿主同一手法）；
 *  - 本壳给后端多设 BUDDY_CONVO=1：开启对话主路由（语音先转写判意图
 *    再分派做事）。C# 壳不设，后端行为与旧版逐字一致（回退不受影响）。
 */
const { app, BrowserWindow, globalShortcut, ipcMain, screen, Menu, Tray, nativeImage, powerMonitor, dialog } = require('electron');
const { spawn, execFileSync } = require('child_process');
const fs = require('fs');
const http = require('http');
const path = require('path');

/* ---------------- 路径：向上找项目根（ui_web/host_comp.py 所在处） -------- */
function findRoot(start) {
  let d = start;
  for (let i = 0; i < 7; i++) {
    if (fs.existsSync(path.join(d, 'ui_web', 'host_comp.py'))) return d;
    const up = path.dirname(d);
    if (up === d) break;
    d = up;
  }
  return start;
}
const ROOT = process.env.POYO_ROOT || findRoot(__dirname);
const SHELL_DIR = path.join(ROOT, 'ui_electron');
const RUNTIME_DIR = path.join(SHELL_DIR, 'runtime');
const RENDERER_DIR = path.join(SHELL_DIR, 'renderer');
const PORT_FILE = path.join(RUNTIME_DIR, 'backend_port.txt');
const LOG_FILE = path.join(RUNTIME_DIR, 'main.log');
const VERIFY = process.env.POYO_VERIFY === '1';
const EXTERNAL_BACKEND = process.env.POYO_EXTERNAL_BACKEND === '1';

try { fs.mkdirSync(RUNTIME_DIR, { recursive: true }); } catch (e) { }
function log(msg) {
  const line = new Date().toISOString() + ' ' + msg + '\n';
  try { fs.appendFileSync(LOG_FILE, line, 'utf8'); } catch (e) { }
}

/* 硬件加速关掉：隐藏桌面验收时窗口表面可被 PrintWindow/BitBlt 抓到，
   且透明窗软件合成的阴影边缘更可控。必须在 ready 之前调用。 */
app.disableHardwareAcceleration();

/* 本地回环绕过系统代理（阿米 2026-12-23 修复代码二防御项）：页面
   只连 127.0.0.1 的壳服务，绝不许被 Clash 等系统代理接管。 */
app.commandLine.appendSwitch('proxy-bypass-list', '127.0.0.1;localhost;<local>');

/* ---------------- 单实例锁 ------------------------------------------- */
if (!app.requestSingleInstanceLock()) {
  log('single-instance lock failed, waking primary instance and exiting');
  app.quit();
  process.exit(0);
}
app.on('second-instance', () => {
  log('second-instance triggered -> showing & waking existing POYO orb');
  try {
    if (win && !win.isDestroyed()) {
      const b = win.getBounds();
      const d = screen.getDisplayNearestPoint({ x: b.x + Math.round(b.width / 2), y: b.y + 30 });
      const wa = d.workArea;
      // 若窗口意外漂到屏幕外，温柔拉回可见区域右上角
      if (b.x + b.width < wa.x + 20 || b.x > wa.x + wa.width - 20 || b.y + b.height < wa.y + 20 || b.y > wa.y + wa.height - 20) {
        win.setPosition(wa.x + wa.width - b.width - 36, wa.y + 36);
      }
      win.showInactive();
      win.setAlwaysOnTop(true, 'screen-saver');
      win.moveTop();
      const msg = (uiLang === 'en')
        ? ('I am right here! Press ' + (activeHotkeys.start || 'F9') + ' to talk, or right-click for menu.')
        : ('我就在这里呀～ 随时按 ' + (activeHotkeys.start || 'F9') + ' 说话，或右键打开菜单');
      win.webContents.executeJavaScript(
        'if(window.buddySetBubble) window.buddySetBubble(' + JSON.stringify(msg) + ');'
      ).catch(() => { });
    }
  } catch (e) { log('second-instance wake failed: ' + e.message); }
});

let win = null;
let settingsWin = null;
let settingsResizeOrigin = null;
let tray = null;
let backendProc = null;
let backendPort = 0;
let shellServer = null;
let shellPortGlobal = 0;
let quitting = false;
let hotkeysSuspended = false;
let gameCompanionOn = false;
let watchActive = false;
let zOrderKeepTimer = null;
let stealthCaptureOn = false;
let uiLang = 'zh-CN';
let eventWatchReq = null;

function resolveUiLang(pref) {
  const s = String(pref || 'auto').trim().toLowerCase();
  if (s === 'en' || s.startsWith('en-') || s.startsWith('en_')) return 'en';
  if (s === 'zh' || s.startsWith('zh-') || s.startsWith('zh_')) return 'zh-CN';
  const loc = String((app && app.getLocale && app.getLocale()) || 'zh-CN').toLowerCase();
  return loc.startsWith('zh') ? 'zh-CN' : 'en';
}

function loadConfiguredLang() {
  try {
    const raw = fs.readFileSync(path.join(ROOT, 'config.json'), 'utf8');
    const cfg = JSON.parse(raw);
    return resolveUiLang(cfg && cfg.ui && cfg.ui.lang);
  } catch (e) {
    return resolveUiLang('auto');
  }
}

function loadTrayStrings(lang) {
  const code = (lang === 'en') ? 'en' : 'zh-CN';
  try {
    const raw = fs.readFileSync(path.join(RENDERER_DIR, 'locales', code + '.json'), 'utf8');
    const data = JSON.parse(raw);
    if (data && data.tray) return data.tray;
  } catch (e) { }
  return code === 'en'
    ? { tooltip: 'POYO Desktop Companion', hide_orb: 'Hide Floating Orb', show_orb: 'Show Floating Orb', reset_pos: 'Reset Orb Position', game_companion: 'Game Companion Mode (no {key})', open_settings: 'Open Settings', switch_lang: 'Switch Language → 简体中文', exit: 'Quit POYO' }
    : { tooltip: 'POYO 桌面伙伴 · 单击显示或隐藏悬浮球', hide_orb: '暂时隐藏悬浮球', show_orb: '显示悬浮球', reset_pos: '将悬浮球归位到右上角', game_companion: '游戏陪玩模式（免 {key} 直接说话）', open_settings: '打开后台设置', switch_lang: '切换语言 → English', exit: '退出 POYO' };
}
let eventWatchTimer = null;
const pendingStateMsgs = [];

function loadConfiguredHotkeys() {
  const def = { start: 'F9', stop: 'F10', doodle: 'CommandOrControl+Shift+D', magic: 'CommandOrControl+Shift+Q' };
  try {
    const raw = fs.readFileSync(path.join(ROOT, 'config.json'), 'utf8');
    const cfg = JSON.parse(raw);
    const hk = (cfg && cfg.hotkeys) || {};
    return {
      start: (hk.start_key || def.start).trim(),
      stop: (hk.stop_key || def.stop).trim(),
      doodle: (hk.doodle_key || def.doodle).trim(),
      magic: (hk.magic_key || def.magic).trim()
    };
  } catch (e) {
    return def;
  }
}
function loadStealthCapture() {
  try {
    const raw = fs.readFileSync(path.join(ROOT, 'config.json'), 'utf8');
    const cfg = JSON.parse(raw);
    return !!(cfg && cfg.ui && cfg.ui.stealth_capture);
  } catch (e) { return false; }
}
stealthCaptureOn = loadStealthCapture();

function applyStealthCapture(on) {
  stealthCaptureOn = !!on;
  try { if (win && !win.isDestroyed()) win.setContentProtection(stealthCaptureOn); } catch (e) { }
  try { if (settingsWin && !settingsWin.isDestroyed()) settingsWin.setContentProtection(stealthCaptureOn); } catch (e) { }
  log('stealth_capture applied=' + stealthCaptureOn);
}

function ensureOverlayOnTop() {
  try {
    if (win && !win.isDestroyed() && win.isVisible() && createWindow._lastMode !== 'input') {
      win.setAlwaysOnTop(true, 'screen-saver');
      win.moveTop();
    }
  } catch (e) { }
}
function refreshZOrderKeepAlive() {
  // 2026-12-29 根除全屏游戏「未响应」卡死：严禁再用 3 秒高频 setInterval 反复调 moveTop()
  // 抢占 DX12/全屏游戏消息队列；仅在切换陪玩/陪看或气泡弹出时轻置顶一次即可。
  if (zOrderKeepTimer) {
    clearInterval(zOrderKeepTimer);
    zOrderKeepTimer = null;
  }
  if (gameCompanionOn || watchActive) {
    ensureOverlayOnTop();
  }
}

let activeHotkeys = loadConfiguredHotkeys();

/* ---------------- 后端进程（托管模式，与 C# BackendSupervisor 同口径） -- */
function startBackend() {
  if (EXTERNAL_BACKEND) {
    log('external backend mode: not spawning');
    return;
  }
  try { fs.unlinkSync(PORT_FILE); } catch (e) { }
  const pythonw = path.join(ROOT, '.venv', 'Scripts', 'pythonw.exe');
  const script = path.join(ROOT, 'ui_web', 'host_comp.py');
  const env = Object.assign({}, process.env, {
    BUDDY_NO_HOST: '1',
    BUDDY_PORT_FILE: PORT_FILE,
    BUDDY_CONVO: '1',
    BUDDY_PTT_POLL: '1',
    BUDDY_PARENT_PID: String(process.pid)
  });
  if (VERIFY) env.BUDDY_CTL = '1';
  backendProc = spawn(pythonw, [script], { cwd: ROOT, env, windowsHide: true });
  log('backend spawned pid=' + backendProc.pid);
  backendProc.on('exit', (code) => {
    log('backend exited code=' + code);
    if (!quitting) pushState({ type: 'state', mode: 'error', text: '后端退出了，重启 Poyo 试试' });
  });
}

function waitBackendPort(timeoutMs) {
  return new Promise((resolve, reject) => {
    const t0 = Date.now();
    (function poll() {
      try {
        const txt = fs.readFileSync(PORT_FILE, 'utf8').trim();
        const p = parseInt(txt, 10);
        if (p > 0) { backendPort = p; return resolve(p); }
      } catch (e) { }
      if (Date.now() - t0 > timeoutMs) return reject(new Error('backend port timeout'));
      setTimeout(poll, 200);
    })();
  });
}

function killBackend() {
  if (backendProc && backendProc.pid && !backendProc.killed) {
    try {
      execFileSync('taskkill', ['/PID', String(backendProc.pid), '/T', '/F'],
                   { windowsHide: true, timeout: 8000 });
      log('backend tree killed pid=' + backendProc.pid);
    } catch (e) { log('taskkill failed: ' + e.message); }
    backendProc = null;
  }
}

/* ---------------- 页面服务：静态文件 + /api、/events 代理到后端 -------- */
function startShellServer() {
  return new Promise((resolve) => {
    shellServer = http.createServer((req, res) => {
      const url = req.url.split('?')[0];
      if (url.startsWith('/api/') || url === '/events' || url.startsWith('/tts_audio/') || url.startsWith('/journal_img/')) {
        if (!backendPort) {
          res.writeHead(502, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ ok: false, error: '后端还没就绪，请稍等再试' }));
          return;
        }
        const chunks = [];
        req.on('data', (c) => chunks.push(c));
        req.on('end', () => {
          const body = Buffer.concat(chunks);
          /* 根因修复（2026-12-23 真屏终验故障 A/B）：旧写法在
             req 的 'close' 事件里 destroy 上游请求——现代 Node 里
             请求体读完后 'close' 立刻触发，于是 /events 的 SSE 长连接
             一建就被掐断（后端推送全丢、页面永久卡思考中），慢
             /api 请求则在后端答复前被掐断、只剩纯文本 'proxy error'
             糊到页面上。改法：①断开感知只认 res 的 'close'（客户
             端真断开才触发，正常答完不误伤）；②连接被拒
             (ECONNREFUSED，后端多半在重启窗口）退避重试一次；
             ③失败一律回 JSON 人话体，不再回纯文本，原文只进日志。 */
          let activePreq = null;
          const cleanupUpstream = () => {
            if (activePreq) {
              try { activePreq.destroy(); } catch (e) { }
              activePreq = null;
            }
          };
          res.on('close', () => { if (!res.writableEnded) cleanupUpstream(); });
          req.on('aborted', cleanupUpstream);

          const attempt = (isRetry) => {
            let responded = false;
            const proxyHeaders = {};
            const hasBody = body.length > 0 || (req.method !== 'GET' && req.method !== 'HEAD');
            if (hasBody) {
              proxyHeaders['Content-Type'] = req.headers['content-type'] || 'application/json';
              proxyHeaders['Content-Length'] = body.length;
            } else if (req.headers['content-type']) {
              proxyHeaders['Content-Type'] = req.headers['content-type'];
            }
            for (const hk of ['accept', 'range', 'if-none-match', 'if-modified-since', 'cache-control']) {
              if (req.headers[hk]) proxyHeaders[hk] = req.headers[hk];
            }
            const preq = http.request({
              host: '127.0.0.1', port: backendPort, path: req.url,
              method: req.method,
              headers: proxyHeaders
            }, (pres) => {
              responded = true;
              res.writeHead(pres.statusCode || 200, pres.headers);
              pres.pipe(res);
            });
            activePreq = preq;
            preq.on('error', (e) => {
              log('proxy upstream error ' + req.url + ' ' + (e.code || e.message));
              if (!isRetry && e && e.code === 'ECONNREFUSED'
                  && !res.writableEnded && !res.destroyed) {
                setTimeout(() => attempt(true), 700);
                return;
              }
              if (!responded && !res.headersSent) {
                try {
                  res.writeHead(502, { 'Content-Type': 'application/json' });
                  res.end(JSON.stringify({
                    ok: false,
                    error: '后端暂时没响应，请再试一次',
                    human_error: '网络代理刚才波动了一下，再试一次就好啦。'
                  }));
                } catch (err) { }
              } else {
                try { res.end(); } catch (err) { }
              }
            });
            if (url === '/events') {
              try { req.socket && req.socket.setNoDelay(true); } catch (e) { }
            }
            if (url.startsWith('/api/')) {
              preq.setTimeout(180000, () => {
                try { preq.destroy(new Error('upstream timeout')); } catch (e) { }
              });
            }
            if (body.length) preq.write(body);
            preq.end();
          };
          attempt(false);
        });
        return;
      }
      if (url.startsWith('/fonts/')) {
        const fname = path.basename(url.slice('/fonts/'.length));
        if (!/^[a-zA-Z0-9._-]+\.(ttf|woff2|otf)$/.test(fname)) {
          res.writeHead(404); res.end('not found'); return;
        }
        const fpath = path.join(RENDERER_DIR, 'fonts', fname);
        fs.readFile(fpath, (err, data) => {
          if (err) { res.writeHead(404); res.end('not found'); return; }
          const mime = fname.endsWith('.woff2') ? 'font/woff2' : (fname.endsWith('.otf') ? 'font/otf' : 'font/ttf');
          res.writeHead(200, { 'Content-Type': mime, 'Cache-Control': 'public, max-age=86400' });
          res.end(data);
        });
        return;
      }
      if (url.startsWith('/locales/')) {
        const fname = path.basename(url.slice('/locales/'.length));
        if (!/^[a-zA-Z0-9._-]+\.json$/.test(fname)) {
          res.writeHead(404); res.end('not found'); return;
        }
        const fpath = path.join(RENDERER_DIR, 'locales', fname);
        fs.readFile(fpath, (err, data) => {
          if (err) { res.writeHead(404); res.end('not found'); return; }
          res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-cache' });
          res.end(data);
        });
        return;
      }
      if (url.startsWith('/vendor/jelly/')) {
        const rel = url.slice('/vendor/jelly/'.length);
        if (!/^[a-zA-Z0-9._/-]+\.js$/.test(rel) || rel.includes('..')) {
          res.writeHead(404); res.end('not found'); return;
        }
        const baseDir = path.resolve(RENDERER_DIR, 'vendor', 'jelly');
        const fpath = path.resolve(baseDir, rel);
        if (!fpath.startsWith(baseDir + path.sep)) {
          res.writeHead(403); res.end('forbidden'); return;
        }
        fs.readFile(fpath, (err, data) => {
          if (err) { res.writeHead(404); res.end('not found'); return; }
          res.writeHead(200, { 'Content-Type': 'application/javascript; charset=utf-8', 'Cache-Control': 'public, max-age=86400' });
          res.end(data);
        });
        return;
      }
      const files = {
        '/': 'index.html',
        '/index.html': 'index.html',
        '/settings.html': 'settings.html',
        '/shell.css': 'shell.css',
        '/i18n.js': 'i18n.js'
      };
      const name = files[url];
      if (!name) { res.writeHead(404); res.end('not found'); return; }
      fs.readFile(path.join(RENDERER_DIR, name), (err, data) => {
        if (err) { res.writeHead(500); res.end('read error'); return; }
        const mime = name.endsWith('.css') ? 'text/css'
          : (name.endsWith('.js') ? 'application/javascript; charset=utf-8' : 'text/html; charset=utf-8');
        res.writeHead(200, { 'Content-Type': mime });
        res.end(data);
      });
    });
    shellServer.keepAliveTimeout = 5000;
    shellServer.listen(0, '127.0.0.1', () => resolve(shellServer.address().port));
  });
}

/* ---------------- 宿主消息（与 C# 协议同名同义） ----------------------- */
function pushState(m) {
  if (win && win.webContents && !win.webContents.isLoading()) {
    win.webContents.send('host-msg', m);
  } else {
    pendingStateMsgs.push(m);
  }
}

let postChain = Promise.resolve();
function backendPost(name, args) {
  postChain = postChain.then(() => new Promise((resolve) => {
    if (!backendPort) return resolve();
    const body = Buffer.from(JSON.stringify({ args: args || [] }), 'utf8');
    const preq = http.request({
      host: '127.0.0.1', port: backendPort, path: '/api/' + name, method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Content-Length': body.length }
    }, (pres) => { pres.resume(); pres.on('end', resolve); });
    preq.on('error', () => resolve());
    preq.write(body);
    preq.end();
  }));
  return postChain;
}

function registerHotkeys(silent) {
  /* 支持从 config.json 动态读取快捷键并热重载；注册失败仍须页面可见报错。 */
  const kStart = activeHotkeys.start || 'F9';
  const kStop = activeHotkeys.stop || 'F10';
  const kDoodle = activeHotkeys.doodle || 'CommandOrControl+Shift+D';
  const kMagic = activeHotkeys.magic || 'CommandOrControl+Shift+Q';
  let okF9 = false, okF10 = false, okDoodle = false, okMagic = false;
  try {
    okF9 = globalShortcut.register(kStart, () => {
      pushState({ type: 'state', mode: 'listening' });
      backendPost('ptt_start');
    });
  } catch (e) { log('register start_key failed: ' + e.message); }
  try {
    okF10 = globalShortcut.register(kStop, () => {
      pushState({ type: 'state', mode: 'thinking' });
      backendPost('ptt_stop');
    });
  } catch (e) { log('register stop_key failed: ' + e.message); }
  try {
    okDoodle = globalShortcut.register(kDoodle, () => {
      backendPost('doodle_toggle');
    });
  } catch (e) { log('register doodle_key failed: ' + e.message); }
  try {
    okMagic = globalShortcut.register(kMagic, () => {
      log('hotkey magic triggered (' + kMagic + ')');
      backendPost('selection_magic_trigger');
    });
  } catch (e) { log('register magic_key failed: ' + e.message); }
  log('globalShortcut ' + kStart + '=' + okF9 + ' ' + kStop + '=' + okF10 + ' ' + kDoodle + '=' + okDoodle + ' ' + kMagic + '=' + okMagic);
  if (!silent) {
    const errs = [];
    if (!okF9) errs.push(kStart + '（开始说话）');
    if (!okF10) errs.push(kStop + '（停止说话）');
    if (!okDoodle) errs.push(kDoodle + '（涂鸦）');
    if (errs.length) {
      const msg = { type: 'state', mode: 'error',
                    text: errs.join('、') + ' 热键被别的程序占用了' };
      pushState(msg);
      setTimeout(() => pushState(msg), 2500);
    }
  }
  return { okF9, okF10, okDoodle, okMagic };
}

function unregisterHotkeys() {
  try { globalShortcut.unregisterAll(); } catch (e) { }
}

function reloadHotkeys(hk) {
  if (!hk || typeof hk !== 'object') return;
  unregisterHotkeys();
  activeHotkeys = {
    start: (hk.start_key || activeHotkeys.start || 'F9').trim(),
    stop: (hk.stop_key || activeHotkeys.stop || 'F10').trim(),
    doodle: (hk.doodle_key || activeHotkeys.doodle || 'CommandOrControl+Shift+D').trim(),
    magic: (hk.magic_key || activeHotkeys.magic || 'CommandOrControl+Shift+Q').trim()
  };
  if (!hotkeysSuspended) {
    const r = registerHotkeys(false);
    log('hotkeys reloaded ' + JSON.stringify(activeHotkeys) + ' -> ' + JSON.stringify(r));
  } else {
    log('hotkeys updated while game_quiet active: ' + JSON.stringify(activeHotkeys));
  }
}

function setGameQuiet(active, reason) {
  const want = !!active;
  if (want === hotkeysSuspended) return;
  hotkeysSuspended = want;
  if (want) {
    unregisterHotkeys();
    log('game_quiet ON (' + (reason || '') + ') -> hotkeys suspended');
  } else {
    const r = registerHotkeys(true);
    log('game_quiet OFF -> hotkeys restored F9=' + r.okF9 + ' F10=' + r.okF10 + ' Ctrl+Shift+D=' + r.okDoodle);
  }
}

/* 直连后端 SSE 监听系统级控制事件（游戏全屏自动闭嘴 + 快捷键热重载）：
   不依赖渲染页是否重载，主进程直接接收并同步 OS 全局热键。 */
let eventWatchGen = 0;
function startBackendEventWatcher() {
  if (quitting || !backendPort) return;
  const myGen = ++eventWatchGen;
  if (eventWatchTimer) { clearTimeout(eventWatchTimer); eventWatchTimer = null; }
  if (eventWatchReq) { try { eventWatchReq.destroy(); } catch (e) { } eventWatchReq = null; }
  const scheduleReconnect = () => {
    if (quitting || myGen !== eventWatchGen || eventWatchTimer) return;
    eventWatchTimer = setTimeout(() => {
      eventWatchTimer = null;
      startBackendEventWatcher();
    }, 1500);
  };
  const req = http.get({
    host: '127.0.0.1', port: backendPort, path: '/events'
  }, (res) => {
    let buf = '';
    res.setEncoding('utf8');
    res.on('data', (chunk) => {
      if (myGen !== eventWatchGen) return;
      buf += chunk.replace(/\r\n/g, '\n');
      let idx;
      while ((idx = buf.indexOf('\n\n')) >= 0) {
        const block = buf.slice(0, idx);
        buf = buf.slice(idx + 2);
        const lines = block.split('\n');
        for (const ln of lines) {
          if (!ln.startsWith('data:')) continue;
          try {
            const m = JSON.parse(ln.slice(5).trim());
            if (m && m.fn === 'buddySetGameQuiet') {
              const args = m.args || [];
              setGameQuiet(!!args[0], args[1] || '');
            } else if (m && m.fn === 'buddySetGameCompanion') {
              const args = m.args || [];
              gameCompanionOn = !!args[0];
              refreshZOrderKeepAlive();
              log('game_companion synced=' + gameCompanionOn);
            } else if (m && m.fn === 'buddySetWatch') {
              const args = m.args || [];
              watchActive = !!args[0];
              refreshZOrderKeepAlive();
              log('watch_active synced=' + watchActive);
            } else if (m && m.fn === 'buddySetStealthCapture') {
              const args = m.args || [];
              applyStealthCapture(!!args[0]);
            } else if (m && m.fn === 'buddyOpenSettings') {
              openSettingsWindow();
            } else if (m && m.fn === 'buddyCloseSettings') {
              if (settingsWin && !settingsWin.isDestroyed()) settingsWin.hide();
            } else if (m && m.fn === 'buddyReloadHotkeys') {
              const args = m.args || [];
              reloadHotkeys(args[0]);
            } else if (m && m.fn === 'buddySetLang') {
              const args = m.args || [];
              uiLang = resolveUiLang(args[0] || 'zh-CN');
              if (tray) {
                try { tray.setToolTip(loadTrayStrings(uiLang).tooltip); } catch (e) { }
              }
              log('uiLang synced=' + uiLang);
            }
          } catch (e) { }
        }
      }
    });
    res.on('end', scheduleReconnect);
    res.on('close', scheduleReconnect);
    res.on('error', scheduleReconnect);
  });
  req.on('error', scheduleReconnect);
  eventWatchReq = req;
}

/* ---------------- 后台设置与说明书窗口（实测 Win11 透明铁律：
   1) 必须以 alwaysOnTop:true 初始化纯透明分层表面，显示后 120ms 降回普通层级，
      既保持 100% 真透明零白框，又不长期霸占顶层；
   2) 隐藏复用 hide() 实现二次打开 0ms 秒开零闪白） ------------ */
function openSettingsWindow() {
  if (!shellPortGlobal) return;
  if (settingsWin && !settingsWin.isDestroyed()) {
    if (settingsWin.isMinimized()) settingsWin.restore();
    try { settingsWin.setContentProtection(!!stealthCaptureOn); } catch (e) { }
    settingsWin.show();
    settingsWin.focus();
    try { settingsWin.webContents.send('host-msg', { type: 'settings_vis', visible: true }); } catch (e) { }
    log('settings window reused (instant show)');
    return;
  }
  settingsWin = new BrowserWindow({
    width: 1072,
    height: 810,
    frame: false,
    transparent: true,
    hasShadow: false,
    resizable: false,
    alwaysOnTop: true,
    skipTaskbar: false,
    focusable: true,
    center: true,
    show: false,
    title: 'POYO',
    icon: findIcon(),
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false
    }
  });
  settingsWin.on('close', (ev) => {
    if (!quitting) {
      ev.preventDefault();
      try { settingsWin.webContents.send('host-msg', { type: 'settings_vis', visible: false }); } catch (e) { }
      settingsWin.hide();
      log('settings window hidden for reuse');
    }
  });
  settingsWin.on('hide', () => {
    try { settingsWin && !settingsWin.isDestroyed() && settingsWin.webContents.send('host-msg', { type: 'settings_vis', visible: false }); } catch (e) { }
  });
  settingsWin.on('show', () => {
    try { settingsWin && !settingsWin.isDestroyed() && settingsWin.webContents.send('host-msg', { type: 'settings_vis', visible: true }); } catch (e) { }
  });
  settingsWin.on('closed', () => { settingsWin = null; });
  let revealed = false;
  const revealSettings = (why) => {
    if (revealed || !settingsWin || settingsWin.isDestroyed()) return;
    revealed = true;
    try { settingsWin.setContentProtection(!!stealthCaptureOn); } catch (e) { }
    settingsWin.show();
    settingsWin.focus();
    setTimeout(() => {
      if (settingsWin && !settingsWin.isDestroyed()) {
        try { settingsWin.setAlwaysOnTop(false); } catch (e) { }
      }
    }, 120);
    log('settings window revealed via ' + why);
  };
  settingsWin.webContents.once('did-finish-load', () => {
    setTimeout(() => revealSettings('did-finish-load'), 50);
  });
  setTimeout(() => revealSettings('fallback-timer'), 900);
  settingsWin.loadURL('http://127.0.0.1:' + shellPortGlobal + '/settings.html');
  log('settings window created');
}

function findIcon() {
  const cands = [
    path.join(SHELL_DIR, 'app.ico'),
    path.join(__dirname, 'app.ico'),
    path.join(ROOT, 'ui_web', 'host_comp', 'assets', 'app.ico'),
    path.join(ROOT, 'ui_web', 'buddy_bin', 'app.ico')
  ];
  for (const p of cands) { if (fs.existsSync(p)) return p; }
  return undefined;
}

function findTrayIcon() {
  const cands = [
    path.join(SHELL_DIR, 'tray.png'),
    path.join(__dirname, 'tray.png'),
    path.join(SHELL_DIR, 'app.ico'),
    path.join(__dirname, 'app.ico')
  ];
  for (const p of cands) { if (fs.existsSync(p)) return p; }
  return undefined;
}

function createTray(resetPosFn) {
  try {
    const ip = findTrayIcon();
    if (!ip) return;
    let img = nativeImage.createFromPath(ip);
    if (!img.isEmpty()) img = img.resize({ width: 20, height: 20 });
    uiLang = loadConfiguredLang();
    tray = new Tray(img);
    tray.setToolTip(loadTrayStrings(uiLang).tooltip);
    const toggleVis = () => {
      if (!win || win.isDestroyed()) return;
      if (win.isVisible()) win.hide();
      else { win.showInactive(); win.setAlwaysOnTop(true, 'screen-saver'); }
    };
    const buildMenu = () => {
      const tr = loadTrayStrings(uiLang);
      const gcLbl = String(tr.game_companion || '').replace('{key}', activeHotkeys.start || 'F9');
      const nextLang = (uiLang === 'en') ? 'zh-CN' : 'en';
      return Menu.buildFromTemplate([
        { label: (win && !win.isDestroyed() && win.isVisible()) ? tr.hide_orb : tr.show_orb, click: toggleVis },
        { label: tr.reset_pos, click: () => { if (resetPosFn) resetPosFn(); } },
        { type: 'separator' },
        {
          label: gcLbl,
          type: 'checkbox',
          checked: !!gameCompanionOn,
          click: () => { backendPost('game_companion_toggle'); }
        },
        {
          label: (uiLang === 'en') ? 'Auto Watch Mode (Cutscenes / Video)' : '自动陪看模式（剧情 / 视频）',
          type: 'checkbox',
          checked: !!watchActive,
          click: () => { backendPost('watch_toggle'); }
        },
        { label: tr.open_settings, click: () => openSettingsWindow() },
        { label: tr.switch_lang, click: () => { backendPost('set_lang', [nextLang]); } },
        { type: 'separator' },
        { label: tr.exit, click: () => { log('tray requested exit'); shutdown(); } }
      ]);
    };
    tray.on('click', toggleVis);
    tray.on('right-click', () => tray && tray.popUpContextMenu(buildMenu()));
  } catch (e) { log('createTray failed: ' + e.message); }
}

function loadSavedOrbAnchor() {
  const disp = screen.getPrimaryDisplay();
  const wa = disp.workArea;
  const defCx = Math.round(wa.x + wa.width / 2);
  const defTopY = wa.y + 14;
  try {
    const raw = fs.readFileSync(path.join(ROOT, 'config.json'), 'utf8');
    const cfg = JSON.parse(raw);
    const pos = cfg && cfg.ui && cfg.ui.pos;
    if (Array.isArray(pos) && pos.length === 2) {
      const px = Math.round(Number(pos[0]));
      const py = Math.round(Number(pos[1]));
      if (Number.isFinite(px) && Number.isFinite(py)) {
        const d = screen.getDisplayNearestPoint({ x: px, y: py });
        const dwa = d.workArea;
        const cx = Math.max(dwa.x + 56, Math.min(px, dwa.x + dwa.width - 56));
        const ty = Math.max(dwa.y + 4, Math.min(py, dwa.y + dwa.height - 108));
        return { cx, topY: ty };
      }
    }
  } catch (e) { }
  return { cx: defCx, topY: defTopY };
}

/* ---------------- 窗口 ------------------------------------------------ */
async function createWindow() {
  const saved = loadSavedOrbAnchor();
  const W = 106, H = 106; // 默认收起单圆态（含四边 24px 透明边距）
  win = new BrowserWindow({
    width: W, height: H,
    x: Math.round(saved.cx - W / 2), y: saved.topY,
    frame: false,
    transparent: true,
    hasShadow: false,
    resizable: false,
    alwaysOnTop: true,
    skipTaskbar: true,
    focusable: false,
    show: false,
    icon: findIcon(),
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      backgroundThrottling: false
    }
  });
  win.setAlwaysOnTop(true, 'screen-saver');
  try { win.setContentProtection(!!stealthCaptureOn); } catch (e) { }
  win.on('closed', () => { stopNativeDrag(); win = null; });
  win.on('blur', () => {
    if (win && !win.isDestroyed() && createWindow._lastMode === 'menu') {
      win.webContents.send('host-msg', { type: 'cmd', act: 'close_menu' });
    }
  });
  /* 防渲染进程假死看门狗：休眠唤醒或软件合成卡住时自动恢复页面，绝不死锁 */
  win.webContents.on('render-process-gone', (_ev, det) => {
    log('renderer gone reason=' + (det && det.reason) + ', reloading');
    setTimeout(() => {
      if (win && !win.isDestroyed() && shellPortGlobal) {
        win.loadURL('http://127.0.0.1:' + shellPortGlobal + '/index.html?state=dot');
      }
    }, 350);
  });
  win.webContents.on('unresponsive', () => {
    log('renderer unresponsive detected');
  });

  /* 记录视觉锚点（单圆/胶囊在屏幕上的真实锚定坐标），展开气泡或靠边自动回缩时绝不横移跳动 */
  let anchorScreenCx = saved.cx;
  let anchorScreenTopY = saved.topY;
  let lastFlipUp = false;
  let lastOrbStageLeft = 0;
  let curFocusable = false;
  let savePosTimer = null;
  let nativeDragTimer = null;
  let nativeDragState = null;
  let bubbleTempMoved = false;

  function stopNativeDrag() {
    if (nativeDragTimer) {
      clearInterval(nativeDragTimer);
      nativeDragTimer = null;
    }
    nativeDragState = null;
  }

  function applyWinPosition(mx, my) {
    if (!win || win.isDestroyed()) return;
    const rx = Math.round(mx);
    const ry = Math.round(my);
    win.setPosition(rx, ry);
    const b = win.getBounds();
    if (b.width <= 120) {
      anchorScreenCx = rx + Math.round(b.width / 2);
    } else {
      anchorScreenCx = rx + 24 + lastOrbStageLeft + 29;
    }
    anchorScreenTopY = lastFlipUp ? (ry + b.height - 106) : ry;
    scheduleSavePos();
  }

  function scheduleSavePos() {
    if (savePosTimer) clearTimeout(savePosTimer);
    savePosTimer = setTimeout(() => {
      savePosTimer = null;
      backendPost('settings_save', [{ pos: [Math.round(anchorScreenCx), Math.round(anchorScreenTopY)] }]);
    }, 650);
  }

  ipcMain.on('host-op', (_ev, m) => {
    if (!win || !m || !m.op) return;
    try {
      if (m.op === 'resize') {
        const b = win.getBounds();
        const curDisp = screen.getDisplayNearestPoint({ x: b.x + Math.round(b.width / 2), y: b.y + 40 });
        const wa = curDisp.workArea;
        const nw = Math.round(m.w || 106);
        const nh = Math.round(m.h || 106);
        const hasPanel = !!m.hasPanel;
        const posMode = String(m.bubblePosMode || 'smart');
        const isCompact = !!m.compact;

        if (m.mode !== 'bubble') bubbleTempMoved = false;

        let nx = Math.round(anchorScreenCx - nw / 2);
        let ny = anchorScreenTopY;
        let flipUp = false;
        let cornerMode = false;

        if (m.mode === 'bubble' && bubbleTempMoved) {
          // 用户临时拖开了气泡：保持当前临时位置不弹回，仅做边界兜底
          nx = Math.max(wa.x + 8, Math.min(b.x, wa.x + wa.width - nw - 8));
          ny = Math.max(wa.y + 8, Math.min(b.y, wa.y + wa.height - nh - 8));
          flipUp = lastFlipUp;
        } else if (m.mode === 'bubble' && posMode === 'corner') {
          // 固定右上角通知位（不改写 anchorScreenCx / anchorScreenTopY，关闭气泡后单圆原位回归）
          cornerMode = true;
          nx = Math.max(wa.x + 8, wa.x + wa.width - nw - 16);
          ny = wa.y + 16;
          flipUp = false;
        } else {
          if (m.anchor === 'tr') {
            nx = Math.round(b.x + b.width - nw);
            anchorScreenCx = nx + Math.round(nw / 2);
          } else if (m.anchor === 'tl') {
            nx = b.x;
            anchorScreenCx = nx + Math.round(nw / 2);
          }
          // 靠左右屏幕边缘自动收进工作区，避免气泡或菜单被裁切
          const padX = hasPanel ? 10 : 0;
          nx = Math.max(wa.x + padX, Math.min(nx, wa.x + wa.width - nw - padX));

          // 四向智能避让：靠屏幕下半区或游戏/陪看字幕区时自动上翻，单圆仍钉在原地
          const lowerThreshold = isCompact ? 0.54 : 0.62;
          const preferFlipUp = hasPanel && (
            (anchorScreenTopY + nh > wa.y + wa.height - 12) ||
            (m.mode === 'bubble' && anchorScreenTopY > wa.y + Math.round(wa.height * lowerThreshold))
          );
          if (preferFlipUp) {
            flipUp = true;
            ny = Math.max(wa.y + 8, anchorScreenTopY + 106 - nh);
          } else {
            ny = Math.max(wa.y, Math.min(anchorScreenTopY, wa.y + wa.height - nh));
          }
        }
        lastFlipUp = flipUp;
        win.setBounds({ x: nx, y: ny, width: nw, height: nh });

        // 通知页面把单圆水平对齐到真实锚点（靠边弹气泡/菜单时单圆纹丝不动）
        const maxLeft = Math.max(0, nw - 48 - 58);
        const orbStageLeft = cornerMode
          ? maxLeft
          : Math.max(0, Math.min(maxLeft, Math.round(anchorScreenCx - nx - 24 - 29)));
        lastOrbStageLeft = orbStageLeft;
        win.webContents.send('host-msg', {
          type: 'layout_hints',
          orbLeft: orbStageLeft,
          flipUp: flipUp,
          cornerMode: cornerMode
        });

        if (m.mode !== createWindow._lastMode) {
          createWindow._lastMode = m.mode;
          log('resize mode=' + m.mode + ' bounds=' + nw + 'x' + nh + ' flipUp=' + flipUp + ' corner=' + cornerMode);
        }
        if (m.mode === 'bubble' || m.mode === 'menu') {
          ensureOverlayOnTop();
        }
        const wantFocusable = (m.mode === 'input' || m.mode === 'menu');
        if (wantFocusable !== curFocusable) {
          curFocusable = wantFocusable;
          win.setFocusable(wantFocusable);
        }
        if (wantFocusable) {
          win.focus();
          win.webContents.focus();
        }
      } else if (m.op === 'drag_start') {
        stopNativeDrag();
        const b = win.getBounds();
        const pt0 = screen.getCursorScreenPoint();
        nativeDragState = {
          sx: pt0.x, sy: pt0.y,
          wx: b.x, wy: b.y,
          lastX: b.x, lastY: b.y,
          startedAt: Date.now()
        };
        nativeDragTimer = setInterval(() => {
          if (!nativeDragState || !win || win.isDestroyed()) { stopNativeDrag(); return; }
          if (Date.now() - nativeDragState.startedAt > 15000) { stopNativeDrag(); return; }
          const pt = screen.getCursorScreenPoint();
          const nx = nativeDragState.wx + (pt.x - nativeDragState.sx);
          const ny = nativeDragState.wy + (pt.y - nativeDragState.sy);
          if (nx !== nativeDragState.lastX || ny !== nativeDragState.lastY) {
            nativeDragState.lastX = nx;
            nativeDragState.lastY = ny;
            applyWinPosition(nx, ny);
          }
        }, 12);
      } else if (m.op === 'drag_end') {
        stopNativeDrag();
      } else if (m.op === 'drag_begin') {
        const b = win.getBounds();
        win.webContents.send('host-msg', {
          type: 'winpos', req: m.req, x: b.x, y: b.y, scale: 1, scale_y: 1
        });
      } else if (m.op === 'move') {
        bubbleTempMoved = false;
        applyWinPosition(m.x, m.y);
      } else if (m.op === 'move_temp') {
        bubbleTempMoved = true;
        if (win && !win.isDestroyed()) {
          win.setPosition(Math.round(m.x), Math.round(m.y));
        }
      } else if (m.op === 'open_settings') {
        openSettingsWindow();
      } else if (m.op === 'minimize_settings') {
        if (settingsWin && !settingsWin.isDestroyed()) settingsWin.minimize();
      } else if (m.op === 'close_settings') {
        if (settingsWin && !settingsWin.isDestroyed()) {
          try { settingsWin.webContents.send('host-msg', { type: 'settings_vis', visible: false }); } catch (e) { }
          settingsWin.hide();
        }
      } else if (m.op === 'settings_resize_start') {
        if (settingsWin && !settingsWin.isDestroyed()) {
          settingsResizeOrigin = settingsWin.getBounds();
        }
      } else if (m.op === 'settings_resize_drag') {
        if (settingsWin && !settingsWin.isDestroyed() && settingsResizeOrigin) {
          const d = screen.getDisplayNearestPoint({ x: settingsResizeOrigin.x + 100, y: settingsResizeOrigin.y + 100 });
          const wa = d.workArea;
          const nw = Math.max(860, Math.min(wa.width - 24, Math.round(settingsResizeOrigin.width + (m.dx || 0))));
          const nh = Math.max(640, Math.min(wa.height - 24, Math.round(settingsResizeOrigin.height + (m.dy || 0))));
          settingsWin.setBounds({ x: settingsResizeOrigin.x, y: settingsResizeOrigin.y, width: nw, height: nh });
        }
      } else if (m.op === 'settings_resize_end') {
        settingsResizeOrigin = null;
      } else if (m.op === 'exit') {
        log('page requested exit');
        shutdown();
      }
    } catch (e) { log('host-op failed: ' + e.message); }
  });

  const shellPort = await startShellServer();
  shellPortGlobal = shellPort;
  win.webContents.on('did-finish-load', () => {
    while (pendingStateMsgs.length) {
      win.webContents.send('host-msg', pendingStateMsgs.shift());
    }
  });
  await win.loadURL('http://127.0.0.1:' + shellPort + '/index.html?state=dot');
  win.show();
  createTray(() => {
    if (!win || win.isDestroyed()) return;
    const d0 = screen.getPrimaryDisplay().workArea;
    anchorScreenCx = d0.x + d0.width - 96;
    anchorScreenTopY = d0.y + 42;
    bubbleTempMoved = false;
    lastFlipUp = false;
    const b = win.getBounds();
    const nx = Math.max(d0.x + 10, Math.min(Math.round(anchorScreenCx - b.width / 2), d0.x + d0.width - b.width - 10));
    const ny = Math.max(d0.y + 8, Math.min(anchorScreenTopY, d0.y + d0.height - b.height - 8));
    win.setPosition(nx, ny);
    const maxLeft = Math.max(0, b.width - 48 - 58);
    lastOrbStageLeft = Math.max(0, Math.min(maxLeft, Math.round(anchorScreenCx - nx - 24 - 29)));
    try {
      win.webContents.send('host-msg', {
        type: 'layout_hints',
        orbLeft: lastOrbStageLeft,
        flipUp: false,
        cornerMode: false
      });
    } catch (e) { }
    win.showInactive();
    win.setAlwaysOnTop(true, 'screen-saver');
    scheduleSavePos();
  });
  log('window shown, shell server port=' + shellPort + ' backend port=' + backendPort);
  registerHotkeys(false);
  startBackendEventWatcher();
}

function shutdown() {
  if (quitting) return;
  quitting = true;
  log('shutdown');
  if (tray) { try { tray.destroy(); } catch (e) { } tray = null; }
  if (settingsWin && !settingsWin.isDestroyed()) { try { settingsWin.close(); } catch (e) { } settingsWin = null; }
  if (zOrderKeepTimer) { try { clearInterval(zOrderKeepTimer); } catch (e) { } zOrderKeepTimer = null; }
  if (eventWatchTimer) { try { clearTimeout(eventWatchTimer); } catch (e) { } eventWatchTimer = null; }
  if (eventWatchReq) { try { eventWatchReq.destroy(); } catch (e) { } eventWatchReq = null; }
  try { globalShortcut.unregisterAll(); } catch (e) { }
  killBackend();
  if (shellServer) { try { shellServer.close(); } catch (e) { } }
  app.quit();
}

app.on('before-quit', () => { killBackend(); });
app.on('window-all-closed', () => { shutdown(); });

app.whenReady().then(async () => {
  try {
    startBackend();
    await waitBackendPort(45000);
    await createWindow();
    powerMonitor.on('resume', () => {
      log('system resumed from sleep — resetting backend sockets & refreshing SSE');
      try { backendPost('system_resume'); } catch (e) { }
      try { startBackendEventWatcher(); } catch (e) { }
      try {
        if (win && !win.isDestroyed()) {
          win.webContents.send('host-msg', { type: 'system_resume' });
        }
      } catch (e) { }
    });
  } catch (e) {
    log('startup failed: ' + e.message);
    try {
      dialog.showErrorBox(
        'POYO 启动未就绪',
        'POYO 本地后端暂时没能启动成功（' + (e && e.message ? e.message : '未知原因') + '）。\n\n' +
        '建议关闭后双击文件夹里的 Start_POYO.bat 重新初始化运行环境，或查看 logs/host_comp.log 排查。'
      );
    } catch (_) { }
    shutdown();
  }
});
