  // ---------- 桌面版功能扩展：视频播放历史记录 / 保险箱 / 上传记录 / 版本历史 / 文件去重 / 目录对比 ----------
  (function () {
    "use strict";

    function fmtSize(n) {
      n = Math.max(0, +n || 0);
      if (!n) return "0 B";
      var u = ["B", "KB", "MB", "GB", "TB"], i = 0;
      while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
      return (i === 0 ? n : n.toFixed(n >= 100 ? 0 : n >= 10 ? 1 : 2)) + " " + u[i];
    }
    function fmtDur(sec) {
      sec = Math.max(0, Math.floor(+sec || 0));
      var h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
      return h ? h + " 小时 " + m + " 分" : m ? m + " 分 " + s + " 秒" : s + " 秒";
    }
    function fmtTs(ts) {
      if (!ts) return "-";
      var d = new Date(+ts < 1e11 ? +ts * 1000 : +ts);
      if (isNaN(d.getTime())) return "-";
      function p(n) { return String(n).padStart(2, "0"); }
      return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes());
    }
    function baseName(p) { return String(p || "").split(/[\\/]/).pop() || String(p || ""); }
    function joinPath(base, name) {
      return (!base || base === "/") ? "/" + name : base.replace(/\/+$/, "") + "/" + name;
    }
    function esc(s) {
      return String(s == null ? "" : s)
        .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
    }
    function toast(msg, type) {
      var wrap = document.getElementById("toastWrap");
      if (!wrap) return;
      var el = document.createElement("div");
      el.className = "toast" + (type ? " " + type : "");
      el.textContent = msg;
      wrap.appendChild(el);
      setTimeout(function () { el.style.opacity = "0"; el.style.transition = "opacity .3s"; }, 1800);
      setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 2200);
    }
    function confirmBox(opts) {
      opts = opts || {};
      var box = document.getElementById("confirmBox");
      if (!box) { if (opts.onOk) opts.onOk(); return; }
      document.getElementById("confirmTitle").textContent = opts.title || "提示";
      document.getElementById("confirmMsg").textContent = opts.message || "";
      var ok = document.getElementById("confirmOk");
      ok.textContent = opts.okText || "确定";
      ok.classList.toggle("danger", !!opts.danger);
      box.classList.add("show");
      document.body.classList.add("lock");
      function close() {
        box.classList.remove("show");
        document.body.classList.remove("lock");
        ok.onclick = null;
        document.getElementById("confirmCancel").onclick = null;
      }
      ok.onclick = function () { close(); if (opts.onOk) opts.onOk(); };
      document.getElementById("confirmCancel").onclick = close;
    }
    function closeMore() {
      var menu = document.getElementById("moreMenu"), mask = document.getElementById("addMenuMask"),
          add = document.getElementById("addMenu");
      if (menu) menu.classList.remove("show");
      if (add) add.classList.remove("show");
      if (mask) mask.classList.remove("show");
    }
    function curState() { return window.__mobileState || { path: "", items: [] }; }
    async function api(url, opts) {
      var init = Object.assign({ credentials: "same-origin" }, opts || {});
      var r = await fetch(url, init);
      var d = await r.json().catch(function () { return {}; });
      if (!r.ok) throw new Error(d.error || ("HTTP " + r.status));
      return d;
    }
    // 扩展页：统一走全局页面历史栈（见 00_基础与状态.js），系统滑动返回可逐层关闭
    function extPage(id, title, rightHtml) {
      var old = document.getElementById(id);
      if (old) old.remove();
      var el = document.createElement("div");
      el.className = "search-page";
      el.id = id;
      el.innerHTML =
        '<div class="sp-head">' +
        '<div style="flex:1;font-size:15px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">' + esc(title) + "</div>" +
        (rightHtml || "") + "</div>" +
        '<div class="sp-body zp-body"></div>';
      document.body.appendChild(el);
      var p = {
        el: el, head: el.querySelector(".sp-head"), body: el.querySelector(".sp-body"),
        onClose: null,
        open: function () {
          if (el.classList.contains("show")) return;
          el.classList.add("show");
          window.__mPagePush(p.close);
        },
        close: function () {
          if (!el.classList.contains("show")) return;
          window.__mPagePop(p.close);
          p.el.classList.remove("show");
          if (p.onClose) { try { p.onClose(); } catch (e) {} }
        }
      };
      return p;
    }

    /* ---------- 共享文件夹选择器：浏览目录并返回绝对路径 ---------- */
    function pickFolder(opts) {
      opts = opts || {};
      var title = opts.title || "选择文件夹";
      var startPath = opts.path || curState().path || "";
      var allowFiles = !!opts.files;
      return new Promise(function (resolve) {
        var mask = document.createElement("div");
        mask.className = "ext-pick-mask show";
        mask.innerHTML =
          '<div class="ext-pick">' +
            '<div class="ext-pick-hd"><span class="ext-pick-title">' + esc(title) + "</span>" +
            '<button type="button" data-pick="close" title="关闭">✕</button></div>' +
            '<div class="ext-pick-bar"><div class="ext-pick-cur"></div>' +
            '<button type="button" class="ext-mini-btn" data-pick="root">数据根目录</button>' +
            '<button type="button" class="ext-mini-btn" data-pick="up">↑ 上一级</button>' +
            '<button type="button" class="ext-mini-btn" data-pick="new">＋ 新建</button></div>' +
            '<div class="ext-pick-list"></div>' +
            '<div class="ext-pick-foot">' +
            '<button type="button" class="ext-btn" data-pick="close">取消</button>' +
            '<button type="button" class="ext-btn primary" data-pick="ok">选择此' + (allowFiles ? "路径" : "文件夹") + "</button>" +
            "</div></div>";
        document.body.appendChild(mask);
        var curPath = "", curAbs = "";
        var listEl = mask.querySelector(".ext-pick-list");
        var curEl = mask.querySelector(".ext-pick-cur");
        function done(val) {
          if (mask.parentNode) mask.parentNode.removeChild(mask);
          resolve(val);
        }
        async function load(p) {
          listEl.innerHTML = '<div class="ext-empty">加载中…</div>';
          try {
            var d = await api("/api/files?path=" + encodeURIComponent(p || "") + "&hidden=0");
            curPath = d.current_path || "";
            curAbs = d.current_path_abs || curPath || "/";
            curEl.textContent = curAbs;
            var items = (d.items || []).filter(function (it) { return allowFiles || it.is_dir; });
            items.sort(function (a, b) {
              if (!!a.is_dir !== !!b.is_dir) return a.is_dir ? -1 : 1;
              return String(a.name).localeCompare(String(b.name), "zh-CN");
            });
            listEl._items = items;
            listEl.innerHTML = items.length ? items.map(function (it, i) {
              return '<div class="ext-pick-item" data-pick-idx="' + i + '">' +
                (it.is_dir ? "📁 " : "📄 ") + esc(it.name) + "</div>";
            }).join("") : '<div class="ext-empty">没有可选' + (allowFiles ? "项目" : "子文件夹") + "</div>";
          } catch (e) { listEl.innerHTML = '<div class="ext-empty">加载失败：' + esc(e.message) + "</div>"; }
        }
        mask.onclick = async function (e) {
          var b = e.target.closest("[data-pick]");
          if (b) {
            var act = b.getAttribute("data-pick");
            if (act === "close") { done(null); return; }
            if (act === "root") { load(""); return; }
            if (act === "up") { load(curPath ? curPath.replace(/\/+$/, "").replace(/\/[^/]+$/, "") : ""); return; }
            if (act === "ok") { done(curAbs || curPath || "/"); return; }
            if (act === "new") {
              var nm = prompt("新文件夹名称：");
              if (!nm || !nm.trim()) return;
              try {
                await api("/api/new-folder", { method: "POST", headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({ parent: curAbs, name: nm.trim() }) });
                load(curAbs);
              } catch (err) { toast("新建失败：" + err.message, "err"); }
              return;
            }
          }
          var it = e.target.closest("[data-pick-idx]");
          if (it) {
            var item = (listEl._items || [])[+it.getAttribute("data-pick-idx")];
            if (!item) return;
            if (item.is_dir) load(joinPath(curAbs, item.name));
            else done(joinPath(curAbs, item.name));
          }
        };
        load(startPath);
      });
    }

    /* 与桌面版共用违规字打码设置与词库 */
    var _maskTrie = null, _maskCfg = null, _maskBase = "";
    function parseWords(text) {
      var root = Object.create(null), maxLen = 0;
      String(text || "").split(/\r?\n/).forEach(function (line) {
        if (!line || line.charAt(0) === "#") return;
        line.split(/[,，、\s]+/).forEach(function (part) {
          var w = part.trim().toLowerCase();
          if (!w || (/^[\x00-\x7f]+$/.test(w) && w.length < 4)) return;
          var node = root;
          for (var i = 0; i < w.length; i++) {
            var ch = w.charAt(i);
            node = node[ch] || (node[ch] = Object.create(null));
          }
          node.__end = 1;
          if (w.length > maxLen) maxLen = w.length;
        });
      });
      return { root: root, maxLen: maxLen };
    }
    function buildTrie(extra) {
      _maskTrie = parseWords((_maskBase || "") + "\n" + String(extra || ""));
    }
    function maskText(s) {
      if (!_maskCfg || !_maskCfg.mask_title || !_maskTrie || s == null) return s;
      var str = String(s);
      if (!str) return str;
      var low = str.toLowerCase(), root = _maskTrie.root, maxLen = _maskTrie.maxLen;
      var out = "", i = 0, hit = false;
      while (i < str.length) {
        var node = root, m = 0;
        for (var j = i; j < str.length && j - i < maxLen; j++) {
          node = node[low.charAt(j)];
          if (!node) break;
          if (node.__end) m = j - i + 1;
        }
        if (m) { out += "✴".repeat(m); i += m; hit = true; }
        else { out += str.charAt(i); i++; }
      }
      if (!hit) return str;
      if (_maskCfg.mask_strict) {
        var mm = /(\.[a-z0-9]{1,8})$/i.exec(str);
        return "✴".repeat(mm ? str.length - mm[0].length : str.length) + (mm ? mm[0] : "");
      }
      return out;
    }
    function ensureMask(cfg, done) {
      _maskCfg = (cfg && cfg.settings) || {};
      if (!_maskCfg.mask_title) { done(); return; }
      if (_maskTrie) { done(); return; }
      fetch("/static/sensitive_words.txt", { cache: "force-cache" })
        .then(function (r) { return r && r.ok ? r.text() : ""; })
        .then(function (txt) { _maskBase = txt; buildTrie(_maskCfg.mask_extra); })
        .catch(function () { })
        .then(done);
    }

    /* ---------- 1. 视频播放历史记录 ---------- */
    function openPlayHistory() {
      var p = extPage("extPlayHistPage", "🎬 视频播放历史记录",
        '<button type="button" class="ext-ph-ref" title="刷新">⟳</button>' +
        '<button type="button" class="ext-ph-clear ext-txt" title="清空">清空</button>');
      p.open();
      async function load() {
        p.body.innerHTML = '<div class="ext-empty">加载中…</div>';
        try {
          var all = await Promise.all([api("/api/video_play_stats"), api("/api/video_play_stats/traffic"), api("/api/dl/settings")]);
          var playFiles = (all[0] && all[0].files) || {}, trafFiles = (all[1] && all[1].files) || {};
          var keys = Array.from(new Set(Object.keys(playFiles).concat(Object.keys(trafFiles))));
          var rows = keys.map(function (k) {
            var pl = playFiles[k] || {}, tr = trafFiles[k] || {};
            return {
              path: k, name: baseName(k),
              seconds: Math.max(0, +pl.seconds || 0), plays: Math.max(0, +pl.plays || 0),
              bytes: Math.max(0, +tr.bytes || 0), todayBytes: Math.max(0, +tr.todayBytes || 0),
              lastAt: Math.max(+pl.lastAt || 0, +tr.lastAt || 0)
            };
          }).sort(function (a, b) { return b.lastAt - a.lastAt; });
          var secs = rows.reduce(function (s, r) { return s + r.seconds; }, 0);
          var plays = rows.reduce(function (s, r) { return s + r.plays; }, 0);
          var bytes = rows.reduce(function (s, r) { return s + r.bytes; }, 0);
          var today = rows.reduce(function (s, r) { return s + r.todayBytes; }, 0);
          function render() {
            p.body.innerHTML =
              '<div class="ext-stats">' +
                '<div class="ext-stat"><div class="ext-stat-k">累计播放时长</div><div class="ext-stat-v">' + esc(fmtDur(secs)) + "</div></div>" +
                '<div class="ext-stat"><div class="ext-stat-k">累计起播次数</div><div class="ext-stat-v">' + plays + " 次</div></div>" +
                '<div class="ext-stat"><div class="ext-stat-k">累计播放流量</div><div class="ext-stat-v">' + esc(fmtSize(bytes)) + "</div></div>" +
                '<div class="ext-stat"><div class="ext-stat-k">今日播放流量</div><div class="ext-stat-v">' + esc(fmtSize(today)) + "</div></div>" +
              "</div>" +
              (rows.length ? rows.map(function (r) {
                return '<div class="ext-card"><div class="ext-card-hd"><span>🎬 ' + esc(maskText(r.name)) + "</span>" +
                  '<span class="ext-badge">' + r.plays + " 次</span></div>" +
                  '<div class="ext-card-sub">' + esc(maskText(r.path)) + "</div>" +
                  '<div class="ext-card-sub">累计 ' + esc(fmtDur(r.seconds)) + " · 流量 " + esc(fmtSize(r.bytes)) +
                  " · 最近 " + esc(fmtTs(r.lastAt)) + "</div>" +
                  '<div class="ext-card-acts"><button type="button" class="ext-btn primary" data-ph-play="' + esc(r.path) + '">▶ 播放</button>' +
                  '<button type="button" class="ext-btn danger" data-ph-del="' + esc(r.path) + '">清零记录</button></div></div>';
              }).join("") : '<div class="ext-empty">暂无视频播放历史，播放视频后会自动记录</div>');
          }
          ensureMask(all[2], render);
        } catch (e) { p.body.innerHTML = '<div class="ext-empty">加载失败：' + esc(e.message) + "</div>"; }
      }
      p.head.querySelector(".ext-ph-ref").onclick = load;
      p.head.querySelector(".ext-ph-clear").onclick = function () {
        confirmBox({
          title: "清空播放历史", message: "确定清空全部视频播放记录与流量统计？", danger: true,
          onOk: async function () {
            try {
              await api("/api/video_play_stats/reset", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
              await api("/api/video_play_stats/traffic/reset", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
              toast("已清空播放历史", "ok"); load();
            } catch (e) { toast("清空失败：" + e.message, "err"); }
          }
        });
      };
      p.body.onclick = async function (e) {
        var play = e.target.closest("[data-ph-play]");
        if (play) {
          var path = play.getAttribute("data-ph-play");
          p.close(); window.__mobileVpOpenVideo({ name: baseName(path) }, path, []);
          return;
        }
        var del = e.target.closest("[data-ph-del]");
        if (del) {
          var dp = del.getAttribute("data-ph-del");
          try {
            await api("/api/video_play_stats/reset", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path: dp }) });
            await api("/api/video_play_stats/traffic/reset", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path: dp }) });
            toast("已清零该视频记录", "ok"); load();
          } catch (err) { toast("清零失败：" + err.message, "err"); }
        }
      };
      load();
    }

    /* ---------- 2. 保险箱 ---------- */
    function openVault() {
      var p = extPage("extVaultPage", "🔐 保险箱", '<button type="button" class="ext-va-lock" title="锁定">🔒</button>');
      p.open();
      var st = { enabled: false, unlocked: false, items: [] };
      async function load() {
        p.body.innerHTML = '<div class="ext-empty">加载中…</div>';
        try {
          var s = await api("/api/vault/status");
          st.enabled = !!s.enabled; st.unlocked = !!s.unlocked;
          st.items = st.unlocked ? ((await api("/api/vault/list")).items || []) : [];
        } catch (e) { p.body.innerHTML = '<div class="ext-empty">加载失败：' + esc(e.message) + "</div>"; return; }
        render();
      }
      function render() {
        var h = "";
        if (!st.enabled) {
          h = '<div class="ext-card"><div class="ext-card-hd">设置保险箱密码</div>' +
            '<div class="ext-card-sub">文件以 AES-256-GCM 加密保存；请牢记密码，忘记后无法找回。</div>' +
            '<input class="ext-input" id="extVaultPw1" type="password" placeholder="设置密码（至少 6 位）">' +
            '<input class="ext-input" id="extVaultPw2" type="password" placeholder="再次输入密码">' +
            '<div class="ext-card-acts"><button type="button" class="ext-btn primary" id="extVaultSetup">启用保险箱</button></div></div>';
        } else if (!st.unlocked) {
          h = '<div class="ext-card"><div class="ext-card-hd">🔒 保险箱已锁定</div>' +
            '<input class="ext-input" id="extVaultPw1" type="password" placeholder="输入保险箱密码">' +
            '<div class="ext-card-acts"><button type="button" class="ext-btn primary" id="extVaultUnlock">解锁</button></div></div>';
        } else {
          h = '<div class="ext-card"><div class="ext-card-hd">🔓 已解锁 · ' + st.items.length + " 项</div>" +
            '<div class="ext-card-sub">「上传文件」会加密存入保险箱；受保护路径仅登记访问保护，源文件不会移动或删除。</div>' +
            '<div class="ext-card-acts"><button type="button" class="ext-btn primary" id="extVaultUploadBtn">📤 上传加密文件</button>' +
            '<button type="button" class="ext-btn" id="extVaultAddPath">📁 加入保护路径</button>' +
            '<input type="file" id="extVaultFile" multiple hidden></div></div>';
          if (st.items.length) {
            h += st.items.map(function (it) {
              var isPath = !!it.path;
              return '<div class="ext-card" data-va-id="' + esc(it.id) + '"><div class="ext-card-hd">' +
                (isPath ? (it.is_dir ? "📁 " : "📄 ") : "🔐 ") + esc(it.name) + "</div>" +
                '<div class="ext-card-sub">' + esc(isPath ? it.path : "加密文件") + "</div>" +
                '<div class="ext-card-sub">' + esc(fmtSize(it.size || 0)) + " · " + esc(fmtTs(it.mtime || it.created)) + "</div>" +
                '<div class="ext-card-acts">' + (isPath ? "" : '<button type="button" class="ext-btn" data-va-dl="' + esc(it.id) + '">下载</button>') +
                '<button type="button" class="ext-btn danger" data-va-del="' + esc(it.id) + '">' + (isPath ? "移出保险箱" : "删除") + "</button></div></div>";
            }).join("");
          } else h += '<div class="ext-empty">保险箱还没有内容</div>';
        }
        p.body.innerHTML = h;
        var setup = document.getElementById("extVaultSetup");
        if (setup) setup.onclick = async function () {
          var a = document.getElementById("extVaultPw1").value, b = document.getElementById("extVaultPw2").value;
          if (a.length < 6) { toast("密码至少 6 位", "err"); return; }
          if (a !== b) { toast("两次密码不一致", "err"); return; }
          try { await api("/api/vault/setup", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ password: a }) }); toast("保险箱已启用", "ok"); load(); }
          catch (e) { toast("设置失败：" + e.message, "err"); }
        };
        var unlock = document.getElementById("extVaultUnlock");
        if (unlock) unlock.onclick = async function () {
          var pw = document.getElementById("extVaultPw1").value;
          try { await api("/api/vault/unlock", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ password: pw }) }); load(); }
          catch (e) { toast("解锁失败：" + e.message, "err"); }
        };
        var addPathBtn = document.getElementById("extVaultAddPath");
        if (addPathBtn) addPathBtn.onclick = async function () {
          var chosen = await pickFolder({ title: "选择加入保护的文件或文件夹", files: true });
          if (!chosen) return;
          try {
            var d = await api("/api/vault/add", { method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ paths: [chosen] }) });
            toast("已加入保护：" + (d.added || 0) + " 项", "ok"); load();
          } catch (err) { toast("加入失败：" + err.message, "err"); }
        };
        var upBtn = document.getElementById("extVaultUploadBtn");
        if (upBtn) {
          var fileInp = document.getElementById("extVaultFile");
          upBtn.onclick = function () { fileInp.click(); };
          fileInp.onchange = async function () {
            var files = Array.from(fileInp.files || []);
            if (!files.length) return;
            toast("正在加密上传 " + files.length + " 个文件…", "info");
            for (var i = 0; i < files.length; i++) {
              var fd = new FormData(); fd.append("file", files[i]);
              try {
                await api("/api/vault/upload", { method: "POST", body: fd });
              } catch (e) { toast("上传失败：" + e.message, "err"); }
            }
            toast("上传完成", "ok"); load();
          };
        }
      }
      p.head.querySelector(".ext-va-lock").onclick = async function () {
        if (!st.enabled || !st.unlocked) { toast("保险箱尚未解锁", "info"); return; }
        try { await api("/api/vault/lock", { method: "POST" }); toast("已锁定", "ok"); load(); }
        catch (e) { toast("锁定失败：" + e.message, "err"); }
      };
      p.body.onclick = function (e) {
        var dl = e.target.closest("[data-va-dl]");
        if (dl) { location.href = "/api/vault/download/" + encodeURIComponent(dl.getAttribute("data-va-dl")); return; }
        var del = e.target.closest("[data-va-del]");
        if (del) {
          var id = del.getAttribute("data-va-del");
          var it = st.items.find(function (x) { return x.id === id; });
          confirmBox({
            title: it && it.path ? "移出保险箱" : "删除加密文件",
            message: it && it.path ? "仅取消保护，源文件不会被删除。确定继续？" : "删除后无法恢复，确定继续？",
            danger: !(it && it.path),
            onOk: async function () {
              try {
                var d = await api("/api/vault/delete", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: id }) });
                st.items = d.items || []; toast("已处理", "ok"); render();
              } catch (err) { toast("操作失败：" + err.message, "err"); }
            }
          });
        }
      };
      load();
    }

    /* ---------- 3. 上传记录 ---------- */
    function openUploadRecords() {
      var p = extPage("extUploadPage", "📤 上传记录", '<button type="button" class="ext-up-ref" title="刷新">⟳</button><button type="button" class="ext-up-clear ext-txt" title="清空">清空</button>');
      p.open();
      async function load() {
        p.body.innerHTML = '<div class="ext-empty">加载中…</div>';
        try {
          var d = await api("/api/files/upload_records?page=1&page_size=50");
          var items = d.items || [], stats = d.stats || {};
          p.body.innerHTML =
            '<div class="ext-stats">' +
              '<div class="ext-stat"><div class="ext-stat-k">记录总数</div><div class="ext-stat-v">' + (d.total || 0) + "</div></div>" +
              '<div class="ext-stat"><div class="ext-stat-k">成功 / 失败</div><div class="ext-stat-v">' + esc((stats.ok || 0) + " / " + (stats.fail || 0)) + "</div></div>" +
            "</div>" +
            (items.length ? items.map(function (it) {
              return '<div class="ext-card"><div class="ext-card-hd">' + esc(it.name || it.rel || "未命名") +
                '<span class="ext-badge ' + (it.ok ? "ok" : "fail") + '">' + (it.ok ? "成功" : "失败") + "</span></div>" +
                '<div class="ext-card-sub">' + esc(it.dir || "") + "</div>" +
                '<div class="ext-card-sub">' + esc(fmtSize(it.size || 0)) + " · " + esc(it.ts || "") + " · " + esc(it.user || "-") + "</div>" +
                (it.ok && it.dir ? '<div class="ext-card-acts"><button type="button" class="ext-btn" data-up-dir="' + esc(it.dir) + '">打开所在目录</button></div>' : "") +
                "</div>";
            }).join("") : '<div class="ext-empty">还没有上传记录</div>');
        } catch (e) { p.body.innerHTML = '<div class="ext-empty">加载失败：' + esc(e.message) + "</div>"; }
      }
      p.head.querySelector(".ext-up-ref").onclick = load;
      p.head.querySelector(".ext-up-clear").onclick = function () {
        confirmBox({ title: "清空上传记录", message: "确定清空全部上传记录？", danger: true, onOk: async function () {
          try { await api("/api/files/upload_records/clear", { method: "POST" }); toast("已清空上传记录", "ok"); load(); }
          catch (e) { toast("清空失败：" + e.message, "err"); }
        }});
      };
      p.body.onclick = function (e) {
        var b = e.target.closest("[data-up-dir]");
        if (b) {
          var dir = b.getAttribute("data-up-dir");
          p.close();
          if (window.__mobileGoto) window.__mobileGoto(dir);
          else toast("无法跳转目录", "err");
        }
      };
      load();
    }

    /* ---------- 4. 版本历史 ---------- */
    function openVersions() {
      var p = extPage("extVerPage", "🕒 版本历史",
        '<button type="button" class="ext-ver-dir ext-txt" title="切换目录">📁 切换目录</button>');
      p.open();
      var curFile = null, viewDir = curState().path || "/", viewItems = curState().items || [];
      function renderFiles() {
        var files = (viewItems || []).filter(function (it) { return !it.is_dir; });
        p.body.innerHTML =
          '<div class="ext-card"><div class="ext-card-hd">选择文件查看历史版本</div>' +
          '<div class="ext-card-sub">当前目录：' + esc(viewDir) + "</div>" +
          (files.length ? '<div class="ext-card-acts" style="flex-direction:column;align-items:stretch">' +
            files.map(function (it) {
              return '<button type="button" class="ext-btn" data-ver-file="' + esc(joinPath(viewDir, it.name)) + '" style="text-align:left">' + esc(it.name) + "</button>";
            }).join("") + "</div>" : '<div class="ext-empty">当前目录没有文件</div>') + "</div>";
      }
      p.head.querySelector(".ext-ver-dir").onclick = async function () {
        var chosen = await pickFolder({ title: "选择查看版本的文件所在目录", path: viewDir });
        if (!chosen) return;
        try {
          var d = await api("/api/files?path=" + encodeURIComponent(chosen) + "&hidden=0");
          viewDir = d.current_path_abs || chosen;
          viewItems = d.items || [];
          renderFiles();
        } catch (e) { toast("加载目录失败：" + e.message, "err"); }
      };
      async function loadFile(path) {
        curFile = path;
        p.body.innerHTML = '<div class="ext-empty">加载中…</div>';
        try {
          var d = await api("/api/versions/list?path=" + encodeURIComponent(path));
          var vers = d.versions || [];
          p.body.innerHTML =
            '<div class="ext-card"><div class="ext-card-hd">📄 ' + esc(baseName(path)) + '</div>' +
            '<div class="ext-card-sub">' + esc(path) + "</div>" +
            '<div class="ext-card-acts"><button type="button" class="ext-btn" id="extVerBack">« 返回文件列表</button>' +
            '<button type="button" class="ext-btn primary" id="extVerSnap">保存当前快照</button></div></div>' +
            (vers.length ? vers.map(function (v) {
              return '<div class="ext-card"><div class="ext-card-hd">v' + esc(v.ver) + " · " + esc(fmtTs(v.created || v.time)) + "</div>" +
                '<div class="ext-card-sub">' + esc(v.note || v.user || "") + "</div>" +
                '<div class="ext-card-acts"><button type="button" class="ext-btn primary" data-ver-restore="' + esc(v.id) + '">恢复此版本</button>' +
                '<button type="button" class="ext-btn danger" data-ver-del="' + esc(v.id) + '">删除</button></div></div>';
            }).join("") : '<div class="ext-empty">该文件还没有历史版本</div>');
          document.getElementById("extVerBack").onclick = function () { renderFiles(); };
          document.getElementById("extVerSnap").onclick = async function () {
            try { await api("/api/versions/snapshot", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path: path }) }); toast("已保存快照", "ok"); loadFile(path); }
            catch (err) { toast("保存失败：" + err.message, "err"); }
          };
        } catch (e) { p.body.innerHTML = '<div class="ext-empty">加载失败：' + esc(e.message) + "</div>"; }
      }
      p.body.onclick = async function (e) {
        var fb = e.target.closest("[data-ver-file]");
        if (fb) { loadFile(fb.getAttribute("data-ver-file")); return; }
        var rb = e.target.closest("[data-ver-restore]");
        if (rb) {
          var vid = rb.getAttribute("data-ver-restore");
          confirmBox({ title: "恢复版本", message: "将用该版本覆盖当前文件内容，确定继续？", onOk: async function () {
            try { await api("/api/versions/restore", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: vid }) }); toast("已恢复版本", "ok"); loadFile(curFile); }
            catch (err) { toast("恢复失败：" + err.message, "err"); }
          }});
          return;
        }
        var db = e.target.closest("[data-ver-del]");
        if (db) {
          var did = db.getAttribute("data-ver-del");
          confirmBox({ title: "删除版本", message: "确定删除这个历史版本？", danger: true, onOk: async function () {
            try { await api("/api/versions/delete", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: did }) }); toast("已删除版本", "ok"); loadFile(curFile); }
            catch (err) { toast("删除失败：" + err.message, "err"); }
          }});
        }
      };
      renderFiles();
    }

    /* ---------- 5. 文件去重 ---------- */
    function openDup() {
      var p = extPage("extDupPage", "🧩 文件去重", '<button type="button" class="ext-dup-scan ext-txt" title="扫描">扫描</button>');
      p.open();
      var token = null, timer = null;
      function stop() { if (timer) { clearInterval(timer); timer = null; } }
      function renderConfig(msg) {
        stop();
        p.body.innerHTML =
          '<div class="ext-card"><div class="ext-card-hd">选择扫描目录</div>' +
          '<div class="ext-card-sub">点 📁 浏览选择文件夹，或手动输入绝对路径</div>' +
          '<div class="ext-path-row"><input class="ext-input" id="extDupRoot" placeholder="扫描目录" value="' + esc(curState().path || "/") + '">' +
          '<button type="button" class="ext-mini-btn" id="extDupPick" title="选择文件夹">📁</button></div>' +
          '<div class="ext-card-acts">' +
          '<button type="button" class="ext-btn" id="extDupCur">当前目录</button>' +
          '<button type="button" class="ext-btn" id="extDupRootBtn">数据根目录</button>' +
          '<span class="ext-card-sub" style="margin:0;align-self:center">忽略小于</span>' +
          '<input class="ext-input" id="extDupMin" type="number" min="0" value="1" style="width:76px;margin:0">' +
          '<span class="ext-card-sub" style="margin:0;align-self:center">字节</span></div>' +
          '<div class="ext-card-acts"><button type="button" class="ext-btn primary" id="extDupStart">开始扫描</button></div></div>' +
          (msg ? '<div class="ext-empty">' + esc(msg) + "</div>" : "");
      }
      function renderGroups(groups) {
        var totalDup = groups.reduce(function (s, g) { return s + Math.max(0, (g.files || g.items || []).length - 1); }, 0);
        p.body.innerHTML =
          '<div class="ext-card"><div class="ext-card-hd">扫描完成</div>' +
          '<div class="ext-card-sub">发现 ' + groups.length + " 组重复文件，可删除 " + totalDup + " 个多余副本（删除后进回收站）</div>" +
          '<div class="ext-card-acts"><button type="button" class="ext-btn" id="extDupAgain">重新选择目录</button></div></div>' +
          (groups.length ? groups.map(function (g, gi) {
            var files = g.files || g.items || [];
            return '<div class="ext-card"><div class="ext-card-hd">组 ' + (gi + 1) + " · " + esc(fmtSize(g.size || (files[0] && files[0].size) || 0)) + "</div>" +
              files.map(function (f, fi) {
                var path = typeof f === "string" ? f : (f.path || f.abs || "");
                return '<div class="ext-card-sub" style="display:flex;align-items:center;gap:6px">' +
                  '<button type="button" class="ext-btn danger" data-dup-del="' + esc(path) + '" title="删除此副本"' + (fi === 0 ? " disabled" : "") + ">✕</button>" +
                  "<span>" + esc(path) + "</span></div>";
              }).join("") + "</div>";
          }).join("") : '<div class="ext-empty">未发现重复文件</div>');
      }
      async function start() {
        stop();
        var rootEl = document.getElementById("extDupRoot");
        var minEl = document.getElementById("extDupMin");
        var root = rootEl ? rootEl.value.trim() : (curState().path || "/");
        var minSize = Math.max(0, parseInt(minEl && minEl.value, 10) || 0);
        if (!root) { toast("请先选择扫描目录", "err"); return; }
        p.body.innerHTML =
          '<div class="ext-card"><div class="ext-card-hd">扫描目录：' + esc(root) + '</div>' +
          '<div class="ext-empty" id="extDupProg" style="padding:14px 0">正在启动扫描…</div>' +
          '<div class="ext-card-acts"><button type="button" class="ext-btn danger" id="extDupCancel">取消扫描</button></div></div>';
        try {
          var s = await api("/api/dup/scan", { method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ root: root, min_size: minSize }) });
          token = s.token;
          timer = setInterval(async function () {
            try {
              var pr = await api("/api/dup/progress?token=" + encodeURIComponent(token));
              if (pr.status === "running") {
                var pe = document.getElementById("extDupProg");
                if (pe) pe.textContent = "正在扫描… 已发现 " + (pr.files_found || 0) + " 个文件";
                return;
              }
              stop();
              if (pr.status !== "done") {
                renderConfig("扫描失败：" + (pr.error || "未知错误"));
                return;
              }
              var g = await api("/api/dup/groups?token=" + encodeURIComponent(token));
              renderGroups(g.groups || []);
            } catch (e) { stop(); renderConfig("扫描失败：" + e.message); }
          }, 900);
        } catch (e) { renderConfig("启动扫描失败：" + e.message); }
      }
      p.body.onclick = async function (e) {
        if (e.target.closest("#extDupPick")) {
          var inp = document.getElementById("extDupRoot");
          var chosen = await pickFolder({ title: "选择扫描目录", path: (inp && inp.value.trim()) || curState().path });
          if (chosen && inp) inp.value = chosen;
          return;
        }
        if (e.target.closest("#extDupCur")) {
          var ci = document.getElementById("extDupRoot");
          if (ci) ci.value = curState().path || "/";
          return;
        }
        if (e.target.closest("#extDupRootBtn")) {
          var ri = document.getElementById("extDupRoot");
          if (ri) ri.value = "/";
          return;
        }
        if (e.target.closest("#extDupStart")) { start(); return; }
        if (e.target.closest("#extDupAgain")) { renderConfig(); return; }
        if (e.target.closest("#extDupCancel")) {
          try { if (token) await api("/api/dup/cancel", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ token: token }) }); } catch (ign) {}
          renderConfig("已取消扫描");
          return;
        }
        var b = e.target.closest("[data-dup-del]");
        if (!b) return;
        var path = b.getAttribute("data-dup-del");
        confirmBox({ title: "删除重复文件", message: "确定删除 " + path + "？（可在回收站恢复）", danger: true, onOk: async function () {
          try {
            await api("/api/delete", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ paths: [path] }) });
            toast("已删除", "ok");
            if (token) { var g = await api("/api/dup/groups?token=" + encodeURIComponent(token)); renderGroups(g.groups || []); }
          } catch (err) { toast("删除失败：" + err.message, "err"); }
        }});
      };
      p.onClose = stop;
      renderConfig();
    }

    /* ---------- 6. 目录对比 ---------- */
    function openDirCompare() {
      var p = extPage("extDcmpPage", "📂 目录对比", '<button type="button" class="ext-dc-go ext-txt" title="开始对比">对比</button>');
      p.open();
      var timer = null;
      function stop() { if (timer) { clearInterval(timer); timer = null; } }
      function renderSelect() {
        stop();
        p.body.innerHTML =
          '<div class="ext-card"><div class="ext-card-hd">选择两个目录</div>' +
          '<div class="ext-card-sub">点 📁 浏览选择文件夹，也可直接输入完整路径</div>' +
          '<div class="ext-row-label">左目录（基准）</div>' +
          '<div class="ext-path-row"><input class="ext-input" id="extDcLeft" placeholder="左侧目录" value="' + esc(curState().path || "/") + '">' +
          '<button type="button" class="ext-mini-btn" data-dc-pick="left" title="选择左目录">📁</button></div>' +
          '<div class="ext-row-label">右目录（对比）</div>' +
          '<div class="ext-path-row"><input class="ext-input" id="extDcRight" placeholder="右侧目录">' +
          '<button type="button" class="ext-mini-btn" data-dc-pick="right" title="选择右目录">📁</button></div>' +
          '<div class="ext-card-acts">' +
          '<button type="button" class="ext-btn" data-dc-quick="left:cur">左=当前目录</button>' +
          '<button type="button" class="ext-btn" data-dc-quick="right:cur">右=当前目录</button>' +
          '<button type="button" class="ext-btn" data-dc-quick="right:root">右=数据根目录</button></div>' +
          '<div class="ext-card-acts"><button type="button" class="ext-btn primary" id="extDcStart">开始对比</button></div></div>' +
          '<div class="ext-empty">选择左右两个目录后点「开始对比」</div>';
      }
      async function start() {
        stop();
        var leftEl = document.getElementById("extDcLeft"), rightEl = document.getElementById("extDcRight");
        var left = leftEl ? leftEl.value.trim() : "";
        var right = rightEl ? rightEl.value.trim() : "";
        if (!left || !right) { toast("请填写左右两个目录", "err"); return; }
        p.body.innerHTML =
          '<div class="ext-card"><div class="ext-card-hd">正在对比</div>' +
          '<div class="ext-card-sub">左：' + esc(left) + "<br>右：" + esc(right) + "</div>" +
          '<div class="ext-empty" id="extDcProg" style="padding:14px 0">正在对比…</div></div>';
        try {
          var s = await api("/api/dircompare/scan", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ left: left, right: right, min_size: 0 }) });
          timer = setInterval(async function () {
            try {
              var pr = await api("/api/dircompare/progress?token=" + encodeURIComponent(s.token));
              if (pr.status === "running") return;
              stop();
              if (pr.status !== "done") { toast("对比失败：" + (pr.error || "未知错误"), "err"); return; }
              var d = await api("/api/dircompare/result?token=" + encodeURIComponent(s.token));
              var res = d.result || {};
              var c = res.counts || {};
              var sameCount = c.same != null ? c.same : (res.same_count || 0);
              var leftOnly = res.only_left || [];
              var rightOnly = res.only_right || [];
              var diff = res.different || [];
              function list(title, arr) {
                return '<div class="ext-card"><div class="ext-card-hd">' + title + " (" + arr.length + ")</div>" +
                  (arr.length ? arr.slice(0, 100).map(function (x) {
                    return '<div class="ext-card-sub">' + esc(typeof x === "string" ? x : (x.path || x.rel || JSON.stringify(x))) + "</div>";
                  }).join("") : '<div class="ext-card-sub">无</div>') + "</div>";
              }
              p.body.innerHTML =
                '<div class="ext-card"><div class="ext-card-hd">对比完成</div>' +
                '<div class="ext-card-sub">相同 ' + sameCount + " · 仅左 " + leftOnly.length + " · 仅右 " + rightOnly.length + " · 内容不同 " + diff.length + "</div>" +
                '<div class="ext-card-acts"><button type="button" class="ext-btn" id="extDcAgain">重新选择目录</button></div></div>' +
                list("仅左侧有", leftOnly) + list("仅右侧有", rightOnly) + list("内容不同", diff);
              document.getElementById("extDcAgain").onclick = renderSelect;
            } catch (e) { stop(); toast("对比失败：" + e.message, "err"); }
          }, 900);
        } catch (e) { toast("启动对比失败：" + e.message, "err"); }
      }
      p.body.onclick = async function (e) {
        var pick = e.target.closest("[data-dc-pick]");
        if (pick) {
          var side = pick.getAttribute("data-dc-pick");
          var inp = document.getElementById(side === "left" ? "extDcLeft" : "extDcRight");
          var chosen = await pickFolder({ title: "选择" + (side === "left" ? "左" : "右") + "目录",
            path: (inp && inp.value.trim()) || curState().path });
          if (chosen && inp) inp.value = chosen;
          return;
        }
        var quick = e.target.closest("[data-dc-quick]");
        if (quick) {
          var parts = quick.getAttribute("data-dc-quick").split(":");
          var qi = document.getElementById(parts[0] === "left" ? "extDcLeft" : "extDcRight");
          if (qi) qi.value = parts[1] === "root" ? "/" : (curState().path || "/");
          return;
        }
        if (e.target.closest("#extDcStart")) start();
      };
      p.head.querySelector(".ext-dc-go").onclick = start;
      p.onClose = stop;
      renderSelect();
    }

    /* ---------- 7. 上传文件 ---------- */
    function openUpload() {
      var p = extPage("extUploadFilePage", "📤 上传文件");
      p.open();
      var target = curState().path || "/";
      function render() {
        p.body.innerHTML =
          '<div class="ext-card"><div class="ext-card-hd">上传到指定目录</div>' +
          '<div class="ext-card-sub">目标目录：' + esc(target) + "</div>" +
          '<div class="ext-card-acts">' +
          '<button type="button" class="ext-btn" id="extUpTarget">📁 选择目标目录</button>' +
          '<button type="button" class="ext-btn primary" id="extUpChoose">选择文件</button>' +
          '<button type="button" class="ext-btn" id="extUpChooseDir">上传文件夹</button></div>' +
          '<div class="ext-card-sub">单文件上限 25MB；上传完成后自动刷新列表</div>' +
          '<input type="file" id="extUpFiles" multiple hidden>' +
          '<input type="file" id="extUpDirFiles" multiple webkitdirectory hidden>' +
          '<div id="extUpResult"></div></div>';
      }
      async function send(files, paths, dirs) {
        if (!files || !files.length) return;
        var box = document.getElementById("extUpResult");
        if (box) box.innerHTML = '<div class="ext-empty" style="padding:16px 0">正在上传 ' + files.length + " 个文件…</div>";
        var fd = new FormData();
        fd.append("dir", target);
        files.forEach(function (f) { fd.append("files", f); });
        (paths || []).forEach(function (x) { fd.append("paths", x); });
        if (dirs && dirs.length) {
          fd.append("keep_structure", "1");
          dirs.forEach(function (x) { fd.append("dirs", x); });
        }
        try {
          var d = await api("/api/files/upload", { method: "POST", body: fd });
          var up = d.uploaded || [], skip = d.skipped || [];
          if (box) box.innerHTML =
            '<div class="ext-card-sub">成功 ' + up.length + " 个，跳过 " + skip.length + " 个</div>" +
            (up.length ? '<div class="ext-pre">' + esc(up.join("\n")) + "</div>" : "") +
            (skip.length ? '<div class="ext-pre">' + esc(skip.map(function (s) { return s.name + ": " + s.reason; }).join("\n")) + "</div>" : "");
          toast("上传完成：" + up.length + " 个文件", "ok");
          if (window.__mobileReload) window.__mobileReload();
        } catch (e) {
          if (box) box.innerHTML = '<div class="ext-empty">上传失败：' + esc(e.message) + "</div>";
          toast("上传失败：" + e.message, "err");
        }
      }
      p.body.onclick = async function (e) {
        if (e.target.closest("#extUpTarget")) {
          var chosen = await pickFolder({ title: "选择上传目标目录", path: target });
          if (chosen) { target = chosen; render(); }
          return;
        }
        if (e.target.closest("#extUpChoose")) { document.getElementById("extUpFiles").click(); return; }
        if (e.target.closest("#extUpChooseDir")) { document.getElementById("extUpDirFiles").click(); }
      };
      p.body.onchange = function (e) {
        if (e.target.id === "extUpFiles") {
          var fs = Array.from(e.target.files || []);
          send(fs, fs.map(function (f) { return f.name; }), []);
          e.target.value = "";
        } else if (e.target.id === "extUpDirFiles") {
          var fs2 = Array.from(e.target.files || []);
          var paths = [], dirs = [];
          fs2.forEach(function (f) {
            var parts = String(f.webkitRelativePath || f.name).split("/");
            if (parts.length > 1) parts.shift();   // 去掉所选根目录名，保留其内部层级
            paths.push(parts.join("/"));
            for (var i = 1; i < parts.length; i++) {
              var d = parts.slice(0, i).join("/");
              if (dirs.indexOf(d) < 0) dirs.push(d);
            }
          });
          send(fs2, paths, dirs);
          e.target.value = "";
        }
      };
      render();
    }

    /* ---------- 8. AI 文件管理 ---------- */
    function openAI() {
      var p = extPage("extAiPage", "🤖 AI 文件管理",
        '<button type="button" class="ext-ai-new ext-txt" title="新会话">新会话</button>');
      p.open();
      var history = [], running = false, runId = "", offset = 0, pollTimer = null,
          curText = "", curBubble = null, sessionId = "", configured = false,
          thinking = null, stepRows = {};
      function uid() { return Date.now().toString(36) + Math.random().toString(36).slice(2, 10); }
      function stopPoll() { if (pollTimer) { clearInterval(pollTimer); pollTimer = null; } }
      function scrollBottom() {
        var chat = document.getElementById("extAiChat");
        if (chat) chat.scrollTop = chat.scrollHeight;
      }
      // 统一的「正在干活」气泡：等待模型 / 工具执行期间一直可见，避免空白像卡死
      function setThinking(text) {
        var chat = document.getElementById("extAiChat");
        if (!chat) return;
        if (!thinking) {
          thinking = document.createElement("div");
          thinking.className = "ext-ai-msg ai thinking";
          thinking.innerHTML = '<div class="bubble"><span class="ext-ai-spin"></span><span class="txt"></span></div>';
          chat.appendChild(thinking);
        }
        // 始终挪到最底部（后面又插入了步骤 / 气泡时）
        if (thinking.nextElementSibling) chat.appendChild(thinking);
        var t = thinking.querySelector(".txt");
        if (t) t.textContent = text || "思考中…";
        scrollBottom();
      }
      function clearThinking() {
        if (thinking && thinking.parentNode) thinking.parentNode.removeChild(thinking);
        thinking = null;
      }
      function bubbleEl(role, text) {
        var chat = document.getElementById("extAiChat");
        if (!chat) return null;
        var el = document.createElement("div");
        el.className = "ext-ai-msg " + role;
        el.innerHTML = '<div class="bubble"></div>';
        el.querySelector(".bubble").textContent = text || "";
        chat.insertBefore(el, thinking && thinking.parentNode === chat ? thinking : null);
        scrollBottom();
        return el;
      }
      function stepEl(text) {
        var chat = document.getElementById("extAiChat");
        if (!chat) return null;
        var el = document.createElement("div");
        el.className = "ext-ai-step";
        el.textContent = text;
        chat.insertBefore(el, thinking && thinking.parentNode === chat ? thinking : null);
        scrollBottom();
        return el;
      }
      function setRunning(on) {
        running = on;
        var send = document.getElementById("extAiSend"), stop = document.getElementById("extAiStop");
        if (send) send.style.display = on ? "none" : "";
        if (stop) stop.style.display = on ? "" : "none";
      }
      function render() {
        p.body.innerHTML =
          '<div class="ext-card"><div class="ext-card-hd">🤖 AI 文件管理</div>' +
          '<div class="ext-card-sub">当前目录：' + esc(curState().path || "/") + " · 权限：workspace（可读写当前目录）</div>" +
          '<div id="extAiCfg"></div></div>' +
          '<div class="ext-ai-chat" id="extAiChat"></div>' +
          '<div class="ext-ai-bar"><textarea class="ext-input" id="extAiInput" rows="2" placeholder="让 AI 整理 / 分析 / 操作当前目录…"></textarea>' +
          '<button type="button" class="ext-btn primary" id="extAiSend">发送</button>' +
          '<button type="button" class="ext-btn danger" id="extAiStop" style="display:none">停止</button></div>';
        history.forEach(function (m) {
          if (m.role === "user" || m.content) bubbleEl(m.role === "user" ? "user" : "ai", m.content);
        });
        var cfgBox = document.getElementById("extAiCfg");
        if (cfgBox && !configured) cfgBox.innerHTML =
          '<div class="ext-card-sub" style="color:#b42318">未检测到 AI 模型配置，请先在 IDE「设置 → AI」里配置接口后再使用。</div>';
        scrollBottom();
      }
      function handleEvent(ev) {
        var type = ev.type || "";
        if (type === "delta") {
          curText += ev.text || "";
          if (!curText.trim()) return;
          clearThinking();
          if (!curBubble) curBubble = bubbleEl("ai", "");
          curBubble.querySelector(".bubble").textContent = curText;
          scrollBottom();
        } else if (type === "step") {
          setThinking("执行中…");
          var tool = ev.tool || "工具";
          var row = stepEl("⚙ " + tool + "…");
          if (row) {
            row._tool = tool;
            if (ev.call_id) stepRows[ev.call_id] = row;
          }
          scrollBottom();
        } else if (type === "result") {
          var r = stepRows[ev.call_id];
          if (r) {
            var ok = ev.ok !== false;
            r.classList.add(ok ? "ok" : "bad");
            r.textContent = "⚙ " + (ev.tool || r._tool || "工具") + " " + (ok ? "✓" : "✗") +
              (ev.ms != null ? " " + ev.ms + "ms" : "");
            if (ev.summary) r.title = ev.summary;
            delete stepRows[ev.call_id];
          }
          if (running) setThinking("思考中…");
        } else if (type === "retry") {
          setThinking("接口重试中（第 " + (ev.attempt || 1) + " 次）…" + (ev.reason ? " " + ev.reason : ""));
        } else if (type === "ask") {
          setThinking("等待确认…");
          var ask = stepEl("⚠ 需要确认执行 " + (ev.tool || "工具"));
          if (ask) {
            ask.innerHTML = "";
            var span = document.createElement("span");
            span.textContent = "⚠ 确认 " + (ev.tool || "工具") + "：";
            var okBtn = document.createElement("button");
            okBtn.className = "ext-mini-btn"; okBtn.textContent = "允许";
            var noBtn = document.createElement("button");
            noBtn.className = "ext-mini-btn"; noBtn.textContent = "拒绝";
            okBtn.onclick = noBtn.onclick = async function () {
              okBtn.disabled = noBtn.disabled = true;
              try {
                await api("/api/ai/agent/approve", { method: "POST", headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({ run_id: runId, call_id: ev.call_id, allow: okBtn === this }) });
              } catch (e) { toast("确认失败：" + e.message, "err"); }
            };
            ask.appendChild(span); ask.appendChild(okBtn); ask.appendChild(noBtn);
          }
        } else if (type === "error") {
          clearThinking();
          bubbleEl("err", ev.error || "AI 运行出错");
        }
      }
      function poll() {
        stopPoll();
        pollTimer = setInterval(async function () {
          if (!runId) return;
          try {
            var d = await api("/api/ai/agent/events?run_id=" + encodeURIComponent(runId) + "&offset=" + offset);
            var evs = d.events || [];
            evs.forEach(handleEvent);
            offset = (d.next != null) ? d.next : (offset + evs.length);
            if (d.done) {
              stopPoll(); setRunning(false); clearThinking();
              if (curText.trim()) history.push({ role: "assistant", content: curText });
              curText = ""; curBubble = null; stepRows = {};
              if (window.__mobileReload) window.__mobileReload();
              try {
                await api("/api/ai/sessions", { method: "POST", headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({ id: sessionId, app: "files", root: curState().path || "",
                    title: (history.find(function (m) { return m.role === "user"; }) || {}).content || "AI 会话",
                    msgs: history }) });
              } catch (ign) {}
            }
          } catch (e) {
            stopPoll(); setRunning(false); clearThinking();
            bubbleEl("err", "连接中断：" + e.message);
          }
        }, 700);
      }
      async function send() {
        if (running) return;
        var inp = document.getElementById("extAiInput");
        var text = inp ? inp.value.trim() : "";
        if (!text) return;
        if (inp) inp.value = "";
        history.push({ role: "user", content: text });
        bubbleEl("user", text);
        setRunning(true);
        curText = ""; curBubble = null; offset = 0; stepRows = {};
        setThinking("思考中…");
        try {
          var d = await api("/api/ai/agent", { method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ repo: curState().path || "", messages: history, perm: "workspace",
              auto_run: "ask", web_search: false, image_tool: false, session_id: sessionId }) });
          if (!d.run_id) throw new Error(d.error || "启动失败");
          runId = d.run_id;
          poll();
        } catch (e) {
          clearThinking();
          setRunning(false);
          bubbleEl("err", e.message + (e.need_config ? "（请先在 IDE「设置 → AI」里配置模型接口）" : ""));
        }
      }
      p.body.onclick = function (e) {
        if (e.target.closest("#extAiSend")) send();
        else if (e.target.closest("#extAiStop")) {
          stopPoll();
          if (runId) api("/api/ai/agent/stop", { method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ run_id: runId }) }).catch(function () {});
          clearThinking();
          setRunning(false);
          stepEl("已停止");
        }
      };
      p.head.querySelector(".ext-ai-new").onclick = function () {
        stopPoll();
        if (runId && running) api("/api/ai/agent/stop", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ run_id: runId }) }).catch(function () {});
        clearThinking();
        history = []; runId = ""; offset = 0; curText = ""; curBubble = null; stepRows = {};
        sessionId = uid(); setRunning(false); render();
      };
      p.onClose = function () { stopPoll(); clearThinking(); };
      sessionId = uid();
      render();
      api("/api/ai/config").then(function (cfg) {
        configured = !!cfg.configured;
        var box = document.getElementById("extAiCfg");
        if (!box) return;
        if (!configured) box.innerHTML =
          '<div class="ext-card-sub" style="color:#b42318">未检测到 AI 模型配置，请先在 IDE「设置 → AI」里配置接口后再使用。</div>';
        else box.innerHTML = '<div class="ext-card-sub">AI 已就绪 · ' + esc((cfg.active && cfg.active.model) || "默认模型") + "</div>";
      }).catch(function () {});
    }

    /* ---------- 绑定更多菜单 ---------- */
    function bind(id, fn) {
      var el = document.getElementById(id);
      if (el) el.addEventListener("click", function () { closeMore(); fn(); });
    }
    bind("mmPlayHistBtn", openPlayHistory);
    bind("mmVaultBtn", openVault);
    bind("mmUploadBtn", openUploadRecords);
    bind("mmVerBtn", openVersions);
    bind("mmDupBtn", openDup);
    bind("mmDcmpBtn", openDirCompare);
    bind("mmAiBtn", openAI);
    bind("mmWorkBuddyBtn", function () { location.href = "/admin#workbuddy"; });
    bind("addUploadBtn", openUpload);
  })();
