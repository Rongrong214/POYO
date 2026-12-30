/* Poyo Electron 壳 · preload 桥：暴露宿主消息通道（post/onMessage）与
   安全文件拖拽路径解析（兼容 Electron 32+ webUtils.getPathForFile）。 */
const { contextBridge, ipcRenderer, webUtils } = require('electron');

contextBridge.exposeInMainWorld('buddyHost', {
  post: function (obj) {
    try { ipcRenderer.send('host-op', obj); } catch (e) { }
  },
  onMessage: function (cb) {
    ipcRenderer.on('host-msg', function (_ev, m) {
      try { cb(m); } catch (e) { }
    });
  },
  getFilePath: function (file) {
    try {
      if (webUtils && typeof webUtils.getPathForFile === 'function') {
        const p = webUtils.getPathForFile(file);
        if (p) return p;
      }
    } catch (e) { }
    return (file && file.path) || '';
  }
});
