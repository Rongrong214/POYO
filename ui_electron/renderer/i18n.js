/* POYO Extensible i18n Engine (zh-CN / en — add locales/<code>.json to support any language!) */
(function () {
  var CACHE = {};
  var CURRENT = 'zh-CN';
  var LISTENERS = [];

  function normLang(code) {
    var s = String(code || '').trim().toLowerCase();
    if (s === 'en' || s.indexOf('en-') === 0 || s.indexOf('en_') === 0) return 'en';
    if (s === 'zh' || s.indexOf('zh-') === 0 || s.indexOf('zh_') === 0) return 'zh-CN';
    if (s === 'auto' || !s) {
      var nav = String((navigator && navigator.language) || 'zh-CN').toLowerCase();
      return nav.indexOf('zh') === 0 ? 'zh-CN' : 'en';
    }
    return 'zh-CN';
  }

  function loadLocaleSync(code) {
    if (CACHE[code]) return CACHE[code];
    try {
      var xhr = new XMLHttpRequest();
      xhr.open('GET', './locales/' + code + '.json', false);
      xhr.send(null);
      if (xhr.status >= 200 && xhr.status < 300 && xhr.responseText) {
        CACHE[code] = JSON.parse(xhr.responseText);
        return CACHE[code];
      }
    } catch (e) { }
    CACHE[code] = { meta: { code: code, short: code === 'en' ? 'EN' : '中文' }, dynamic: {}, phrases: {} };
    return CACHE[code];
  }

  function fmt(str, vars) {
    if (!vars) return str;
    return String(str).replace(/\{(\w+)\}/g, function (_, k) {
      return (vars[k] !== undefined && vars[k] !== null) ? String(vars[k]) : '';
    });
  }

  function t(key, vars, fallback) {
    var loc = loadLocaleSync(CURRENT);
    var parts = String(key || '').split('.');
    var cur = loc;
    for (var i = 0; i < parts.length; i++) {
      if (cur && typeof cur === 'object' && parts[i] in cur) cur = cur[parts[i]];
      else { cur = null; break; }
    }
    if (typeof cur === 'string') return fmt(cur, vars);
    if (fallback !== undefined) return fmt(fallback, vars);
    return key;
  }

  function translatePhrase(zhText) {
    var raw = String(zhText || '');
    if (CURRENT === 'zh-CN') return raw;
    var loc = loadLocaleSync(CURRENT);
    var map = (loc && loc.phrases) || {};
    var norm = raw.replace(/\s+/g, ' ').trim();
    if (!norm) return raw;
    if (map[norm]) return raw.replace(norm, map[norm]);
    // Dynamic pattern fallbacks for live counters/labels
    var m;
    if ((m = norm.match(/^今日\s*(\d+)\s*次\s*·\s*([0-9.a-zA-Z]+)\s*Tokens?$/))) {
      return fmt(t('dynamic.today_usage', null, '{calls} calls · {tokens} tokens'), { calls: m[1], tokens: m[2] });
    }
    if ((m = norm.match(/^今日\s*(\d+)\s*次\s*·\s*([0-9.a-zA-Z]+)$/))) {
      return fmt(t('dynamic.today_usage_short', null, '{calls} · {tokens}'), { calls: m[1], tokens: m[2] });
    }
    if ((m = norm.match(/^今日已调用\s*(\d+)\s*次$/))) {
      return fmt(t('dynamic.today_called_line', null, '{calls} calls today'), { calls: m[1] });
    }
    if ((m = norm.match(/^(\d+)\s*次$/))) {
      return m[1];
    }
    if ((m = norm.match(/^(\d+)\s*条$/))) {
      return m[1];
    }
    if ((m = norm.match(/^当前[：:]\s*(.+)$/))) {
      var val = map[m[1]] || m[1];
      return val;
    }
    if ((m = norm.match(/^快[:：]([^·]+)·\s*强[:：](.+)$/))) {
      return 'Fast: ' + m[1].trim() + ' · Deep: ' + m[2].trim();
    }
    if ((m = norm.match(/^(.+?)\s*·\s*(极速日常|智能自动|深度靠谱)\s*·\s*今日\s*(\d+)\s*次(?:\s*·\s*([0-9.a-zA-Z]+))?$/))) {
      var p1 = map[m[1].trim()] || m[1].trim();
      var tail = m[4] ? (' · ' + m[4]) : '';
      return p1 + ' · ' + (map[m[2]] || m[2]) + ' · ' + m[3] + ' today' + tail;
    }
    if ((m = norm.match(/^(.+?)\s*·\s*(极速日常|智能自动|深度靠谱)$/))) {
      var p2 = map[m[1].trim()] || m[1].trim();
      return p2 + ' · ' + (map[m[2]] || m[2]);
    }
    if ((m = norm.match(/^正在执行第\s*(\d+)\s*步[…\.]+$/))) {
      return 'Running step ' + m[1] + '…';
    }
    if ((m = norm.match(/^按\s*(.+?)\s*说话\s*\/\s*拖文件即问$/))) {
      return 'Press ' + m[1] + ' to talk / Drop file';
    }
    if ((m = norm.match(/^单击收起成单圆\s*·\s*右键快捷菜单\s*·\s*(.+?)\s*说话$/))) {
      return 'Click to collapse · Right-click menu · ' + m[1] + ' to talk';
    }
    if ((m = norm.match(/^POYO\s*·\s*单击舒展工具条\s*·\s*右键打开快捷菜单\s*·\s*(.+?)\s*说话$/))) {
      return 'POYO · Click to expand · Right-click menu · ' + m[1] + ' to talk';
    }
    if ((m = norm.match(/^连接正常（(\d+ms)(?:\s*·\s*上下文\s*(\d+k))?）/))) {
      var ctxS = m[2] ? (' · ' + m[2] + ' context') : '';
      return 'Connected (' + m[1] + ctxS + ') · Live local token tracking active';
    }
    if ((m = norm.match(/^连接失败（HTTP\s*(\d+)/))) {
      return 'Connection failed (HTTP ' + m[1] + ' — check API key or model name)';
    }
    if (norm.indexOf('网络波动暂时没探通') === 0) {
      return 'Temporary network fluctuation — replies will auto-retry, or click Test again';
    }
    if ((m = norm.match(/^([^\s]+)\s+([^\(\)]+?)\s*\((\d+)\)(.*)$/))) {
      var tn = map[m[2].trim()];
      if (tn) return m[1] + ' ' + tn + ' (' + m[3] + ')' + (m[4] || '').replace('[停]', '[Off]');
    }
    if ((m = norm.match(/^([^\s]+)\s+([^\(\)]+)$/))) {
      var tn2 = map[m[2].trim()];
      if (tn2) return m[1] + ' ' + tn2;
    }
    if ((m = norm.match(/^(\d{4}-\d{2}-\d{2})\s*·\s*点文字展开全文$/))) {
      return m[1] + ' · Click to expand';
    }
    if ((m = norm.match(/^当前主题：(.+?)（/))) {
      var tn3 = map[m[1].trim()] || m[1].trim();
      return 'Active topic: ' + tn3 + ' (auto-loads by active app/keywords)';
    }
    if (norm.indexOf('已选硅基流动') >= 0) {
      return '✨ SiliconFlow selected (DeepSeek-V3 + Qwen2.5-VL + Free SenseVoice ASR) — paste key & Save!';
    }
    if (norm.indexOf('已选 Google Gemini') >= 0) {
      return '🌐 Google Gemini selected (free tier, native voice + vision + game companion).';
    }
    if (norm.indexOf('已选本地 Ollama') >= 0) {
      return '💻 Local Ollama selected (100% offline & free — no API key needed).';
    }
    if ((m = norm.match(/^(\d+)\s*词$/))) {
      return m[1] + ' words';
    }
    if ((m = norm.match(/^已切换皮肤[：:]\s*(.+)$/))) {
      return 'Skin: ' + (map[m[1].trim()] || m[1].trim());
    }
    if ((m = norm.match(/^已切换图形[：:]\s*(.+)$/))) {
      return 'Shape: ' + (map[m[1].trim()] || m[1].trim());
    }
    if ((m = norm.match(/^已切换材质[：:]\s*(.+)$/))) {
      return 'Finish: ' + (map[m[1].trim()] || m[1].trim());
    }
    if ((m = norm.match(/^已切换配色[：:]\s*(.+)$/))) {
      return 'Color: ' + (map[m[1].trim()] || m[1].trim());
    }
    if ((m = norm.match(/^云存档同步完成（(\d+)\s*冲突）$/))) {
      return 'Cloud sync complete (' + m[1] + ' conflicts)';
    }
    if ((m = norm.match(/^模型[：:]\s*(.+?)\s*·\s*密钥仅存本机环境变量\s*·\s*待机零消耗$/))) {
      return 'Model: ' + m[1].trim() + ' · Keys stay local · Zero standby cost';
    }
    if ((m = norm.match(/^(.+?)\s*·\s*(\d+)\/4\s*器官在线$/))) {
      return (map[m[1].trim()] || m[1].trim()) + ' · ' + m[2] + '/4 Active';
    }
    if ((m = norm.match(/^🍅\s*专注守护中（剩余约\s*(\d+)\s*分钟\s*·\s*0\s*Token\s*本地摸鱼检测）$/))) {
      return '🍅 Focusing (~' + m[1] + ' min left · 0-Token local distraction guard)';
    }
    if ((m = norm.match(/^已切换至「(.+?)」，粘贴 Key 后点「测试连接」或「保存并立即生效」$/))) {
      return 'Switched to ' + (map[m[1].trim()] || m[1].trim()) + ' — paste API key and click Test or Save';
    }
    return raw;
  }

  function applyDOM(root) {
    var base = root || document.body;
    if (!base) return;
    var walker = document.createTreeWalker(base, NodeFilter.SHOW_TEXT, null, false);
    var node;
    while ((node = walker.nextNode())) {
      var p = node.parentElement;
      if (!p) continue;
      var tag = p.tagName;
      if (tag === 'SCRIPT' || tag === 'STYLE' || p.getAttribute('data-no-i18n') === '1') continue;
      if (p.closest && p.closest('[data-no-i18n="1"]')) continue;
      var curVal = node.nodeValue || '';
      if (!curVal.trim()) continue;
      if (node.__poyoOrigZh === undefined) {
        if (/[\u4e00-\u9fff]/.test(curVal)) node.__poyoOrigZh = curVal;
        else continue;
      } else if (CURRENT === 'en' && /[\u4e00-\u9fff]/.test(curVal) && curVal !== node.__poyoOrigZh) {
        node.__poyoOrigZh = curVal;
      }
      var target = (CURRENT === 'zh-CN') ? node.__poyoOrigZh : translatePhrase(node.__poyoOrigZh);
      if (node.nodeValue !== target) node.nodeValue = target;
    }

    var els = base.querySelectorAll ? base.querySelectorAll('[title],[placeholder],[aria-label]') : [];
    for (var i = 0; i < els.length; i++) {
      var el = els[i];
      if (el.getAttribute('data-no-i18n') === '1') continue;
      ['title', 'placeholder', 'aria-label'].forEach(function (attr) {
        var v = el.getAttribute(attr);
        if (!v) return;
        var origKey = '__poyoOrig_' + attr;
        if (el[origKey] === undefined) {
          if (/[\u4e00-\u9fff]/.test(v)) el[origKey] = v;
          else return;
        } else if (CURRENT === 'en' && /[\u4e00-\u9fff]/.test(v) && v !== el[origKey]) {
          el[origKey] = v;
        }
        var nextV = (CURRENT === 'zh-CN') ? el[origKey] : translatePhrase(el[origKey]);
        if (v !== nextV) el.setAttribute(attr, nextV);
      });
    }

    // Update <title>
    if (document.title) {
      if (!document.__poyoOrigTitle && /[\u4e00-\u9fff]/.test(document.title)) {
        document.__poyoOrigTitle = document.title;
      }
      if (document.__poyoOrigTitle) {
        document.title = (CURRENT === 'zh-CN') ? document.__poyoOrigTitle : translatePhrase(document.__poyoOrigTitle);
      }
    }

    // Update any language toggle pills (preserve inline globe icon when .lang-pill-txt exists)
    var pills = document.querySelectorAll('.js-lang-pill');
    for (var j = 0; j < pills.length; j++) {
      var txtEl = pills[j].querySelector('.lang-pill-txt');
      var lbl = (CURRENT === 'en') ? '中文' : 'EN';
      if (txtEl) txtEl.textContent = lbl;
      else pills[j].textContent = lbl;
      pills[j].title = (CURRENT === 'en') ? 'Switch to 简体中文' : 'Switch to English';
    }
    document.documentElement.lang = CURRENT;
  }

  function setLang(code, silent) {
    var next = normLang(code);
    CURRENT = next;
    loadLocaleSync(next);
    applyDOM(document.body);
    if (!silent) {
      for (var i = 0; i < LISTENERS.length; i++) {
        try { LISTENERS[i](next); } catch (e) { }
      }
    }
    return next;
  }

  window.POYO_I18N = {
    getLang: function () { return CURRENT; },
    isEn: function () { return CURRENT === 'en'; },
    normLang: normLang,
    t: t,
    tr: function (zh, en) { return CURRENT === 'en' ? (en || zh) : zh; },
    translatePhrase: translatePhrase,
    applyDOM: applyDOM,
    setLang: setLang,
    onChange: function (fn) { if (typeof fn === 'function') LISTENERS.push(fn); }
  };
})();
