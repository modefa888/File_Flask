  /* =====================================================================
   * 43 · 实时协作编辑（邀请共同编辑）· 多文件并行
   *   - 每个被共享的文件各有一条独立 WebSocket 连接（会话），互不影响
   *   - 可在多个标签页同时实时协作：各自同步文本、各自显示远端光标
   *   - 弹窗统一管理「协作中的文件」列表（创建 / 接入 / 载入 / 停止 / 邀请）
   * 依赖闭包内变量：$、esc、toast、copyText、uiConfirm、uiConfirmPop、
   *   active、tabs、findTab、openFile、activate
   * ===================================================================== */
  (function () {
    "use strict";

    const _COLORS = ["#e06c75", "#61afef", "#98c379", "#e5c07b", "#c678dd",
                     "#56b6c2", "#d19a66", "#ff79c6", "#7ee787", "#f78c6c"];
    const _rand = (n) => Math.floor(Math.random() * n);
    const _randColor = () => _COLORS[_rand(_COLORS.length)];
    /* 颜色由昵称确定（与服务端 color_for 同一算法）：同一个人刷新 / 换页面颜色都不变，
       否则「谁改的」记录会随每次刷新的随机色而变。 */
    const _colorFor = (name) => {
      const s = String(name == null ? "" : name).trim();
      if (!s) return _randColor();
      let h = 0;
      for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) % 1000000007;
      return _COLORS[h % _COLORS.length];
    };
    const _initial = (s) => (s || "?").trim().charAt(0).toUpperCase();
    const _enc = encodeURIComponent;

    // 全局状态：会话按 token 存放（一个共享文件 = 一个会话 = 一条连接）
    const S = {
      sessions: {},     // token -> session
      knownRooms: [],   // 服务端现存房间（含非本机会话），用于列表展示
      overlay: null,
      nameDraft: "",    // 昵称输入草稿（避免弹窗重绘时丢失）
      folded: {},       // 左侧列表按文件夹分组的折叠状态（key -> true=已折叠）
    };

    const _isOpen = (s) => !!(s && s.ws && s.ws.readyState === 1);
    // 连接中(0)或已连接(1)都算「活着」：避免 CONNECTING 阶段被误判为未连接而重复建连
    const _isLive = (s) => !!(s && s.ws && (s.ws.readyState === 0 || s.ws.readyState === 1));
    const _listSessions = () => Object.keys(S.sessions).map((t) => S.sessions[t]);
    const _anyConnected = () => _listSessions().some(_isLive);

    /* ---------------- 服务端现存房间 ---------------- */
    function _refreshRooms() {
      return fetch("/api/collab/rooms").then((r) => r.json())
        .then((d) => { S.knownRooms = (d && d.items) || []; _updateUI(); return S.knownRooms; })
        .catch(() => { _updateUI(); return S.knownRooms; });
    }

    /* ---------------- 顶栏按钮 / 弹窗刷新 ---------------- */
    function _updateTbBtn(on) {
      const btn = $("tbCollab");
      if (!btn) return;
      btn.classList.toggle("on", !!on);
      let dot = btn.querySelector(".c-dot");
      if (on && !dot) { dot = document.createElement("span"); dot.className = "c-dot"; btn.appendChild(dot); }
      else if (!on && dot) dot.remove();
    }

    function _updateUI() {
      _updateTbBtn(_anyConnected() || S.knownRooms.length > 0);
      _markTabs();
      _syncFab();
      if (!S.overlay) return;
      _updateCurFile();
      _updateCurPanel();
      _updateRoomsList();
    }

    /* 编辑器标签上的「协作中」标记：给所有标签重算一次（会话增删/连接变化时调用）。
       凡带此标记的标签，出现在编辑区就自动载入房间权威内容（见 _autoLoadTab）。 */
    function _markTabs() {
      (tabs || []).forEach((t) => {
        if (t.el && typeof window.IDECollabTabMark === "function") window.IDECollabTabMark(t.el, t);
        try { _autoLoadTab(t); } catch (e) {}
      });
    }
    window.IDECollabTabMark = function (el, tab) {
      if (!el || !tab) return;
      el.classList.toggle("tab-collab", !!_sessByPath(tab.path));
    };

    /* 某路径对应的协作会话（一个共享文件一条连接） */
    function _sessByPath(path) {
      if (!path) return null;
      for (const k in S.sessions) {
        const s = S.sessions[k];
        if (s && s.room && s.room.path === path) return s;
      }
      return null;
    }

    /* 「带协作标记的标签」自动载入：编辑器一出现（重开标签、长时间未打开导致绑定失效、
       刷新自动恢复后又被打开）就重新绑定并拉取房间最新文本，不必手动点「载入」。 */
    function _autoLoadTab(tab) {
      if (!tab || !tab.path || !tab.cm) return;
      const s = _sessByPath(tab.path);
      if (!s) return;                        // 没有会话就没标记，不打扰普通文件
      if (s.cm === tab.cm) return;           // 已绑定这个编辑器（也避免 _updateUI 反复触发）
      if (s._autoSkip === tab.cm) return;    // 用户拒绝过：不再自动载入这个编辑器
      if (tab.dirty) {                       // 本地有未保存改动：先确认，别静默覆盖
        s._autoSkip = tab.cm;                // 先记下，避免 _markTabs 反复触发时弹多个
        uiConfirmPop(tab.el || tab.cm.getWrapperElement(), {
          title: "载入协作内容",
          msg: "「" + (tab.name || _baseName(tab.path)) +
               "」有未保存的改动，载入房间里的最新内容会覆盖它们。确定继续？",
          okText: "载入", danger: true,
        }).then((ok) => {
          if (!ok) return;
          s._autoSkip = null;
          _bindAndLoad(s, tab);
        });
        return;
      }
      _bindAndLoad(s, tab);
    }

    /* 绑定到当前编辑器并拉一次权威文本；会话已掉线则先重连（welcome 会带回最新内容） */
    function _bindAndLoad(s, tab) {
      if (!_isLive(s)) {
        try {
          _connectSession(s.token, s.myName, s.myColor, _hostKeys()[s.token], { autoOpen: false });
        } catch (e) {}
        return;
      }
      if (active !== tab) s.wantFocus = false;  // 后台标签自动载入时不抢当前焦点
      _bindCM(s, tab.cm);                    // 指向当前编辑器（重开标签后旧编辑器已失效）
      if (_isOpen(s)) {                      // 拉一次权威文本，补齐未绑定期间错过的远端操作
        s.pending = [];
        try { s.ws.send(JSON.stringify({ type: "resync" })); } catch (e) {}
      }
    }

    /* 每次重绘标签后自动补上「协作中」标记。
       说明：00_preamble.js 属主为 root、当前进程无写权限，不便直接在其内部改 renderTab，
       这里对同一闭包内的 renderTab 做运行时包装（函数声明绑定可被重新赋值），效果一致。 */
    (function _wrapRenderTab() {
      if (typeof renderTab !== "function" || renderTab.__collabWrapped) return;
      const orig = renderTab;
      const wrapped = function (tab) {
        orig(tab);
        try { window.IDECollabTabMark(tab && tab.el, tab); } catch (e) {}
        try { _autoLoadTab(tab); } catch (e) {}    // 带协作标记的文件：标签一出现就自动载入
      };
      wrapped.__collabWrapped = true;
      try { renderTab = wrapped; } catch (e) {}
    })();

    /* ================= 悬浮按钮 +「分享前 / 当前」版本对比 ================= */
    let _fab = null, _diffOverlay = null, _topRight = null;

    /* 编辑区右上角容器：协作图例（谁改过）+ 停止分享 + 版本对比按钮 */
    function _ensureTopRight() {
      if (_topRight) return _topRight;
      _topRight = document.createElement("div");
      _topRight.className = "collab-topright";
      _topRight.innerHTML =
        '<div class="collab-online" id="collabOnline"></div>' +
        '<div class="collab-legend" id="collabLegend"></div>' +
        '<button class="collab-fab chat" id="collabChatBtn" data-tip-pos="bottom" ' +
          'title="打开实时聊天"><i class="bi bi-chat-dots"></i><span>聊天</span>' +
          '<span class="chat-unread" id="collabChatUnread" style="display:none"></span></button>' +
        '<button class="collab-fab manage" id="collabMemberMgmt" data-tip-pos="bottom" ' +
          'title="管理协作成员：增删白名单、踢出在线成员">' +
          '<i class="bi bi-people-fill"></i><span>成员管理</span></button>' +
        '<button class="collab-fab stop" id="collabShareStop" data-tip-pos="bottom" ' +
          'title="停止分享当前文件：所有协作者断开，邀请链接失效">' +
          '<i class="bi bi-stop-circle"></i><span>停止分享</span></button>';
      document.body.appendChild(_topRight);
      _topRight.querySelector("#collabShareStop").onclick = (e) => _stopShareCurrent(e.currentTarget);
      _topRight.querySelector("#collabMemberMgmt").onclick = (e) => _openMemberPanel(e.currentTarget);
      _topRight.querySelector("#collabChatBtn").onclick = (e) => _toggleChatDock(e.currentTarget);
      return _topRight;
    }
    function _ensureFab() {
      _ensureTopRight();
      if (_fab) return _fab;
      _fab = document.createElement("button");
      _fab.id = "collabDiffFab";
      _fab.className = "collab-fab";
      _fab.title = "对比「分享前」与「当前协作编辑后」的代码差异";
      _fab.innerHTML = '<i class="bi bi-file-diff"></i><span>版本对比</span>';
      _fab.onclick = _openDiff;
      _topRight.appendChild(_fab);
      return _fab;
    }

    function _positionTopRight() {
      if (!_topRight) return;
      // 没有任何可见协作元素（图例 / 按钮都没 .on）时容器本身不可见，不必读取布局定位：
      // 否则每次切标签（activeTabChanged → _syncFab）都会强制同步布局
      if (!_topRight.querySelector(".on")) return;
      const area = document.querySelector(".editorarea");
      if (!area) return;
      const r = area.getBoundingClientRect();
      if (!r.width) return;
      const top = Math.round(r.top + 46) + "px";
      const right = Math.round(Math.max(10, window.innerWidth - r.right + 14)) + "px";
      if (_topRight.style.top !== top) _topRight.style.top = top;
      if (_topRight.style.right !== right) _topRight.style.right = right;
    }

    /* 当前活动文件在协作中、且已在编辑区打开时显示右上角的图例与按钮 */
    function _syncFab() {
      const s = _activeSess();
      const cm = s && (s.cm || (active && active.cm));
      const el = _ensureFab();
      const on = !!(s && cm);
      const was = el.classList.contains("on");
      if (on) { if (!was) el.classList.add("on"); }
      else if (was) { el.classList.remove("on"); _closeDiff(); }
      // 「停止分享」与「版本对比」同条件显示：仅当前文件在协作中时出现
      const stop = _topRight && _topRight.querySelector("#collabShareStop");
      if (stop) stop.classList.toggle("on", on);
      // 「聊天」按钮：协作中可见
      const chatBtn = _topRight && _topRight.querySelector("#collabChatBtn");
      if (chatBtn) {
        chatBtn.classList.toggle("on", on);
        if (!on) { _closeChatDock(); _clearChatUnread(); }
      }
      // 「成员管理」仅房主可见（且当前文件在协作中）
      const mgmt = _topRight && _topRight.querySelector("#collabMemberMgmt");
      if (mgmt) {
        const hostOn = !!(on && s && s.isHost);
        mgmt.classList.toggle("on", hostOn);
        if (!hostOn) _closeMemberPanel();
      }
      _updateLegend();
      _updateOnline();
      _positionTopRight();
    }

    /* 编辑区右上角「停止分享」：停掉当前文件的协作（等同弹窗里的「停止该文件协作」） */
    function _stopShareCurrent(btn) {
      const s = _activeSess();
      if (!s) { toast("当前文件未在协作中", "warn"); return; }
      uiConfirmPop(btn, {
        title: "停止分享",
        msg: "停止分享「" + (s.room.name || _baseName(s.room.path || "")) +
             "」后所有协作者都会断开，且邀请链接失效。确定继续？",
        okText: "停止分享", danger: true,
      }).then((ok) => {
        if (!ok) return;
        _endSession(s.token, { stopRoom: true });
        toast("已停止分享：" + (s.room.name || _baseName(s.room.path || "")), "ok");
      });
    }

    let _diffState = null, _diffKey = null;

    function _closeDiff() {
      if (_diffOverlay) { _diffOverlay.remove(); _diffOverlay = null; }
      if (_diffKey) { document.removeEventListener("keydown", _diffKey, true); _diffKey = null; }
    }

    /* 在差异行之间跳转（dir=±1，首尾循环），并把该行滚动到视野中间 */
    function _diffJump(dir) {
      const st = _diffState;
      if (!st || !st.diffs.length) { toast("两者没有差异", "warn"); return; }
      st.ptr = (st.ptr + dir + st.diffs.length) % st.diffs.length;
      const bodyEl = _diffOverlay && _diffOverlay.querySelector(".collab-diff-body");
      if (!bodyEl) return;
      Array.prototype.forEach.call(bodyEl.querySelectorAll(".cd-cur"), (n) => n.classList.remove("cd-cur"));
      const el = bodyEl.children[st.diffs[st.ptr]];
      if (el) {
        el.classList.add("cd-cur");
        bodyEl.scrollTop = Math.max(0, el.offsetTop - bodyEl.clientHeight / 2 + el.offsetHeight / 2);
      }
      const lbl = _diffOverlay.querySelector("#cdPos");
      if (lbl) lbl.textContent = (st.ptr + 1) + " / " + st.diffs.length;
    }

    function _openDiff() {
      const s = _activeSess();
      if (!s) { toast("当前文件未在协作中", "warn"); return; }
      const cm = s.cm || (active && active.cm);
      const curText = cm ? cm.getValue() : "";
      const name = (s.room && s.room.name) || ((active && active.name) || "");
      fetch("/api/collab/" + _enc(s.token) + "/baseline")
        .then((r) => {
          if (!r.ok) throw new Error("接口返回 " + r.status + (r.status === 404 ? "（服务可能未重启）" : ""));
          return r.json();
        })
        .then((d) => {
          if (d && d.hasBaseline === false) {
            _renderDiffNotice(name, curText,
              "该房间创建于「版本对比」功能之前，没有『分享前』的快照。停止协作并重新创建房间后即可对比。");
            return;
          }
          _renderDiff(name, (d && d.text) || "", curText, _extOf(name), s);
        })
        .catch((e) => _renderDiffNotice(name, curText,
          "无法获取「分享前」的版本：" + ((e && e.message) || e) +
          "。若刚更新过代码，请先重启 Flask 服务再重试。"));
    }

    /* 拿不到基线时的提示弹层（不再静默当成空基线导致「右边全绿」的误导） */
    function _renderDiffNotice(name, curText, msg) {
      _closeDiff();
      _diffState = null;
      const ov = document.createElement("div");
      ov.className = "collab-diff-overlay";
      ov.innerHTML =
        '<div class="collab-diff-modal cd-auto">' +
          '<div class="collab-head"><i class="bi bi-file-diff"></i> 版本对比 · ' + esc(name) +
            '<span class="cd-nav"><button id="cdCopy2" data-tip-pos="top" title="复制「当前（协作编辑后）」的全部内容">复制当前版本</button></span>' +
            '<button class="c-close" id="cdClose" data-tip-pos="top" title="关闭 (Esc)">×</button></div>' +
          '<div class="cd-notice">' + esc(msg) + '</div>' +
        '</div>';
      document.body.appendChild(ov);
      _diffOverlay = ov;
      _diffKey = (ev) => { if (ev.key === "Escape") { ev.stopPropagation(); _closeDiff(); } };
      document.addEventListener("keydown", _diffKey, true);
      ov.addEventListener("mousedown", (e) => { if (e.target === ov) _closeDiff(); });
      ov.querySelector("#cdClose").onclick = _closeDiff;
      ov.querySelector("#cdCopy2").onclick = () => {
        copyText(String(curText == null ? "" : curText));
        toast("已复制当前版本内容", "ok");
      };
    }

    /* 行级 LCS 差异 → 对齐后的行对 [{l, r, ln, rn, type}] */
    function _diffRows(A, B) {
      const n = A.length, m = B.length, rows = [];
      if (n * m > 3000000) {                 // 文件过大：跳过逐行对齐，按位置并列展示
        const max = Math.max(n, m);
        for (let k = 0; k < max; k++) {
          rows.push({
            l: k < n ? A[k] : null, r: k < m ? B[k] : null,
            ln: k < n ? k + 1 : null, rn: k < m ? k + 1 : null,
            type: k < n && k < m ? "same" : (k < n ? "del" : "add"),
          });
        }
        return { rows: rows, capped: true };
      }
      const W = m + 1;
      const dp = new Int32Array((n + 1) * W);
      for (let i = n - 1; i >= 0; i--) {
        for (let j = m - 1; j >= 0; j--) {
          dp[i * W + j] = A[i] === B[j]
            ? dp[(i + 1) * W + (j + 1)] + 1
            : Math.max(dp[(i + 1) * W + j], dp[i * W + (j + 1)]);
        }
      }
      let i = 0, j = 0;
      while (i < n && j < m) {
        if (A[i] === B[j]) { rows.push({ l: A[i], r: B[j], ln: i + 1, rn: j + 1, type: "same" }); i++; j++; }
        else if (dp[(i + 1) * W + j] >= dp[i * W + (j + 1)]) { rows.push({ l: A[i], r: null, ln: i + 1, rn: null, type: "del" }); i++; }
        else { rows.push({ l: null, r: B[j], ln: null, rn: j + 1, type: "add" }); j++; }
      }
      while (i < n) { rows.push({ l: A[i], r: null, ln: i + 1, rn: null, type: "del" }); i++; }
      while (j < m) { rows.push({ l: null, r: B[j], ln: null, rn: j + 1, type: "add" }); j++; }
      return { rows: rows, capped: false };
    }

    /* ---- 语法着色：复用 CodeMirror 的 tokenizer（无需 runMode addon） ----
       用一个隐藏的 CodeMirror 实例按 mode 分词，逐行取 getLineTokens(precise)，
       拼成 <span class="cm-xxx"> 交给 CSS 上色（深/浅色分别定义）。 */
    let _tokCM = null;
    function _extOf(n) {
      const s = String(n || "").toLowerCase();
      const i = s.lastIndexOf(".");
      return i >= 0 ? s.slice(i + 1) : "";
    }
    function _tokenizer() {
      if (_tokCM) return _tokCM;
      const host = document.createElement("div");
      host.style.cssText = "position:fixed;left:-9999px;top:0;width:800px;height:200px;visibility:hidden;pointer-events:none;";
      document.body.appendChild(host);
      _tokCM = CodeMirror(host, { value: "", lineNumbers: false });
      return _tokCM;
    }
    function _escTok(s) {
      return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    }
    function _highlightLines(lines, mode) {
      const cm = _tokenizer();
      try { cm.setOption("mode", mode); } catch (e) {}
      try { cm.setValue(lines.join("\n")); } catch (e) {}
      const out = [];
      for (let i = 0; i < lines.length; i++) {
        let h = "";
        let toks = [];
        try { toks = cm.getLineTokens(i, true) || []; } catch (e) {}
        for (const t of toks) {
          const cls = t.type ? "cm-" + String(t.type).replace(/\s+/g, " cm-") : "";
          h += cls ? '<span class="' + cls + '">' + _escTok(t.string) + "</span>" : _escTok(t.string);
        }
        out.push(h);
      }
      return out;
    }

    /* 把相邻的「删除块 + 新增块」逐行配对成一行「修改」（左旧右新），
       避免用户只改了一行却看到「一行删除 + 一行新增」两行。 */
    function _pairChg(rows) {
      const out = [];
      let i = 0;
      while (i < rows.length) {
        if (rows[i].type !== "del") { out.push(rows[i]); i++; continue; }
        let j = i;
        while (j < rows.length && rows[j].type === "del") j++;
        let k = j;
        while (k < rows.length && rows[k].type === "add") k++;
        const dels = rows.slice(i, j), adds = rows.slice(j, k);
        if (!adds.length) { Array.prototype.push.apply(out, dels); i = j; continue; }
        const n = Math.min(dels.length, adds.length);
        for (let m = 0; m < n; m++) {
          out.push({ l: dels[m].l, r: adds[m].r, ln: dels[m].ln, rn: adds[m].rn, type: "chg" });
        }
        for (let m = n; m < dels.length; m++) out.push(dels[m]);
        for (let m = n; m < adds.length; m++) out.push(adds[m]);
        i = k;
      }
      return out;
    }

    function _renderDiff(name, baseText, curText, ext, sess) {
      _closeDiff();
      const A = String(baseText == null ? "" : baseText).replace(/\r\n/g, "\n").split("\n");
      const B = String(curText == null ? "" : curText).replace(/\r\n/g, "\n").split("\n");
      const d = _diffRows(A, B);
      const rows = _pairChg(d.rows);        // 相邻的「删除+新增」合并为一行「修改」
      const diffs = [];
      let add = 0, del = 0;
      rows.forEach((x, i) => {
        if (x.type === "add") { add++; diffs.push(i); }
        else if (x.type === "del") { del++; diffs.push(i); }
        else if (x.type === "chg") { add++; del++; diffs.push(i); }
      });
      const MAXR = 6000;
      const moreHtml =
        (rows.length > MAXR ? '<div class="cd-more">内容较多，仅显示前 ' + MAXR + ' 行差异。</div>' : "") +
        (d.capped ? '<div class="cd-more">文件较大，未逐行对齐，仅左右并列展示。</div>' : "");
      // hlA / hlB：逐行的高亮 HTML（传 null 时按纯文本转义）
      const buildBody = (hlA, hlB) => rows.slice(0, MAXR).map((x) => {
        const lt = x.l == null ? "" : (hlA ? hlA[x.ln - 1] : esc(x.l));
        const rt = x.r == null ? "" : (hlB ? hlB[x.rn - 1] : esc(x.r));
        const l = x.l == null ? "" : '<span class="cd-ln">' + x.ln + '</span><span class="cd-tx">' + lt + '</span>';
        const r = x.r == null ? "" : '<span class="cd-ln">' + x.rn + '</span><span class="cd-tx">' + rt + '</span>';
        return '<div class="cd-row ' + x.type + '"><div class="cd-cell l">' + l + '</div><div class="cd-cell r">' + r + '</div></div>';
      }).join("");
      const body = buildBody(null, null);
      const ov = document.createElement("div");
      ov.className = "collab-diff-overlay";
      ov.innerHTML =
        '<div class="collab-diff-modal">' +
          '<div class="collab-head"><i class="bi bi-file-diff"></i> 版本对比 · ' + esc(name) +
            '<span class="cd-sum"><b class="add">+' + add + '</b><b class="del">-' + del + '</b></span>' +
            '<span class="cd-nav">' +
              '<button id="cdPrev" data-tip-pos="top" title="上一处差异 (Shift+F3)">上一处</button>' +
              '<span id="cdPos">—</span>' +
              '<button id="cdNext" data-tip-pos="top" title="下一处差异 (F3)">下一处</button>' +
              '<button id="cdCopy" data-tip-pos="top" title="复制「当前（协作编辑后）」的全部内容">复制当前版本</button>' +
              '<button class="cd-restore" id="cdRestore" data-tip-pos="top" title="用「分享前的版本」覆盖当前内容，并同步给房间内所有人（可用 Ctrl+Z 撤销）">恢复备份版本</button>' +
            '</span>' +
            '<button class="c-close" id="cdClose" data-tip-pos="top" title="关闭 (Esc)">×</button></div>' +
          '<div class="collab-diff-head"><div class="cd-cell l">分享前的版本</div><div class="cd-cell r">当前（协作编辑后）</div></div>' +
          '<div class="collab-diff-body">' + body + moreHtml + '</div>' +
        '</div>';
      document.body.appendChild(ov);
      _diffOverlay = ov;
      _diffState = {
        diffs: diffs, ptr: -1,
        curText: String(curText == null ? "" : curText),
        baseText: String(baseText == null ? "" : baseText),   // 「恢复备份版本」要用
        sess: sess || null,
      };
      ov.addEventListener("mousedown", (e) => { if (e.target === ov) _closeDiff(); });
      ov.querySelector("#cdClose").onclick = _closeDiff;
      ov.querySelector("#cdPrev").onclick = () => _diffJump(-1);
      ov.querySelector("#cdNext").onclick = () => _diffJump(1);
      ov.querySelector("#cdCopy").onclick = () => {
        copyText((_diffState && _diffState.curText) || "");
        toast("已复制当前版本内容", "ok");
      };
      ov.querySelector("#cdRestore").onclick = (e) => _restoreBaseline(e.currentTarget);
      const pos = ov.querySelector("#cdPos");
      if (pos) pos.textContent = diffs.length ? "0 / " + diffs.length : "无差异";
      _diffKey = (ev) => {
        if (ev.key === "Escape") { ev.stopPropagation(); _closeDiff(); }
        else if (ev.key === "F3") { ev.preventDefault(); ev.stopPropagation(); _diffJump(ev.shiftKey ? -1 : 1); }
      };
      document.addEventListener("keydown", _diffKey, true);

      // 模式脚本就绪后，用带语法着色的行重建对比主体（先纯文本秒出，再升级配色）
      if (ext && A.length <= 3000 && B.length <= 3000) {
        ensureMode(ext).then((mode) => {
          if (!mode || !_diffOverlay) return;
          const bodyEl = _diffOverlay.querySelector(".collab-diff-body");
          if (!bodyEl) return;
          bodyEl.innerHTML = buildBody(_highlightLines(A, mode), _highlightLines(B, mode)) + moreHtml;
          if (_diffState && _diffState.ptr >= 0) _diffJump(0);   // 保留当前跳转命中的高亮
        }).catch(() => {});
      }
    }

    /* 「恢复备份版本」：用「分享前（= 已备份）版本」覆盖当前协作内容。

       走的是普通本地修改路径（cm.setValue），所以它会作为一次整文替换的操作同步给
       房间内所有人，大家收敛到同一版本；不直接写盘——恢复后按 Ctrl+S 保存即生效
       （保存时还会把共享前版本再备份一份）。Ctrl+Z 可撤销。 */
    function _restoreBaseline(btn) {
      const st = _diffState;
      if (!st || typeof st.baseText !== "string") { toast("没有可恢复的备份版本", "warn"); return; }
      uiConfirmPop(btn, {
        title: "恢复备份版本",
        msg: "将用「分享前的版本」覆盖当前协作内容，并同步给房间内所有人；恢复后可按 Ctrl+S 保存到文件（Ctrl+Z 可撤销）。确定继续？",
        okText: "恢复", danger: true,
      }).then((ok) => {
        if (!ok) return;
        const s = st.sess || _activeSess();
        const cm = (s && s.cm) || (active && active.cm);
        if (!cm) { toast("找不到对应编辑器", "warn"); return; }
        _closeDiff();
        cm.setValue(st.baseText);      // 触发本地修改 → 自动作为一次操作同步给所有人
        toast("已恢复「分享前版本」；按 Ctrl+S 保存到文件（Ctrl+Z 可撤销）", "ok");
      });
    }

    /* ---------------- 入口：打开协作弹层 ---------------- */
    function openCollab() {
      // 无活动文件也允许打开：方便查看/管理正在分享的房间
      _refreshRooms().then(() => _render());
    }

    function _render() {
      if (S.overlay) { S.overlay.remove(); S.overlay = null; }
      const ov = document.createElement("div");
      ov.className = "collab-overlay";
      ov.innerHTML =
        '<div class="collab-modal">' +
          '<div class="collab-head"><i class="bi bi-people-fill"></i> 邀请协作编辑' +
            '<button class="c-close" id="cClose" title="关闭">×</button></div>' +
          '<div class="collab-body" id="cBody"></div>' +
        '</div>';
      document.body.appendChild(ov);
      S.overlay = ov;
      ov.addEventListener("mousedown", (e) => { if (e.target === ov) _closeModal(); });
      ov.querySelector("#cClose").onclick = _closeModal;
      _renderBody();
    }

    function _closeModal() {
      if (S.overlay) { S.overlay.remove(); S.overlay = null; }
    }

    function _renderBody() {
      if (!S.overlay) return;
      const b = S.overlay.querySelector("#cBody");
      if (!b) return;
      _defaultName();
      b.innerHTML =
        /* 左右两栏：左侧=其它协作中的文件；右侧=昵称/当前文件/加入 */
        '<div class="collab-cols">' +
          '<div class="collab-left" id="cRooms"></div>' +
          '<div class="collab-right">' +
            '<div class="collab-row"><label>昵称</label>' +
              '<input class="collab-input" id="cName" placeholder="协作中显示的名字" value="' + esc(S.nameDraft) + '"></div>' +
            '<div id="cCurPanel"></div>' +
            '<div class="collab-file" id="cCurFile"></div>' +
            '<div class="collab-limits">' +
              '<div class="lt-hd"><i class="bi bi-sliders"></i> 共享限制（均可留空/不限）</div>' +
              '<div class="collab-row"><label>指定用户</label>' +
                '<input class="collab-input" id="cLimitUsers" placeholder="仅这些用户名可加入，逗号分隔，留空不限"></div>' +
              '<div class="collab-row"><label>人数上限</label>' +
                '<input class="collab-input" id="cLimitPeers" type="number" min="1" max="99" placeholder="不限"></div>' +
              '<div class="collab-row"><label>有效时间</label>' +
                '<select class="collab-input" id="cLimitTtl">' +
                  '<option value="0">永久有效</option>' +
                  '<option value="1800">30 分钟</option>' +
                  '<option value="3600">1 小时</option>' +
                  '<option value="21600">6 小时</option>' +
                  '<option value="86400">24 小时</option>' +
                  '<option value="604800">7 天</option>' +
                '</select></div>' +
            '</div>' +
            '<button class="collab-btn" id="cCreate">共享当前文件并邀请</button>' +
            '<div style="border-top:1px solid #333;margin:2px 0"></div>' +
            '<div class="collab-row"><label>加入</label>' +
              '<input class="collab-input" id="cJoin" placeholder="粘贴邀请链接或令牌">' +
              '<button class="collab-btn ghost" id="cJoinBtn">加入</button></div>' +
          '</div>' +
        '</div>';

      const nameEl = b.querySelector("#cName");
      nameEl.addEventListener("input", () => { S.nameDraft = nameEl.value; });
      b.querySelector("#cCreate").onclick = () => {
        _createAndConnect((nameEl.value || "").trim() || S.nameDraft);
      };
      b.querySelector("#cJoinBtn").onclick = () => {
        const tok = _extractToken((b.querySelector("#cJoin").value || "").trim());
        if (!tok) { toast("无法识别邀请链接/令牌", "warn"); return; }
        const nm = (nameEl.value || "").trim() || _defaultName();
        _connectSession(tok, nm, _randColor(), _hostKeys()[tok], { focus: true });
      };
      _updateUI();
    }

    /* 统一昵称：所有会话（含自动恢复）共用同一个显示名。
       优先用登录用户名（数据库 users 表，页面注入 window.__collabUser）——固定不变；
       随机名会让每次刷新都变成新身份，「谁改的」记录也跟着乱。未登录时才兜底随机。 */
    function _defaultName() {
      if (!S.nameDraft) {
        const u = String(window.__collabUser || "").trim();
        S.nameDraft = u || ("访客" + _rand(9000 + 1000));
      }
      return S.nameDraft;
    }

    /* 当前活动文件对应的「在线会话」（用于详情面板与列表去重） */
    function _activeSess() {
      if (!active || !active.path) return null;
      return _listSessions().find((s) => s.room.path === active.path && _isLive(s)) || null;
    }

    /* 生成一段在线成员标记（列表与详情面板共用） */
    function _peersHtml(s) {
      const list = (s.peers || []).slice();
      if (s.myId && !list.some((p) => p.id === s.myId))
        list.unshift({ id: s.myId, name: s.myName, color: s.myColor, host: false });
      if (!list.length) return '<span class="collab-hint">暂无其他协作者</span>';
      return list.map((p) =>
        '<span class="collab-peer"><span class="dot" style="background:' + esc(p.color || "#888") + '">' +
        esc(_initial(p.name)) + '</span>' + esc(p.name) +
        (p.host ? '<b class="c-host-badge">· 房主</b>' : "") +
        (p.viewer && !p.host ? ' <span class="cr-limits" title="该成员仅查看，不参与编辑"><i class="bi bi-eye"></i> 仅查看</span>' : "") +
        (p.id === s.myId ? "（你）" : "") + '</span>').join("");
    }

    function _updateCurFile() {
      if (!S.overlay) return;
      const shared = !!_activeSess();
      const el = S.overlay.querySelector("#cCurFile");
      if (el) {
        const cur = active && active.path;
        el.innerHTML = '当前文件：<b>' + esc((active && active.name) || "-") + "</b><br>" +
                       (cur ? esc(cur) : "");
      }
      const btn = S.overlay.querySelector("#cCreate");
      if (btn) {
        const ok = !!(active && active.path) && !shared;
        btn.disabled = !ok;
        btn.title = shared ? "该文件已在协作中" : (ok ? "" : "请先打开文件");
      }
    }

    /* 当前文件的协作详情：沿用之前单文件时的展示（链接 / 二维码 / 在线 / 载入 / 停止） */
    function _updateCurPanel() {
      const box = S.overlay && S.overlay.querySelector("#cCurPanel");
      if (!box) return;
      const s = _activeSess();
      if (!s) { box.innerHTML = ""; return; }
      const token = s.token;
      const url = location.origin + "/?collab=" + _enc(token);
      box.innerHTML =
        '<div class="collab-file">协作文件：<b>' + esc(s.room.name || "") + "</b><br>" + esc(s.room.path || "") + "</div>" +
        '<div class="collab-row"><label>邀请链接</label>' +
          '<input class="collab-link" id="cLink" readonly value="' + esc(url) + '">' +
          '<button class="collab-btn ghost" id="cCopy" title="复制"><i class="bi bi-clipboard"></i></button>' +
          '<a class="collab-btn ghost" href="' + esc(url) + '" target="_blank" rel="noopener" title="在新标签打开邀请链接"><i class="bi bi-box-arrow-up-right"></i></a></div>' +
        '<div class="collab-qr-wrap">' +
          '<div class="collab-qr"><img src="/api/collab/' + _enc(token) + '/qr" alt="qr"></div>' +
          '<div class="collab-hint">用手机或同事浏览器扫码 / 打开链接，即可加入实时协作。<br>链接凭随机令牌访问，停止协作后即失效。</div>' +
        '</div>' +
        '<div class="collab-row"><label>在线</label><div class="collab-peers">' + _peersHtml(s) + '</div></div>' +
        '<div class="collab-row"><label>载入</label>' +
          '<button class="collab-btn ghost" id="cReload" title="用服务器最新内容重新载入该文件"><i class="bi bi-arrow-clockwise"></i> 重新载入</button>' +
          '<button class="collab-btn danger" id="cStopCur">停止该文件协作</button></div>';
      box.querySelector("#cCopy").onclick = () => { copyText(url); toast("邀请链接已复制", "ok"); };
      box.querySelector("#cReload").onclick = (e) => {
        uiConfirmPop(e.currentTarget, {
          title: "重新载入",
          msg: "将丢弃本地未同步的修改，用服务器权威内容重新填充该文件。确定继续？",
          okText: "重新载入", danger: false,
        }).then((ok) => { if (ok) { _closeModal(); _reloadFromServer(s); } });
      };
      box.querySelector("#cStopCur").onclick = (e) => {
        uiConfirmPop(e.currentTarget, {
          title: "停止协作",
          msg: "关闭「" + (s.room.name || "") + "」后所有协作者都会断开，且邀请链接失效。",
          okText: "停止", danger: true,
        }).then((ok) => { if (ok) { _endSession(token, { stopRoom: true }); toast("房间已关闭", "ok"); } });
      };
    }

    /* 合并「在线会话」与「服务端已知房间」，按 token 去重（会话信息优先） */
    function _roomRows() {
      const map = new Map();
      S.knownRooms.forEach((r) => {
        if (!r || !r.token) return;
        map.set(r.token, {
          token: r.token, name: r.name, path: r.path, peers: r.peers || 0, sess: null,
          group: r.group || null,
          maxPeers: r.max_peers || null, expiresAt: r.expires_at || null,
          allowedUsers: r.allowed_users || [],
        });
      });
      _listSessions().forEach((s) => {
        const cur = map.get(s.token) || {};
        map.set(s.token, {
          token: s.token,
          name: s.room.name || cur.name || "未命名文件",
          path: s.room.path || cur.path || "",
          peers: _isOpen(s) ? (s.peers || []).length : (cur.peers || 0),
          sess: s,
          group: cur.group || null,     // 批量分享组 id（服务端随房间列表下发）
          maxPeers: cur.maxPeers || null,
          expiresAt: cur.expiresAt || null,
          allowedUsers: cur.allowedUsers || [],
        });
      });
      return Array.from(map.values());
    }

    /* 一组路径的最长公共目录前缀（用作分享组名与组内相对路径显示） */
    function _commonRoot(paths) {
      let root = (paths[0] || "").replace(/\/[^/]*$/, "") || "/";
      let again = true;
      while (again) {
        again = false;
        for (const p of paths) {
          if (p && p !== root && p.indexOf(root + "/") !== 0) {
            root = root.replace(/\/[^/]*$/, "") || "/";
            again = true;
            break;
          }
        }
      }
      return root;
    }

    function _updateRoomsList() {
      const box = S.overlay && S.overlay.querySelector("#cRooms");
      if (!box) return;
      const cur = _activeSess();
      // 当前文件的共享已在上方详情面板展示，这里不再重复列出
      const rows = _roomRows().filter((r) => !cur || r.token !== cur.token);
      if (!rows.length) {
        box.innerHTML = '<div class="collab-hint">' +
          (cur ? "没有其它协作中的文件。切换到别的文件后可再次「共享当前文件并邀请」。"
               : "还没有共享任何文件。打开一个文件后点上方「共享当前文件并邀请」。") + '</div>';
        return;
      }
      /* 顶部先分「批量分享组 / 普通文件」，组内再按目录层级嵌套折叠（二级及更深
         的文件夹各自成可折叠节点）。折叠状态记在 S.folded，重绘时保持不丢。 */
      const groups = new Map(), plain = [];
      rows.forEach((r) => {
        if (r.group) {
          if (!groups.has(r.group)) groups.set(r.group, []);
          groups.get(r.group).push(r);
        } else plain.push(r);
      });
      let html = '<div class="collab-sharing-head"><b><i class="bi bi-broadcast c-share-ic"></i> 其它协作中的文件</b></div>';
      const wired = [];
      groups.forEach((grp, gid) => {
        const base = _commonRoot(grp.map((r) => r.path)) || "/";
        html += _groupFolderHtml(gid, grp, base);
        grp.forEach((r) => wired.push(r));
      });
      if (plain.length) {
        const base = _commonRoot(plain.map((r) => r.path)) || "/";
        html += _treeHtml(_dirTree(plain, base), "");
        plain.forEach((r) => wired.push(r));
      }
      box.innerHTML = html;
      wired.forEach((r) => _wireRoomOps(box, r));
      groups.forEach((grp, gid) => {
        const card = box.querySelector('.collab-folder[data-gid="' + gid + '"]');
        if (card) _wireGroupOps(card, gid, grp);
      });
      // 点组头折叠/展开（组头上的按钮除外）；重绘后 onclick 重新绑，无需解绑
      box.onclick = (e) => {
        const head = e.target.closest && e.target.closest(".cf-head");
        if (!head || e.target.closest("[data-gact]")) return;
        const card = head.closest(".collab-folder");
        if (!card || !card.dataset.fkey) return;
        S.folded[card.dataset.fkey] = !S.folded[card.dataset.fkey];
        card.classList.toggle("folded", !!S.folded[card.dataset.fkey]);
      };
    }

    /* 文件所在目录（用于按文件夹分组） */
    function _dirname(p) {
      const s = String(p || "").replace(/\/+$/, "");
      const i = s.lastIndexOf("/");
      return i > 0 ? s.slice(0, i) : "/";
    }

    /* 有效期剩余的可读文本（列表行内小字展示） */
    function _fmtLeft(ms) {
      const m = Math.floor(ms / 60000);
      if (m < 1) return "不足1分钟";
      if (m < 60) return m + "分钟";
      const h = Math.floor(m / 60);
      if (h < 24) return h + " 小时" + (m % 60 ? " " + (m % 60) + " 分" : "");
      return Math.floor(h / 24) + " 天" + (h % 24 ? " " + (h % 24) + " 小时" : "");
    }
    /* 房间限制摘要：≤N人 · 剩余时间（无限制则返回空串） */
    function _limitBadges(r) {
      const parts = [];
      if (r.maxPeers) parts.push("≤" + r.maxPeers + " 人");
      if (r.allowedUsers && r.allowedUsers.length) parts.push("指定用户");
      if (r.expiresAt) {
        const left = r.expiresAt * 1000 - Date.now();
        parts.push(left <= 0 ? "已过期" : "剩 " + _fmtLeft(left));
      }
      return parts.join(" · ");
    }

    /* 左侧房间卡片（完整信息版）：文件名 + 在线数/状态 + 路径与限制摘要 + 在线成员 */
    function _roomCardHtml(r) {
      const s = r.sess;
      const on = s && _isOpen(s);
      const st = s
        ? '<span class="collab-status">' + (on ? '<span class="on">● 已连接</span>' : '<span class="off">○ 未连接</span>') + '</span>'
        : "";
      const peersHtml = on ? '<div class="collab-peers">' + _peersHtml(s) + '</div>' : "";
      const lim = _limitBadges(r);
      return '<div class="collab-room" data-tok="' + esc(r.token) + '">' +
        '<div class="cr-info"><div class="cr-name"><b title="' + escAttr(r.name) + '">' + esc(r.name) + '</b>' +
          (r.view ? ' <span class="cr-limits" title="二进制等文件不参与共同编辑，协作者只能查看/下载"><i class="bi bi-eye"></i> 仅查看</span>' : "") +
          '<span class="cr-peers">' + (r.peers || 0) + ' 人在线</span>' + st + '</div>' +
          '<div class="cr-path">' + esc(r.path || "") +
            (lim ? ' <span class="cr-limits">· ' + esc(lim) + '</span>' : '') + '</div>' +
          peersHtml + '</div>' +
        '<div class="cr-ops">' +
          '<button class="collab-btn ghost" data-act="link" title="复制邀请链接"><i class="bi bi-clipboard"></i> 链接</button>' +
          '<a class="collab-btn ghost" href="/api/collab/' + _enc(r.token) + '/qr" target="_blank" rel="noopener" title="查看二维码"><i class="bi bi-qr-code"></i> 二维码</a>' +
          (on
            ? '<button class="collab-btn ghost" data-act="reload" title="用服务器最新内容重新载入该文件"><i class="bi bi-arrow-clockwise"></i> 载入</button>'
            : '<button class="collab-btn ghost" data-act="join" title="接入该房间继续同步">接入</button>') +
          '<button class="collab-btn danger" data-act="stop" title="关闭该房间">停止</button>' +
        '</div></div>';
    }

    /* 把若干房间按目录层级组织成树：base 为公共根（会被剥掉），每级子目录一个节点 */
    function _dirTree(rows, base) {
      const root = { name: "", path: base, dirs: new Map(), files: [] };
      rows.forEach((r) => {
        let dir = _dirname(r.path);
        if (base && base !== "/" && dir.indexOf(base) === 0) dir = dir.slice(base.length);
        let node = root;
        dir.split("/").filter(Boolean).forEach((s) => {
          const p = (node.path === "/" ? "" : node.path) + "/" + s;
          if (!node.dirs.has(s)) node.dirs.set(s, { name: s, path: p, dirs: new Map(), files: [] });
          node = node.dirs.get(s);
        });
        node.files.push(r);
      });
      return root;
    }
    function _treeCount(n) { let c = n.files.length; n.dirs.forEach((d) => { c += _treeCount(d); }); return c; }
    function _treePeers(n) {
      let p = n.files.reduce((a, r) => a + (r.peers || 0), 0);
      n.dirs.forEach((d) => { p += _treePeers(d); });
      return p;
    }
    /* 渲染一层：子文件夹在前（各为可折叠节点），其后是本层文件卡片 */
    function _treeHtml(node, keyPrefix) {
      let html = "";
      Array.from(node.dirs.values()).sort((a, b) => a.name.localeCompare(b.name))
        .forEach((d) => { html += _folderSection(d, keyPrefix); });
      node.files.forEach((r) => { html += _roomCardHtml(r); });
      return html;
    }
    /* 文件夹节点（任意层级通用）：组头可折叠，组内继续嵌套子文件夹/文件卡片 */
    function _folderSection(d, keyPrefix) {
      const key = keyPrefix + d.path;
      const folded = !!S.folded[key];
      return '<div class="collab-folder' + (folded ? " folded" : "") + '" data-fkey="' + esc(key) + '">' +
        '<div class="cf-head" title="' + esc(d.path) + '">' +
          '<span class="cf-arrow"><i class="bi bi-chevron-down"></i></span>' +
          '<span class="cf-ic"><i class="bi bi-folder2"></i></span>' +
          '<span class="cf-name">' + esc(d.name) + '</span>' +
          '<span class="cf-meta">' + _treeCount(d) + ' 个文件 · ' + _treePeers(d) + ' 人在线</span>' +
        '</div>' +
        '<div class="cf-body">' + _treeHtml(d, keyPrefix) + '</div>' +
        '</div>';
    }
    /* 批量分享组顶层卡片：组名取公共根目录名，组内再按目录层级嵌套折叠 */
    function _groupFolderHtml(gid, grp, base) {
      const key = "g:" + gid;
      const folded = !!S.folded[key];
      const name = base.split("/").filter(Boolean).pop() || "批量分享";
      const peers = grp.reduce((n, r) => n + (r.peers || 0), 0);
      return '<div class="collab-folder' + (folded ? " folded" : "") + '" data-fkey="' + esc(key) + '" data-gid="' + esc(gid) + '">' +
        '<div class="cf-head" title="' + esc(base) + '">' +
          '<span class="cf-arrow"><i class="bi bi-chevron-down"></i></span>' +
          '<span class="cf-ic"><i class="bi bi-collection"></i></span>' +
          '<span class="cf-name">' + esc(name) + '</span>' +
          '<span class="cf-meta">' + grp.length + ' 个文件 · ' + peers + ' 人在线</span>' +
          '<span class="cf-ops">' +
            '<button class="collab-btn ghost" data-gact="glink" title="复制整组邀请链接（打开后列出组内全部文件）"><i class="bi bi-clipboard"></i> 组链接</button>' +
            '<button class="collab-btn danger" data-gact="gstop" title="停止整组分享">停止全部</button>' +
          '</span>' +
        '</div>' +
        '<div class="cf-body">' + _treeHtml(_dirTree(grp, base), key + "|") + '</div>' +
        '</div>';
    }

    function _wireGroupOps(card, gid, rows) {
      if (!card) return;
      const glink = card.querySelector('[data-gact="glink"]');
      if (glink) glink.onclick = () => {
        copyText(location.origin + "/collab?collab=" + _enc(gid));
        toast("整组邀请链接已复制", "ok");
      };
      const gstop = card.querySelector('[data-gact="gstop"]');
      if (gstop) gstop.onclick = (e) => {
        uiConfirmPop(e.currentTarget, {
          title: "停止整组分享",
          msg: "将停止该组内全部 " + rows.length + " 个文件的协作：所有协作者断开、链接失效。确定继续？",
          okText: "全部停止", danger: true,
        }).then((ok) => {
          if (!ok) return;
          rows.forEach((r) => _endSession(r.token, { stopRoom: true }));
          toast("已停止 " + rows.length + " 个文件的分享", "ok");
        });
      };
    }

    function _wireRoomOps(box, r) {
      const row = Array.prototype.find.call(
        box.querySelectorAll(".collab-room"), (el) => el.dataset.tok === r.token);
      if (!row) return;
      const s = r.sess;
      const url = location.origin + "/?collab=" + _enc(r.token);
      const nameEl = S.overlay && S.overlay.querySelector("#cName");

      const linkBtn = row.querySelector('[data-act="link"]');
      if (linkBtn) linkBtn.onclick = () => { copyText(url); toast("邀请链接已复制", "ok"); };

      const joinBtn = row.querySelector('[data-act="join"]');
      if (joinBtn) joinBtn.onclick = () => {
        const nm = ((nameEl && nameEl.value) || "").trim() || _defaultName();
        _closeModal();
        _openPath(r.path);                 // 立刻打开该文件（不等 welcome 往返）
        _connectSession(r.token, nm, _colorFor(nm), _hostKeys()[r.token], { focus: true });
      };

      const reloadBtn = row.querySelector('[data-act="reload"]');
      if (reloadBtn && s) reloadBtn.onclick = (e) => {
        uiConfirmPop(e.currentTarget, {
          title: "重新载入",
          msg: "将丢弃「" + (r.name || "") + "」本地未同步的修改，用服务器权威内容重新填充。确定继续？",
          okText: "重新载入", danger: false,
        }).then((ok) => { if (ok) { _closeModal(); _reloadFromServer(s, r.path); } });
      };

      const stopBtn = row.querySelector('[data-act="stop"]');
      if (stopBtn) stopBtn.onclick = (e) => {
        uiConfirmPop(e.currentTarget, {
          title: "停止协作",
          msg: "关闭「" + (r.name || "") + "」后所有协作者都会断开，且邀请链接失效。",
          okText: "停止", danger: true,
        }).then((ok) => {
          if (!ok) return;
          if (s) { _endSession(r.token, { stopRoom: true }); toast("房间已关闭", "ok"); }
          else {
            fetch("/api/collab/rooms/" + _enc(r.token), { method: "DELETE" })
              .then((res) => res.json())
              .then(() => { toast("房间已关闭", "ok"); return _refreshRooms(); })
              .catch(() => toast("操作失败", "err"));
          }
        });
      };
    }

    function _extractToken(raw) {
      raw = (raw || "").trim();
      if (!raw) return "";
      if (/^[\w\-]+$/.test(raw)) return raw;             // 纯令牌
      try {                                              // 链接：取 ?collab= 或末段
        const u = new URL(raw);
        const q = u.searchParams.get("collab");
        if (q) return q;
        const seg = u.pathname.split("/").filter(Boolean);
        return seg[seg.length - 1] || "";
      } catch (e) { return ""; }
    }

    /* ---------------- 房主认领密钥（localStorage 持久化） ---------------- */
    function _hostKeys() {
      try { return JSON.parse(localStorage.getItem("collabHostKeys") || "{}"); }
      catch (e) { return {}; }
    }
    function _saveHostKey(token, key) {
      if (!token || !key) return;
      try {
        const m = _hostKeys(); m[token] = key;
        localStorage.setItem("collabHostKeys", JSON.stringify(m));
      } catch (e) {}
    }

    /* ---------------- 创建 / 加入 ---------------- */
    /* 读取右侧「共享限制」输入：指定用户 / 人数上限 / 有效时间（秒），未填=不限 */
    function _readLimits() {
      const q = (id) => S.overlay && S.overlay.querySelector(id);
      const users = ((q("#cLimitUsers") || {}).value || "")
        .split(/[,，;；\s]+/).map((x) => x.trim()).filter(Boolean);
      const mp = parseInt((q("#cLimitPeers") || {}).value, 10);
      const ttl = parseInt((q("#cLimitTtl") || {}).value, 10);
      return {
        allowedUsers: users.length ? users : null,
        maxPeers: mp > 0 ? mp : null,
        expiresIn: ttl > 0 ? ttl : null,
      };
    }

    function _createAndConnect(name) {
      if (!active || !active.path) { toast("请先打开一个文件", "warn"); return; }
      const path = active.path;
      const existing = _listSessions().find((s) => s.room.path === path);
      if (existing) { _openSessionFile(existing); toast("该文件已在协作中", "ok"); return; }
      const nm = (name || "").trim() || _defaultName();
      const limits = _readLimits();
      fetch("/api/collab/rooms", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(Object.assign({ path }, limits)),
      }).then((r) => r.json()).then((d) => {
        if (d.error) { toast(d.error, "err"); return; }
        _saveHostKey(d.token, d.hostKey);
        _connectSession(d.token, nm, _randColor(), d.hostKey, { focus: true });
        _refreshRooms();
      }).catch(() => toast("创建协作会话失败", "err"));
    }

    /* ---------------- 会话（一个共享文件一条连接） ---------------- */
    function _newSession(token, name, color) {
      const s = {
        token, ws: null, room: { token, path: null, name: null },
        myId: null, myName: name, myColor: color,
        localVersion: 0, cm: null, marks: {}, applyingRemote: false,
        cursorTimer: null, pending: [], peers: [], peerInfo: {}, wantFocus: false, reloading: false,
        chat: [], annotations: [], annWidgets: [], annDraft: {},
        opSeq: 0,     // 本会话发出的操作自增序号：回显按 id 精确出队
        editedBy: {},                  // 行级归属图例：谁改过当前文件（含「你」）
        tagMarks: [],                  // 改动处的「作者标签」书签（bookmark + widget）
        inkMarks: [],                  // 改动文字的加粗着色标记（字符级）
        // allowOpen=false（刷新自动恢复）：不自动打开文件、不抢标签，等用户自己打开后再绑定
        allowOpen: true, _bindTimer: null,
      };
      s.onChanges = (cm, changes) => _onLocalChanges(s, cm, changes);
      s.onCursor = (cm) => _onCursorActivity(s, cm);
      S.sessions[token] = s;
      return s;
    }

    function _connectSession(token, name, color, hostKey, opts) {
      opts = opts || {};
      let s = S.sessions[token];
      if (s && _isLive(s)) {                 // 已在同步（或连接中）：仅用户主动接入/载入才打开文件
        if (opts.focus) _openSessionFile(s);
        _updateUI();
        return;
      }
      if (!s) s = _newSession(token, name, color);
      s.myName = name || s.myName;
      // 颜色统一由昵称确定：刷新 / 换页面 / 换标签颜色都不变（服务端也是同一算法）
      s.myColor = _colorFor(s.myName);
      s.wantFocus = !!opts.focus;
      s.allowOpen = opts.autoOpen !== false;  // 自动恢复时传 false：不自动打开文件/不抢焦点

      const proto = location.protocol === "https:" ? "wss" : "ws";
      const qs = "token=" + _enc(token) + "&name=" + _enc(s.myName) +
                 "&color=" + _enc(s.myColor) +
                 (hostKey ? "&host=" + _enc(hostKey) : "");
      let ws;
      try { ws = new WebSocket(proto + "://" + location.host + "/ws/collab?" + qs); }
      catch (e) { delete S.sessions[token]; toast("无法建立协作连接", "err"); return; }
      s.ws = ws;
      ws.onopen = () => _updateUI();
      ws.onmessage = (e) => {
        let m; try { m = JSON.parse(e.data); } catch (_) { return; }
        _onMsg(s, m);
      };
      ws.onclose = () => { _updateUI(); };
      // 会话已被 _endSession 摘除（主动停止/退出）时的 error 不再弹错，
      // 只对仍然在册的会话报告真正的连接故障
      ws.onerror = () => { if (S.sessions[token] === s) toast("协作连接出错", "err"); };
      _updateUI();
    }

    function _baseName(p) { return String(p == null ? "" : p).split("/").pop() || p; }

    /* 在编辑区打开或切到某会话对应的文件：标签已在就直接激活，没打开就 openFile。
       注意 openFile(path, name, ...) 内部会调用 getExt(name)，name 不能省，
       否则 getExt(undefined) 抛错、async 静默失败，文件永远打不开。 */
    function _openPath(path) {
      if (!path) return;
      const tab = findTab(path);
      if (tab && tab.cm) { try { activate(tab); } catch (e) {} return; }
      try { openFile(path, _baseName(path)).catch(() => {}); } catch (e) {}
    }

    function _openSessionFile(s) {
      _openPath(s.room && s.room.path);
    }

    function _onMsg(s, m) {
      switch (m.type) {
        case "welcome":
          s.myId = m.yourId;
          s.isHost = !!m.host;                 // 房主才可管理成员（增删白名单 / 踢人）
          s.localVersion = m.version;
          s.pending = [];                       // 重同步后重新记账
          s.room.path = m.path;
          s.room.name = m.name || s.room.name;
          s.peers = m.peers || [];
          s.peerInfo = {};
          _rememberPeers(s, s.peers);
          s.chat = m.chat || [];               // 实时聊天历史（服务端 welcome 下发）
          s.annotations = Array.isArray(m.annotations) ? m.annotations.slice() : [];
          s.editedBy = {};                     // 图例先清空，随后由 _paintAuthors 按服务端记录重建
          _attachToRoom(s, m.path, m.text, s.wantFocus, s.allowOpen);
          s.wantFocus = false;
          if (s.reloading) { s.reloading = false; toast("已载入最新内容", "ok"); }
          _chatOnWelcome(s);
          _annRefreshWidgets(s);
          _updateUI();
          break;
        case "chat":
          _chatOnMessage(s, m);
          break;
        case "annotate":
          _annOnMessage(s, m);
          break;
        case "op":
          s.localVersion = Math.max(s.localVersion, m.version);
          if (m.by === s.myId) {
            // 自己的回显：按 id 精确出队。不再比对坐标——他人并发操作会让在途队列位置
            // 发生变化，按坐标比对会误判为分叉并触发 resync（正是光标跳回 1:1 的来源）。
            const idx = s.pending.findIndex((p) => p.id != null && p.id === m.id);
            if (idx >= 0) s.pending.splice(idx, 1);
            break;
          }
          _applyRemoteOp(s, m);
          break;
        case "cursor":
          _renderRemoteCursor(s, m);
          break;
        case "presence":
          s.peers = m.peers || [];
          _rememberPeers(s, s.peers);
          _updateUI();
          break;
        case "leave":
          _clearRemoteCursor(s, m.id);
          break;
        case "closed":
          toast(m.message || "房主已退出，协作已结束", "warn");
          _endSession(s.token, { stopRoom: false });
          break;
        case "kicked":
          toast(m.message || "你已被房主移出协作", "warn");
          _closeMemberPanel();
          _endSession(s.token, { stopRoom: false });   // 房间不销毁，仅自己退出
          break;
        case "error":
          toast(m.message || "协作错误", "err");
          _endSession(s.token, { stopRoom: false });
          break;
        default: break;
      }
    }

    /* 绑定编辑器 + 注入权威文本；focus 时把该文件标签切到前台。
       allowOpen=false（刷新自动恢复）：文件没打开时不主动打开，改为等待用户打开后再绑定。 */
    function _attachToRoom(s, path, text, focus, allowOpen) {
      if (!path) return;
      const tab = findTab(path);
      if (tab && tab.cm) { _bindSeed(s, tab, text, focus); return; }
      if (!allowOpen) { _watchBind(s); return; }
      try { openFile(path, s.room.name || _baseName(path)).catch(() => {}); } catch (e) {}
      let tries = 0;
      const t = setInterval(() => {
        tries++;
        const tb = findTab(path);
        if (tb && tb.cm) {
          clearInterval(t);
          if (S.sessions[s.token] === s) _bindSeed(s, tb, text, focus);
        } else if (tries > 30) clearInterval(t);
      }, 80);
    }

    /* 自动恢复场景：不打开文件，静默等待用户把该文件打开（标签出现）后再绑定，
       并请求一次 resync 拉取权威文本，补齐未绑定期间错过的远端操作。 */
    function _watchBind(s) {
      if (s._bindTimer) return;
      let tries = 0;
      s._bindTimer = setInterval(() => {
        tries++;
        if (S.sessions[s.token] !== s || !_isLive(s)) {
          clearInterval(s._bindTimer); s._bindTimer = null; return;
        }
        const tb = (s.room && s.room.path) ? findTab(s.room.path) : null;
        if (tb && tb.cm) {
          clearInterval(s._bindTimer); s._bindTimer = null;
          _bindCM(s, tb.cm);
          s.pending = [];
          try { s.ws.send(JSON.stringify({ type: "resync" })); } catch (e) {}
        } else if (tries > 2400) {           // 约 20 分钟仍未打开则放弃监听
          clearInterval(s._bindTimer); s._bindTimer = null;
        }
      }, 500);
    }

    function _bindSeed(s, tab, text, focus) {
      _bindCM(s, tab.cm);
      _seed(s, tab.cm, text);
      if (focus && active !== tab) { try { activate(tab); } catch (e) {} }
      _paintAuthors(s);                      // 重绘服务端记录的行级归属（刷新后不丢）
    }

    function _seed(s, cm, text) {
      // 保留光标与滚动位置：重同步 / 载入时不再让光标跳回第 1 行第 1 列
      let cur = null, scroll = null;
      try { cur = cm.getCursor(); scroll = cm.getScrollInfo(); } catch (e) {}
      s.applyingRemote = true;
      cm.setValue(text == null ? "" : text);
      _clearTags(s);                         // 重灌文档：旧的作者标签随之作废
      _clearAllInk(s);                       // 文字着色标记同样作废
      try { cm.clearHistory(); } catch (e) {}
      try {
        if (cur) {
          const doc = cm.getDoc();
          const line = Math.max(0, Math.min(cur.line, doc.lastLine()));
          const ch = Math.max(0, Math.min(cur.ch, doc.getLine(line).length));
          cm.setCursor({ line: line, ch: ch });
        }
        if (scroll) cm.scrollTo(scroll.left, scroll.top);
      } catch (e) {}
      s.applyingRemote = false;
    }

    function _bindCM(s, cm) {
      if (s._bindTimer) { clearInterval(s._bindTimer); s._bindTimer = null; }
      if (s.cm && s.cm !== cm) {
        try { s.cm.off("changes", s.onChanges); s.cm.off("cursorActivity", s.onCursor); } catch (e) {}
      }
      s.cm = cm;
      cm.off("changes", s.onChanges);
      cm.off("cursorActivity", s.onCursor);
      cm.on("changes", s.onChanges);
      cm.on("cursorActivity", s.onCursor);
      _updateUI();
    }

    function _onLocalChanges(s, cm, changes) {
      if (s.applyingRemote || cm !== s.cm) return;
      // 自己改了这些行 → 立刻标注为「你」：整行淡色底 + 行末名字标签 + 改动字符加粗着色。
      // 这一段不依赖连接状态：本地标注必须即时可见，不能等 WebSocket 就绪。
      try {
        changes.forEach((c) => {
          const span = Math.max(c.to.line - c.from.line, (c.text || []).length - 1);
          _markLines(cm, s, c.from.line, c.from.line + span, _ME);
          // 只给自己真正敲进去的那几个字加粗着色（不动这一行原本的代码）
          const ins = (c.text || []).join("\n");
          const f = cm.indexFromPos(c.from);
          _markChars(cm, s, f, f + ins.length, _ME);
        });
      } catch (e) {}
      if (!_isOpen(s)) return;                 // 未连接：本地已标注，但无法上报操作
      // CodeMirror 的 change.from / change.to 都是「修改前」文档坐标，而
      // indexFromPos 会按「修改后」的行长裁剪。删除使行变短时直接对 c.to 调
      // indexFromPos 会把终点裁小，导致删除只同步一小段（表现为「删不掉」）。
      // 用 from + 实际被删文本长度，才能得到与 from 同坐标系（修改前）的终点。
      const ops = changes.map((c) => {
        const from = cm.indexFromPos(c.from);
        const removed = (c.removed || []).join("\n").length;
        return { from: from, to: from + removed, text: c.text.join("\n") };
      }).filter((o) => o.from !== o.to || o.text !== "");
      if (!ops.length) return;
      ops.forEach((o) => { o.id = ++s.opSeq; });   // 自增 id：服务端原样回显，用于精确出队
      s.pending = s.pending.concat(ops);
      s.ws.send(JSON.stringify({ type: "op", base: s.localVersion, ops }));
    }

    function _onCursorActivity(s, cm) {
      if (!_isOpen(s) || cm !== s.cm) return;
      clearTimeout(s.cursorTimer);
      s.cursorTimer = setTimeout(() => {
        if (!_isOpen(s)) return;
        const a = cm.getCursor("anchor"), h = cm.getCursor("head");
        s.ws.send(JSON.stringify({
          type: "cursor", base: s.localVersion,
          from: cm.indexFromPos(a), to: cm.indexFromPos(h),
        }));
      }, 80);
    }

    /* 客户端 OT 变换：与服务端 _transform 同一套语义（含 delta 修正）。
       把 inc 折算到 other 已应用之后的坐标系。 */
    function _otT(inc, other) {
      const of = other.from, ot = other.to, otext = other.text || "";
      const delta = otext.length - (ot - of);
      let f = inc.from, t = inc.to; const txt = inc.text || "";
      if (f <= of) {
        if (t <= of) return { from: f, to: t, text: txt };       // 完全在前
        return { from: f, to: Math.max(t, ot) + delta, text: txt }; // 左重叠
      }
      if (f >= ot) return { from: f + delta, to: t + delta, text: txt }; // 完全在后
      return { from: of + otext.length, to: Math.max(t, ot) + delta, text: txt }; // 起点被吞
    }

    function _applyRemoteOp(s, m) {
      const cm = s.cm; if (!cm) return;
      // 远端 op 是服务端坐标系；本地若有在途 op（已上报未回显，其效果已在
      // 本地文本里），必须先把远端 op 依次对每个在途 op 折算、同时反向更新
      // 在途 op，才能套到本地文本上——绝不能丢 op，否则删除/插入会凭空消失
      let op = { from: m.from, to: m.to, text: m.text || "" };
      if (s.pending.length) {
        const np = [];
        for (const p of s.pending) {
          np.push(_otT(p, op));      // 在途 op 对远端 op 折算（用折算前的远端 op）
          op = _otT(op, p);          // 远端 op 对在途 op 折算
        }
        s.pending = np;
      }
      s.applyingRemote = true;
      cm.replaceRange(op.text, cm.posFromIndex(op.from), cm.posFromIndex(op.to));
      s.applyingRemote = false;
      // 归属：行级（整行淡色底 + 末尾作者标签；纯删除也要标，否则遗留标签会停在原地）
      // 与字符级（只给本次真正写入的那几个字加粗着色，原代码不动）
      const start = cm.posFromIndex(op.from).line;
      const n = (String(op.text).match(/\n/g) || []).length;
      const info = (s.peerInfo && s.peerInfo[m.by]) || { name: "协作者", color: "#6cb6ff" };
      const who = { key: m.by, name: info.name, color: info.color };
      _markLines(cm, s, start, start + n, who);
      _markChars(cm, s, op.from, op.from + String(op.text || "").length, who);
    }

    /* ---------------- 远端光标 ---------------- */
    function _renderRemoteCursor(s, m) {
      _rememberPeer(s, m.id, m.name, m.color);
      const cm = s.cm; if (!cm || m.id === s.myId) return;
      _clearRemoteCursor(s, m.id);
      const from = cm.posFromIndex(m.from), to = cm.posFromIndex(m.to);
      const el = document.createElement("span");
      el.className = "collab-caret";
      el.style.setProperty("--cc", m.color || "#6cb6ff");
      const tag = document.createElement("span");
      tag.textContent = m.name || "协作者";
      el.appendChild(tag);
      const w = cm.setBookmark(from, { widget: el, insertLeft: true });
      let mark = null;
      if (from.line !== to.line || from.ch !== to.ch)
        mark = cm.markText(from, to, { className: "collab-sel", attributes: { style: "--cc:" + (m.color || "#6cb6ff") } });
      s.marks[m.id] = { w, mark };
    }

    function _clearRemoteCursor(s, id) {
      const r = s.marks[id];
      if (!r) return;
      try { r.w && r.w.clear(); } catch (e) {}
      try { r.mark && r.mark.clear(); } catch (e) {}
      delete s.marks[id];
    }

    /* ---------------- 行级归属：这一行是谁改的 ---------------- */
    function _rememberPeer(s, id, name, color) {
      if (!id) return;
      const cur = s.peerInfo[id] || {};
      s.peerInfo[id] = { name: name || cur.name || "协作者", color: color || cur.color || "#6cb6ff" };
    }
    function _rememberPeers(s, list) {
      (list || []).forEach((p) => _rememberPeer(s, p.id, p.name, p.color));
    }
    /* 改动行的背景高亮（按作者配色）+ 右上角「谁改过」图例 */
    const _ME = { key: "me", name: "你", color: "#8ab4f8" };
    function _hexToRgba(hex, a) {
      const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || "").trim());
      if (!m) return "rgba(108,182,255," + a + ")";
      const n = parseInt(m[1], 16);
      return "rgba(" + ((n >> 16) & 255) + "," + ((n >> 8) & 255) + "," + (n & 255) + "," + a + ")";
    }
    /* 改动行高亮：用「行背景类」实现（整行铺满，且比文本标记便宜得多）。
       颜色规则按作者动态生成，避免给每个作者写死一条 CSS。 */
    const _tintSeen = {};
    const _clsWho = {};                    // 行背景类名 -> 作者（由行类反查「谁改的」，供标签使用）
    function _safeKey(k) {
      return String(k == null ? "" : k).replace(/[^a-zA-Z0-9_-]/g, "").slice(0, 24) || "x";
    }
    /* 按作者动态生成「行背景」色规则（淡色底），同一作者只生成一次 */
    function _authorClass(who) {
      const cls = "collab-tint-" + _safeKey(who.key);
      _clsWho[cls] = who;
      if (!_tintSeen[cls]) {
        _tintSeen[cls] = true;
        let st = $("collabTintStyles");
        if (!st) {
          st = document.createElement("style");
          st.id = "collabTintStyles";
          document.head.appendChild(st);
        }
        st.textContent += "." + cls + "{background:" +
          _hexToRgba(who.color || "#6cb6ff", .18) + ";}";
      }
      return cls;
    }
    /* 行背景：整行淡色底，表示「这一行被动过」（行级粒度，配合末尾的作者标签） */
    function _applyLineBg(cm, i, who) {
      _clearLineBg(cm, i);
      try { cm.addLineClass(i, "background", _authorClass(who)); } catch (e) {}
    }
    function _clearLineBg(cm, line) {
      let h = null;
      try { h = cm.getLineHandle(line); } catch (e) {}
      const cur = (h && h.bgClass) || "";
      if (!cur) return;
      Object.keys(_tintSeen).forEach((cls) => {
        if (cur.indexOf(cls) < 0) return;             // 该行没挂这个类就不用摘
        try { cm.removeLineClass(line, "background", cls); } catch (e) {}
      });
    }
    /* ---- 改动文字的加粗着色：只落在「实际被改动的字符」上，原本就有的代码不受影响 ----
       用 markText 打标记 + 内联 CSS 变量 --ca 传作者色；标记随文档编辑自动伸缩，
       其覆盖的文本被删掉时自动失效；不同作者的标记可相互嵌套（内层色优先）。 */
    function _clearAllInk(s) {
      (s.inkMarks || []).forEach((mk) => { try { mk.clear(); } catch (e) {} });
      s.inkMarks = [];
    }
    function _markChars(cm, s, from, to, who) {
      if (!cm || !who || to <= from) return;           // 纯删除：没有新文本可着色
      const style = "--ca:" + (who.color || "#6cb6ff");
      let a = from, b = to;
      // 与相邻/重叠的「同色」标记合并：连续输入的每个字不会各留一个标记
      s.inkMarks = (s.inkMarks || []).filter((mk) => {
        const r = mk.find();
        if (!r) return false;
        if (!mk.attributes || mk.attributes.style !== style) return true;
        const rf = cm.indexFromPos(r.from);
        const rt = cm.indexFromPos(r.to);
        if (rf <= b && rt >= a) {
          if (rf < a) a = rf;
          if (rt > b) b = rt;
          try { mk.clear(); } catch (e) {}
          return false;
        }
        return true;
      });
      try {
        const mk = cm.markText(cm.posFromIndex(a), cm.posFromIndex(b), {
          className: "collab-ink",
          attributes: { style: style },
        });
        s.inkMarks.push(mk);
      } catch (e) {}
    }
    /* 把 [startLine, endLine] 的行标注为 who（整行背景高亮 + 记入右上角图例）；
       同一行再次被改动时先清掉旧类 —— 最后修改者覆盖。 */
    function _markLines(cm, s, startLine, endLine, who) {
      if (!cm || !who) return;
      s.editedBy[who.key] = who;
      for (let i = startLine; i <= endLine; i++) {
        if (i < 0 || i >= cm.lineCount()) continue;
        _applyLineBg(cm, i, who);                // 整行淡色底（字符级着色由 _markChars 负责）
      }
      _refreshTags(cm, s, startLine, endLine);   // 只重建这一小段的作者标签
      _updateLegend();
    }
    /* ---- 改动处的「作者标签」：在被修改区域首行末尾挂一个小药丸 ----
       用 bookmark + widget 插入，位置由 CodeMirror 随文档增删自动跟随。 */
    function _lineTintClass(cm, i) {
      let h = null;
      try { h = cm.getLineHandle(i); } catch (e) {}
      const bg = h && h.bgClass;
      if (!bg) return null;
      const arr = String(bg).split(/\s+/);
      for (let k = 0; k < arr.length; k++) {
        if (arr[k].indexOf("collab-tint-") === 0) return arr[k];
      }
      return null;
    }
    function _clearTags(s) {
      (s.tagMarks || []).forEach((mk) => { try { mk.clear(); } catch (e) {} });
      s.tagMarks = [];
    }
    function _addTag(cm, s, line, who) {
      try {
        const node = document.createElement("span");
        node.className = "collab-tag";
        node.title = who.name + " 修改了此处";
        node.innerHTML = '<i class="dot" style="background:' + esc(who.color) + '"></i>' + esc(who.name);
        const mk = cm.setBookmark(
          { line: line, ch: cm.getLine(line).length },
          { widget: node, insertLeft: true });
        if (mk) s.tagMarks.push(mk);
      } catch (e) {}
    }
    /* 重建 [startLine, endLine] 所在「连续改动区间」内的标签。
       热路径（每次按键 / 每个远端操作）只处理这一小段，不扫整篇。 */
    function _refreshTags(cm, s, startLine, endLine) {
      if (!cm) return;
      const n = cm.lineCount();
      let ra = Math.max(0, startLine);
      let rb = Math.min(n - 1, endLine);
      while (ra > 0 && _lineTintClass(cm, ra - 1)) ra--;            // 向左扩到区间起点
      while (rb + 1 < n && _lineTintClass(cm, rb + 1)) rb++;        // 向右扩到区间终点
      s.tagMarks = (s.tagMarks || []).filter((mk) => {              // 丢掉落在此区间内的旧标签
        const p = mk.find();
        if (!p) return false;
        if (p.line >= ra && p.line <= rb) { try { mk.clear(); } catch (e) {} return false; }
        return true;
      });
      let i = ra;
      while (i <= rb) {                                             // 按连续同作者分组重建
        const cls = _lineTintClass(cm, i);
        if (!cls) { i++; continue; }
        let j = i;
        while (j + 1 <= rb && _lineTintClass(cm, j + 1) === cls) j++;
        const who = _clsWho[cls];
        // 自己改的也照样挂标签（显示为「你」）：谁改的、改在哪一行，一眼可见
        if (who) _addTag(cm, s, i, who);
        i = j + 1;
      }
    }
    /* 整篇重建（刷新 / 重新载入后按服务端行级归属重绘） */
    function _syncTags(cm, s) {
      if (!cm) return;
      _clearTags(s);
      _refreshTags(cm, s, 0, cm.lineCount() - 1);
    }
    /* 刷新 / 重新载入后从服务端拉取归属并重绘，否则「谁改的」会全部丢失。
       服务端给两份：runs=行级（行背景 + 末尾标签）、chars=字符级（只给被改的字着色）。 */
    function _paintAuthors(s) {
      const cm = s.cm;
      if (!cm || !s.token) return;
      fetch("/api/collab/" + _enc(s.token) + "/authors")
        .then((r) => (r.ok ? r.json() : null))
        .then((d) => {
          if (!d || !s.cm || cm !== s.cm) return;
          const whoOf = (sid, name, color) => ((sid && sid === s.myId)
            ? _ME
            : { key: sid, name: name || "协作者", color: color || "#6cb6ff" });
          s.editedBy = {};
          (d.runs || []).forEach((run) => {
            const who = whoOf(run[2], run[3], run[4]);
            const a = Math.max(0, run[0] | 0);
            const b = Math.min(cm.lineCount() - 1, run[1] | 0);
            for (let i = a; i <= b; i++) _applyLineBg(cm, i, who);
            s.editedBy[who.key] = who;
          });
          _clearAllInk(s);
          (d.chars || []).forEach((c) => {
            _markChars(cm, s, c[0] | 0, c[1] | 0, whoOf(c[2], c[3], c[4]));
          });
          _syncTags(cm, s);                  // 按服务端记录重建作者标签
          _updateLegend();
        })
        .catch(() => {});
    }
    /* 右上角图例：列出改过当前文件的协作者（含「你」） */
    function _updateLegend() {
      const box = $("collabLegend");
      if (!box) return;
      const s = _activeSess();
      const list = s ? Object.keys(s.editedBy).map((k) => s.editedBy[k]) : [];
      if (!list.length) {
        if (box.dataset.on === "1") { box.classList.remove("on"); box.innerHTML = ""; box.dataset.on = "0"; }
        return;
      }
      const html = '<span class="lg-hd">已改动</span>' + list.map((a) =>
        '<span class="lg" title="' + esc(a.name) + ' 改动过此文件"><span class="dot" style="background:' + esc(a.color) + '">' +
        esc(_initial(a.name)) + "</span>" + esc(a.name) + "</span>").join("");
      if (box.dataset.sig !== html) { box.innerHTML = html; box.dataset.sig = html; }
      if (box.dataset.on !== "1") { box.classList.add("on"); box.dataset.on = "1"; }
    }

    /* 右上角在线用户列表：显示当前协作房间的所有在线成员（含「你」）。
       成员数据来自 s.peers（welcome/presence 消息实时维护），与「已改动」图例并列。 */
    function _updateOnline() {
      const box = $("collabOnline");
      if (!box) return;
      const s = _activeSess();
      if (!s) {
        if (box.dataset.on === "1") { box.classList.remove("on"); box.innerHTML = ""; box.dataset.on = "0"; box.dataset.sig = ""; }
        return;
      }
      const list = (s.peers || []).slice();
      if (s.myId && !list.some((p) => p.id === s.myId))
        list.unshift({ id: s.myId, name: s.myName, color: s.myColor, host: false });
      const html = '<span class="on-hd"><i class="bi bi-people-fill"></i><b>' + list.length + '</b> 人在线</span>' +
        '<span class="on-list">' + list.map((p) =>
          '<span class="on-p" title="' + esc(p.name || "协作者") +
          (p.host ? "（房主）" : (p.viewer ? "（仅查看）" : "")) +
          (p.id === s.myId ? "（你）" : "") + '">' +
          '<span class="dot" style="background:' + esc(p.color || "#6cb6ff") + '">' +
          esc(_initial(p.name)) + '</span>' + esc(p.name || "协作者") + '</span>').join("") + '</span>';
      if (box.dataset.sig !== html) { box.innerHTML = html; box.dataset.sig = html; }
      if (box.dataset.on !== "1") { box.classList.add("on"); box.dataset.on = "1"; }
    }

    /* ================= 悬浮可移动实时聊天窗 =================
       独立于右上角按钮：一个可拖拽标题栏、可折叠、可关闭的浮层，位置记 localStorage。
       消息走同一个 /ws/collab 的 chat 类型（与 collab.html 共用后端），按 token 分会话。 */
    const CHAT_DOCK_KEY = "collab.chatDock";       // {left, top, collapsed}
    let _chatDock = null, _chatDockToken = null, _chatUnread = 0;
    let _pendingAnnotate = false;   // 右键「批注选中代码」：发出代码后自动展开批注框
    const CHAT_QUICK_EMOJIS = [
      "😀", "😃", "😄", "😁", "😆", "😅", "😂", "🤣", "😊", "😍",
      "🥰", "😘", "😎", "🤩", "🤔", "👍", "👏", "🙌", "🎉", "❤️",
      "🔥", "✨", "🚀", "🌈"
    ];
    const CHAT_MORE_EMOJIS = [
      "😀", "😃", "😄", "😁", "😆", "😅", "😂", "🤣", "😊", "😇", "🙂", "🙃",
      "😉", "😍", "🥰", "😘", "😋", "😜", "🤓", "🧐", "🤔", "🤗", "🤭", "😴",
      "😭", "😡", "🥺", "😱", "🤯", "😎", "🤩", "🥳", "👍", "👎", "👏", "🙌",
      "🤝", "💪", "🙏", "👌", "✌️", "🤞", "💯", "❤️", "🧡", "💛", "💚", "💙",
      "💜", "🔥", "✨", "🎉", "🎂", "🌈", "☀️", "🌙", "⭐", "🚀", "🐱", "🐶",
      "🌻", "🍀", "☕", "🍕", "⚽", "🎮", "💻", "📚"
    ];
    const CHAT_EMOJIS = Array.from(new Set(CHAT_QUICK_EMOJIS.concat(CHAT_MORE_EMOJIS)));
    const CHAT_EMOJI_RE = /(\p{Extended_Pictographic}(?:\uFE0F|\u200D\p{Extended_Pictographic})*)/gu;
    function _chatEmojiBtns(list, cls, attr) {
      return list.map((e, i) => '<button type="button" class="' + cls + '" ' + attr + '="' + e +
        '" style="--i:' + i + '" title="' + e + '"><span>' + e + '</span></button>').join("");
    }
    function _chatEmojiOnly(text) {
      const t = (text || "").trim();
      return !!t && t.replace(CHAT_EMOJI_RE, "").replace(/\s/g, "") === "";
    }
    function _chatRichText(text) {
      const raw = String(text || "");
      const rich = (t) => esc(t).replace(CHAT_EMOJI_RE, '<span class="icd-emoji">$1</span>');
      const nl = raw.indexOf("\n");
      const first = nl < 0 ? raw : raw.slice(0, nl);
      // 一键发送的首行「📄 第 N–M 行 · X 字符」用红色标注
      if (/^📄\s*第/.test(first)) {
        const head = '<span class="icd-chat-loc" role="button" tabindex="0" title="点击在编辑器中选中对应代码">' + rich(first) + '</span>';
        return nl < 0 ? head : head + "\n" + rich(raw.slice(nl + 1));
      }
      return rich(raw);
    }

    function _chatDockPref() {
      try { return JSON.parse(localStorage.getItem(CHAT_DOCK_KEY) || "{}") || {}; } catch (e) { return {}; }
    }
    function _saveChatDockPref() {
      if (!_chatDock) return;
      const p = _chatDockPref();
      p.left = _chatDock.style.left; p.top = _chatDock.style.top;
      p.w = _chatDock.style.width; p.h = _chatDock.style.height;
      p.collapsed = _chatDock.classList.contains("collapsed") ? 1 : 0;
      try { localStorage.setItem(CHAT_DOCK_KEY, JSON.stringify(p)); } catch (e) {}
    }
    function _ensureChatDock() {
      if (_chatDock) return _chatDock;
      const dock = document.createElement("div");
      dock.id = "ideChatDock";
      dock.className = "ide-chat-dock";
      dock.innerHTML =
        '<div class="icd-hd">' +
          '<i class="bi bi-chat-dots"></i><span class="icd-title">实时聊天</span>' +
          '<span class="icd-sp"></span>' +
          '<span class="icd-fold" title="折叠/展开"><i class="bi bi-dash-lg"></i></span>' +
          '<span class="icd-close" title="关闭"><i class="bi bi-x-lg"></i></span>' +
        '</div>' +
        '<div class="icd-body">' +
          '<div class="icd-msgs"><div class="icd-empty"><i class="bi bi-chat-square-dots"></i><br>还没有消息，打个招呼吧</div></div>' +
          '<div class="icd-input-wrap">' +
            '<div class="icd-input-box">' +
              '<button type="button" class="icd-code-btn" id="icdCodeBtn" title="一键发送编辑器中选中的代码"><i class="bi bi-code-slash"></i></button>' +
              '<button type="button" class="icd-emoji-btn" id="icdEmojiBtn" title="表情"><span>😜</span></button>' +
              '<div class="icd-emoji-panel hidden" id="icdEmojiPanel">' +
                _chatEmojiBtns(CHAT_EMOJIS, "emoji-item", "data-emoji") +
              '</div>' +
              '<textarea class="icd-input" rows="2" maxlength="2000" placeholder="Enter 发送 / Shift+Enter 换行"></textarea>' +
            '</div>' +
            '<button class="icd-send" title="发送"><i class="bi bi-send-fill"></i></button>' +
          '</div>' +
        '</div>' +
        '<div class="icd-resize" title="拖动调整窗口大小"></div>';
      document.body.appendChild(dock);
      _chatDock = dock;

      // 折叠 / 关闭
      dock.querySelector(".icd-fold").onclick = function () {
        dock.classList.toggle("collapsed");
        dock.classList.remove("hidden");
        if (!dock.classList.contains("collapsed")) { _chatScrollBottom(); _chatInput().focus(); }
        _saveChatDockPref();
      };
      dock.querySelector(".icd-close").onclick = function () { _closeChatDock(); };
      // 发送
      dock.querySelector(".icd-send").onclick = function () { _chatSend(); };
      dock.querySelector("#icdCodeBtn").onclick = function () { _chatSendSelection(); };
      _chatInput().addEventListener("keydown", function (e) {
        if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); _chatSend(); }
      });
      // 表情：点输入区的小图标打开悬浮面板，点表情插入到光标处
      dock.querySelectorAll("#icdEmojiPanel [data-emoji]").forEach(function (b) {
        b.onclick = function () { _chatInsertEmoji(b.getAttribute("data-emoji")); };
      });
      const emojiBtn = dock.querySelector("#icdEmojiBtn");
      const emojiPanel = dock.querySelector("#icdEmojiPanel");
      emojiBtn.onclick = function (e) {
        e.stopPropagation();
        emojiPanel.classList.toggle("hidden");
        emojiBtn.classList.toggle("on", !emojiPanel.classList.contains("hidden"));
        if (!emojiPanel.classList.contains("hidden")) emojiPanel.scrollTop = 0;
      };
      document.addEventListener("click", function (e) {
        if (emojiPanel.classList.contains("hidden")) return;
        if (e.target.closest("#icdEmojiPanel") || e.target.closest("#icdEmojiBtn")) return;
        emojiPanel.classList.add("hidden"); emojiBtn.classList.remove("on");
      });
      document.addEventListener("keydown", function (e) {
        if (e.key === "Escape" && !emojiPanel.classList.contains("hidden")) {
          emojiPanel.classList.add("hidden"); emojiBtn.classList.remove("on");
        }
      });
      // 拖拽（仅标题栏）+ 右下角调整大小
      _makeChatDockDraggable(dock, dock.querySelector(".icd-hd"));
      _makeChatDockResizable(dock, dock.querySelector(".icd-resize"));

      // 恢复位置 / 尺寸 / 折叠态
      const p = _chatDockPref();
      if (p.left && p.top) { dock.style.left = p.left; dock.style.top = p.top; dock.style.right = "auto"; }
      else { dock.style.right = "20px"; dock.style.top = "120px"; }
      if (p.w) dock.style.width = p.w;
      if (p.h) dock.style.height = p.h;
      if (p.collapsed) dock.classList.add("collapsed");
      return dock;
    }
    function _chatInput() { return _chatDock && _chatDock.querySelector(".icd-input"); }
    function _chatInsertEmoji(emoji) {
      const inp = _chatInput();
      if (!inp || !emoji) return;
      const start = inp.selectionStart == null ? inp.value.length : inp.selectionStart;
      const end = inp.selectionEnd == null ? inp.value.length : inp.selectionEnd;
      inp.value = inp.value.slice(0, start) + emoji + inp.value.slice(end);
      const pos = start + emoji.length;
      inp.focus();
      try { inp.setSelectionRange(pos, pos); } catch (e) {}
    }
    function _chatScrollBottom() {
      const box = _chatDock && _chatDock.querySelector(".icd-msgs");
      if (box) box.scrollTop = box.scrollHeight;
    }
    function _makeChatDockDraggable(dock, handle) {
      let dragging = false, sx = 0, sy = 0, ox = 0, oy = 0;
      handle.addEventListener("mousedown", function (e) {
        if (e.target.closest(".icd-fold") || e.target.closest(".icd-close")) return;
        dragging = true;
        const r = dock.getBoundingClientRect();
        dock.style.left = r.left + "px"; dock.style.top = r.top + "px"; dock.style.right = "auto";
        sx = e.clientX; sy = e.clientY; ox = r.left; oy = r.top;
        document.body.style.userSelect = "none";
        e.preventDefault();
      });
      document.addEventListener("mousemove", function (e) {
        if (!dragging) return;
        const nx = Math.max(0, Math.min(window.innerWidth - dock.offsetWidth, ox + e.clientX - sx));
        const ny = Math.max(0, Math.min(window.innerHeight - 40, oy + e.clientY - sy));
        dock.style.left = nx + "px"; dock.style.top = ny + "px";
      });
      document.addEventListener("mouseup", function () {
        if (!dragging) return;
        dragging = false; document.body.style.userSelect = "";
        _saveChatDockPref();
      });
    }
    function _makeChatDockResizable(dock, handle) {
      if (!handle) return;
      let resizing = false, sx = 0, sy = 0, ow = 0, oh = 0, ol = 0, ot = 0;
      handle.addEventListener("mousedown", function (e) {
        resizing = true;
        const r = dock.getBoundingClientRect();
        ow = r.width; oh = r.height; ol = r.left; ot = r.top;
        sx = e.clientX; sy = e.clientY;
        dock.style.left = ol + "px"; dock.style.top = ot + "px"; dock.style.right = "auto";
        document.body.style.userSelect = "none";
        e.preventDefault(); e.stopPropagation();
      });
      document.addEventListener("mousemove", function (e) {
        if (!resizing) return;
        const minW = 280, minH = 240, pad = 12;
        const nw = Math.max(minW, Math.min(window.innerWidth - pad * 2, ow + e.clientX - sx));
        const nh = Math.max(minH, Math.min(window.innerHeight - pad * 2, oh + e.clientY - sy));
        // 向右拉宽超出视口时，自动向左扩展（保持右边缘不越界），这样贴右也能拉大
        let nl = ol;
        if (nl + nw > window.innerWidth - pad) nl = window.innerWidth - pad - nw;
        if (nl < pad) nl = pad;
        dock.style.width = nw + "px";
        dock.style.height = nh + "px";
        dock.style.left = nl + "px";
      });
      document.addEventListener("mouseup", function () {
        if (!resizing) return;
        resizing = false; document.body.style.userSelect = "";
        _saveChatDockPref();
      });
    }
    function _toggleChatDock(btn) {
      const s = _activeSess();
      if (!s) { toast("当前文件未在协作中", "warn"); return; }
      const dock = _ensureChatDock();
      if (!dock.classList.contains("hidden") && _chatDockToken === s.token) {
        _closeChatDock(); return;
      }
      _chatDockToken = s.token;
      dock.classList.remove("hidden");
      dock.classList.remove("collapsed");
      _chatRenderHistory(s);
      _clearChatUnread();
      if (btn) btn.classList.add("on");
      _chatScrollBottom();
      try { _chatInput().focus(); } catch (e) {}
      _saveChatDockPref();
    }
    function _closeChatDock() {
      if (_chatDock) _chatDock.classList.add("hidden");
      _chatDockToken = null;
      const btn = _topRight && _topRight.querySelector("#collabChatBtn");
      if (btn) btn.classList.remove("on");
    }
    function _clearChatUnread() {
      _chatUnread = 0;
      const u = _topRight && _topRight.querySelector("#collabChatUnread");
      if (u) u.style.display = "none";
    }
    function _bumpChatUnread() {
      const dock = _chatDock;
      if (dock && !dock.classList.contains("hidden") && !dock.classList.contains("collapsed")) return;
      _chatUnread++;
      const u = _topRight && _topRight.querySelector("#collabChatUnread");
      if (u) { u.textContent = _chatUnread > 99 ? "99+" : String(_chatUnread); u.style.display = ""; }
    }
    /* ---------------- 批注：解析锚点 / 渲染 / 收发 ---------------- */
    function _annParseAnchor(text) {
      const mm = /第\s*(\d+)(?::(\d+))?(?:\s*[–—-]\s*(\d+)(?::(\d+))?)?\s*行/.exec(String(text || ""));
      if (!mm) return null;
      return {
        sl: parseInt(mm[1], 10) || 1,
        sc: mm[2] ? (parseInt(mm[2], 10) || 1) : 1,
        el: mm[3] ? (parseInt(mm[3], 10) || parseInt(mm[1], 10) || 1) : (parseInt(mm[1], 10) || 1),
        ec: mm[4] ? (parseInt(mm[4], 10) || 1) : 0
      };
    }
    function _annAnnsFor(s, mid) {
      return (s.annotations || []).filter((a) => a.mid === mid);
    }
    function _annTime(ts) {
      const d = ts ? new Date(ts) : new Date();
      return ("0" + d.getHours()).slice(-2) + ":" + ("0" + d.getMinutes()).slice(-2);
    }
    function _annOnMessage(s, m) {
      if (!m) return;
      if (m.action === "del") {
        s.annotations = (s.annotations || []).filter((a) => a.id !== m.id);
      } else if (m.id && !(s.annotations || []).some((a) => a.id === m.id)) {
        s.annotations = s.annotations || [];
        s.annotations.push(m);
      }
      if (_chatDockToken === s.token) {
        const rows = _chatDock && _chatDock.querySelectorAll(".icd-msg");
        if (rows) rows.forEach((row) => {
          const mid = row.getAttribute("data-mid");
          if (!mid) return;
          const list = _annAnnsFor(s, mid);
          const btn = row.querySelector(".icd-ann-btn");
          if (btn) btn.innerHTML = '<i class="bi bi-chat-left-text"></i> 批注' + (list.length ? ' (' + list.length + ')' : '');
          const host = row.querySelector(".icd-ann-host");
          if (host && host.dataset.open) _annFillHost(s, row, mid, true);
        });
      }
      _annRefreshWidgets(s);
      if (m.action !== "del" && m.sid !== s.myId && _chatDockToken !== s.token) _bumpChatUnread();
    }
    function _annBox(s, mid) {
      const n = _annAnnsFor(s, mid).length;
      return '<button type="button" class="icd-ann-btn' + (n ? ' on' : '') + '">' +
        '<i class="bi bi-chat-left-text"></i> 批注' + (n ? ' (' + n + ')' : '') + '</button>' +
        '<div class="icd-ann-host"></div>';
    }
    function _annFillHost(s, row, mid, open) {
      const host = row && row.querySelector(".icd-ann-host");
      if (!host) return;
      host.dataset.open = open ? "1" : "";
      if (!open) { host.innerHTML = ""; return; }
      const list = _annAnnsFor(s, mid);
      let html = '<div class="icd-ann-box">';
      list.forEach((a) => {
        const canDel = a.sid === s.myId || (a.name && a.name === s.myName);
        html += '<div class="icd-ann-item"><span class="ah">' + esc(a.name || "协作者") + '</span>' +
          '<span class="at">' + _annTime(a.ts) + '</span>' +
          (canDel ? '<button type="button" class="ax" data-aid="' + esc(a.id) + '" title="删除批注">✕</button>' : '') +
          '<div>' + esc(a.text || "") + '</div></div>';
      });
      html += '<div class="icd-ann-form"><textarea rows="2" placeholder="每行一条批注，一次可写多条…">' + esc(s.annDraft[mid] || "") + '</textarea><button type="button" disabled>批量发送</button></div></div>';
      host.innerHTML = html;
      const input = host.querySelector("textarea");
      // 只取表单里的发送按钮，不能误选到批注条目的删除按钮（.ax）
      const sendBtn = host.querySelector(".icd-ann-form button");
      const annLines = () => (input.value || "").split(/\r?\n/).map((t) => t.trim()).filter(Boolean).slice(0, 50);
      const syncBtn = () => {
        s.annDraft[mid] = input.value;
        const n = annLines().length;
        sendBtn.disabled = !n;
        sendBtn.textContent = n > 1 ? ('批量发送 (' + n + ')') : '发送';
      };
      syncBtn();
      const doSend = () => {
        const lines = annLines();
        if (!lines.length) return;
        const loc = row.querySelector(".icd-chat-loc");
        const anchor = _annParseAnchor(loc ? loc.textContent : "");
        if (!anchor) { toast("该消息没有代码位置，无法批注", "warn"); return; }
        if (!_isOpen(s)) { toast("连接断开，批注未发送", "warn"); return; }
        try {
          lines.forEach((t) => s.ws.send(JSON.stringify({ type: "annotate", mid: mid, anchor: anchor, text: t.slice(0, 1000) })));
        } catch (e) { toast("发送失败", "err"); return; }
        input.value = ""; syncBtn();
      };
      sendBtn.onclick = doSend;
      // input 触发 syncBtn 会顺带保存草稿：别人发批注触发框体重建时，正在输入的多行内容不丢
      input.oninput = syncBtn;
      input.onkeydown = (e) => {
        if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); doSend(); }
        else if (e.key === "Escape") { host.dataset.open = ""; host.innerHTML = ""; }
      };
      host.querySelectorAll(".ax").forEach((x) => {
        x.onclick = (e) => {
          _annConfirmDel(s, x.getAttribute("data-aid"), x, e);
        };
      });
    }
    // 按批注锚点（起止行:列）在编辑器里精确高亮选中对应代码，并滚动定位
    function _annSelectCodeByAnchor(s, anchor) {
      const cm = s.cm && s.cm.cm ? s.cm.cm : (s.cm || (active && active.cm));
      if (!cm || !anchor) return false;
      const sl = Math.max(0, Math.min((parseInt(anchor.sl, 10) || 1) - 1, cm.lineCount() - 1));
      const sc = Math.max(0, (parseInt(anchor.sc, 10) || 1) - 1);
      const wantEl = (parseInt(anchor.el, 10) || 1) - 1;
      const el = Math.max(sl, Math.min(wantEl, cm.lineCount() - 1));
      const ec = anchor.ec ? Math.max(0, (parseInt(anchor.ec, 10) || 1) - 1) : null;
      const endLine = cm.getLine(el) || "";
      const endCh = ec === null ? endLine.length : Math.min(ec, endLine.length);
      try {
        cm.setSelection({ line: sl, ch: Math.min(sc, (cm.getLine(sl) || "").length) }, { line: el, ch: endCh });
        cm.scrollIntoView({ line: sl, ch: sc });
        cm.focus();
      } catch (e) { return false; }
      return true;
    }
    let _annConfirm = null, _annConfirmBound = false;
    function _annCloseConfirm() {
      if (_annConfirm) _annConfirm.classList.add("hidden");
      _annFloatPinned = false;
      _annScheduleFloatClose();
    }
    function _annConfirmDel(s, aid, anchorEl, evt) {
      if (!aid || !s) return;
      // 确认框显示期间固定住批注卡片，避免鼠标移到确认框时卡片自动隐藏
      if (_annFloatTimer) { clearTimeout(_annFloatTimer); _annFloatTimer = null; }
      _annFloatPinned = true;
      if (!_annConfirm) {
        _annConfirm = document.createElement("div");
        _annConfirm.className = "cm-ann-confirm hidden";
        _annConfirm.innerHTML = '<div class="cac-title">确定删除这条批注吗？删除后不可恢复。</div>' +
          '<div class="cac-btns"><button type="button" class="cac-cancel">取消</button>' +
          '<button type="button" class="cac-ok">确认删除</button></div>';
        document.body.appendChild(_annConfirm);
        _annConfirm.querySelector(".cac-cancel").onclick = _annCloseConfirm;
        _annConfirm.querySelector(".cac-ok").onclick = () => {
          const delId = _annConfirm.getAttribute("data-aid");
          const ss = _annConfirmSess;
          _annConfirm.classList.add("hidden");
          _annFloatPinned = false;
          if (delId && ss && _isOpen(ss)) ss.ws.send(JSON.stringify({ type: "annotate", action: "del", id: delId }));
        };
        if (!_annConfirmBound) {
          _annConfirmBound = true;
          document.addEventListener("keydown", (e) => { if (e.key === "Escape") _annCloseConfirm(); });
          document.addEventListener("mousedown", (e) => {
            if (_annConfirm && !_annConfirm.classList.contains("hidden") && e.target &&
                !_annConfirm.contains(e.target)) _annCloseConfirm();
          }, true);
        }
      }
      _annConfirm.setAttribute("data-aid", aid);
      _annConfirmSess = s;
      _annConfirm.classList.remove("hidden");
      const w = _annConfirm.offsetWidth, h = _annConfirm.offsetHeight;
      let px = (evt && typeof evt.clientX === "number") ? evt.clientX : 0;
      let py = (evt && typeof evt.clientY === "number") ? evt.clientY : 0;
      if (!px && !py && anchorEl) {
        const r = anchorEl.getBoundingClientRect();
        px = r.right; py = r.bottom;
      }
      const left = Math.max(8, Math.min(px + 12, window.innerWidth - w - 8));
      const top = Math.max(8, Math.min(py + 12, window.innerHeight - h - 8));
      _annConfirm.style.left = left + "px";
      _annConfirm.style.top = top + "px";
    }
    let _annConfirmSess = null;
    let _annFloat = null, _annFloatTimer = null, _annFloatPinned = false, _annFloatBound = false, _annFloatSess = null;
    function _annCloseFloat() {
      if (_annFloatTimer) { clearTimeout(_annFloatTimer); _annFloatTimer = null; }
      _annFloatPinned = false;
      if (_annFloat) _annFloat.classList.add("hidden");
    }
    function _annScheduleFloatClose() {
      if (_annFloatTimer) clearTimeout(_annFloatTimer);
      _annFloatTimer = setTimeout(() => {
        _annFloatTimer = null;
        if (!_annFloatPinned && _annFloat) _annFloat.classList.add("hidden");
      }, 180);
    }
    function _annEnsureFloat() {
      if (_annFloat) return _annFloat;
      _annFloat = document.createElement("div");
      _annFloat.className = "cm-ann-float hidden";
      document.body.appendChild(_annFloat);
      _annFloat.addEventListener("mouseenter", () => {
        if (_annFloatTimer) { clearTimeout(_annFloatTimer); _annFloatTimer = null; }
      });
      _annFloat.addEventListener("mouseleave", _annScheduleFloatClose);
      _annFloat.addEventListener("click", (e) => {
        const s = _annFloatSess;
        if (!s) return;
        if (e.target && e.target.closest && e.target.closest(".caf-add")) return;  // 添加框内点击不触发条目定位
        const del = e.target && e.target.closest ? e.target.closest(".ax") : null;
        if (del) {
          _annConfirmDel(s, del.getAttribute("data-aid"), del, e);
          return;
        }
        const item = e.target && e.target.closest ? e.target.closest(".caf-item[data-aid]") : null;
        if (!item) return;
        const a = (s.annotations || []).find((x) => x.id === item.getAttribute("data-aid"));
        if (!a) return;
        _annSelectCodeByAnchor(s, a.anchor);
        _annLocateChat(s, a.mid);
      });
      if (!_annFloatBound) {
        _annFloatBound = true;
        document.addEventListener("keydown", (e) => { if (e.key === "Escape") _annCloseFloat(); });
        window.addEventListener("resize", _annCloseFloat);
        document.addEventListener("scroll", (e) => {
          if (_annFloat && !_annFloat.classList.contains("hidden") &&
              !(e.target && _annFloat.contains(e.target))) _annCloseFloat();
        }, true);
        document.addEventListener("mousedown", (e) => {
          const t = e.target;
          if (_annFloat && !_annFloat.classList.contains("hidden") && t &&
              !_annFloat.contains(t) && !(t.closest && t.closest(".cm-ann-pill")) &&
              !(t.closest && t.closest(".cm-ann-confirm"))) _annCloseFloat();
        });
      }
      return _annFloat;
    }
    function _annLocateChat(s, mid) {
      const dock = _ensureChatDock();
      _chatDockToken = s.token;
      dock.classList.remove("hidden"); dock.classList.remove("collapsed");
      _chatRenderHistory(s);
      const row = dock.querySelector('.icd-msg[data-mid="' + (mid || "") + '"]');
      if (row) { row.scrollIntoView({ block: "center" }); _annFillHost(s, row, mid, true); }
    }
    function _annShowFloat(s, list, anchorEl, pinned, evt) {
      if (!list || !list.length || !anchorEl) return;
      const f = _annEnsureFloat();
      if (_annFloatTimer) { clearTimeout(_annFloatTimer); _annFloatTimer = null; }
      _annFloatPinned = !!pinned;
      _annFloatSess = s;
      let html = '<div class="caf-head">💬 批注 · ' + list.length + ' 条<span>点击定位代码</span></div>';
      list.forEach((a) => {
        const mine = a.sid === s.myId || (a.name && a.name === s.myName);
        html += '<div class="caf-item" data-aid="' + esc(a.id) + '">' +
          '<div class="caf-meta"><span class="caf-name">' + esc(a.name || "协作者") + '</span>' +
          '<span class="caf-time">' + _annTime(a.ts) + '</span>' +
          (mine ? '<button type="button" class="ax" data-aid="' + esc(a.id) + '" title="删除这条批注">删除</button>' : '') +
          '</div><div class="caf-text">' + esc(a.text || "") + '</div></div>';
      });
      // 卡片内直接添加批注（每行一条，批量），复用该行第一条批注的 mid + 锚点
      const mid0 = list[0].mid || "", anchor0 = list[0].anchor, draftKey = "float:" + mid0;
      s.annDraft = s.annDraft || {};
      html += '<div class="caf-add"><textarea rows="2" placeholder="添加批注（每行一条，一次可写多条）…">' +
        esc(s.annDraft[draftKey] || "") + '</textarea>' +
        '<button type="button" class="caf-add-btn" disabled>添加</button></div>';
      f.innerHTML = html;
      const addBox = f.querySelector(".caf-add");
      if (addBox) {
        const ta = addBox.querySelector("textarea"), ab = addBox.querySelector(".caf-add-btn");
        const syncAdd = () => {
          s.annDraft[draftKey] = ta.value;
          const n = (ta.value || "").split(/\r?\n/).map((x) => x.trim())
            .filter((x) => !!x).slice(0, 50).length;
          ab.disabled = !n;
          ab.textContent = n > 1 ? ("添加 (" + n + ")") : "添加";
        };
        ta.oninput = syncAdd;
        ta.onkeydown = (e) => {
          if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); if (!ab.disabled) ab.click(); }
        };
        ab.onclick = () => {
          const lines = (ta.value || "").split(/\r?\n/).map((x) => x.trim())
            .filter((x) => !!x).slice(0, 50);
          if (!lines.length) return;
          if (!_isOpen(s)) { toast("连接已断开，无法添加批注", "warn"); return; }
          lines.forEach((t) => s.ws.send(JSON.stringify({ type: "annotate", mid: mid0, anchor: anchor0, text: t.slice(0, 1000) })));
          s.annDraft[draftKey] = "";
          ta.value = "";
          syncAdd();
          toast("已添加 " + lines.length + " 条批注", "ok");
        };
        syncAdd();
      }
      f.classList.remove("hidden");
      const w = f.offsetWidth, h = f.offsetHeight;
      let px, py;
      if (evt && typeof evt.clientX === "number") {
        px = evt.clientX; py = evt.clientY;
      } else {
        const r = anchorEl.getBoundingClientRect();
        px = r.right; py = r.bottom;
      }
      const left = Math.max(8, Math.min(px + 12, window.innerWidth - w - 8));
      const top = Math.max(8, Math.min(py + 12, window.innerHeight - h - 8));
      f.style.left = left + "px";
      f.style.top = top + "px";
    }
    function _annRefreshWidgets(s) {
      _annCloseFloat();
      const cm = s.cm && s.cm.cm ? s.cm.cm : s.cm;   // 兼容 tab.cm 包装
      if (!cm || typeof cm.addLineWidget !== "function") return;
      (s.annWidgets || []).forEach((w) => { try { cm.removeLineWidget(w); } catch (e) {} });
      s.annWidgets = [];
      const byLine = {};
      (s.annotations || []).forEach((a) => {
        if (!a.anchor) return;
        const ln = Math.max(0, (parseInt(a.anchor.sl, 10) || 1) - 1);
        if (ln >= cm.lineCount()) return;
        (byLine[ln] = byLine[ln] || []).push(a);
      });
      Object.keys(byLine).forEach((k) => {
        const ln = parseInt(k, 10), list = byLine[k];
        const box = document.createElement("div");
        box.className = "cm-ann-widget";
        const pill = document.createElement("button");
        pill.type = "button";
        pill.className = "cm-ann-pill";
        pill.title = "查看批注（点击也可定位代码）";
        pill.innerHTML = '<b>' + list.length + '</b>';
        // 对齐到批注锚点的起始列（首个字符）上方
        let col = 999;
        list.forEach((a) => {
          const c = parseInt(a.anchor && a.anchor.sc, 10) || 1;
          col = Math.min(col, c);
        });
        if (col === 999) col = 1;
        let charW = 8;
        try { charW = cm.defaultCharWidth ? cm.defaultCharWidth() : 8; } catch (e) {}
        pill.style.left = Math.max(0, 4 + (col - 1) * charW) + "px";
        pill.style.top = ln === 0 ? "1px" : "-19px";
        pill.addEventListener("mouseenter", (e) => _annShowFloat(s, list, pill, false, e));
        pill.addEventListener("mouseleave", _annScheduleFloatClose);
        pill.addEventListener("focus", () => _annShowFloat(s, list, pill, false));
        pill.addEventListener("blur", _annScheduleFloatClose);
        pill.addEventListener("click", (e) => {
          _annShowFloat(s, list, pill, true, e);
          _annSelectCodeByAnchor(s, list[0].anchor);
          _annLocateChat(s, list[0].mid);
        });
        box.appendChild(pill);
        try { s.annWidgets.push(cm.addLineWidget(ln, box, { above: false, coverGutter: false })); } catch (e) {}
      });
    }
    function _chatOnWelcome(s) {
      const cur = _activeSess();
      if (cur && cur.token === s.token && _chatDockToken === s.token) _chatRenderHistory(s);
    }
    function _chatOnMessage(s, m) {
      // 只把「当前聊天窗对应的会话」的消息渲染进来；其它会话累加未读
      if (_chatDockToken === s.token) {
        _chatAppend(s, m);
        const mine = m.id === s.myId;
        if (!mine && _chatDock && (_chatDock.classList.contains("hidden") || _chatDock.classList.contains("collapsed"))) _bumpChatUnread();
        // 右键「批注选中代码」：刚发出的代码回包到了，自动展开该消息的批注框并聚焦
        if (m.type === "chat" && mine && m.mid && _pendingAnnotate) {
          _pendingAnnotate = false;
          const row = _chatDock && _chatDock.querySelector('.icd-msg[data-mid="' + m.mid + '"]');
          if (row && typeof _annFillHost === "function") {
            _annFillHost(s, row, m.mid, true);
            const ta = row.querySelector(".icd-ann-form textarea");
            if (ta) { ta.focus(); ta.scrollIntoView({ block: "nearest" }); }
          }
        }
      } else {
        const cur = _activeSess();
        if (!cur || cur.token !== s.token) _bumpChatUnread();
      }
    }
    function _chatRenderHistory(s) {
      if (!_chatDock) return;
      const box = _chatDock.querySelector(".icd-msgs");
      if (!box) return;
      box.innerHTML = '<div class="icd-empty"><i class="bi bi-chat-square-dots"></i><br>还没有消息，打个招呼吧</div>';
      (s.chat || []).forEach((m) => _chatAppend(s, m, true));
      _chatScrollBottom();
    }
    function _chatAppend(s, m, silent) {
      if (!_chatDock) return;
      const box = _chatDock.querySelector(".icd-msgs");
      if (!box) return;
      const empty = box.querySelector(".icd-empty");
      if (empty) empty.remove();
      // 刷新会换新连接 id，历史消息仍带旧 id；用昵称兜底，保持自己发的消息在右侧
      const mine = m.id === s.myId || (silent && m.name && s.myName && m.name === s.myName);
      const color = m.color || "#6cb6ff";
      const ts = m.ts ? new Date(m.ts) : new Date();
      const time = ("0" + ts.getHours()).slice(-2) + ":" + ("0" + ts.getMinutes()).slice(-2);
      const mid = m.mid || "";
      const row = document.createElement("div");
      row.className = "icd-msg" + (mine ? " mine" : "");
      if (mid) row.setAttribute("data-mid", mid);
      row.innerHTML =
        '<span class="icd-av" style="background:' + esc(color) + '">' + esc(_initial(m.name)) + '</span>' +
        '<div class="icd-body2"><div class="icd-meta"><span class="icd-name">' + esc(m.name || "协作者") +
        '</span><span class="icd-time">' + time + '</span></div>' +
        '<div class="icd-bubble' + (_chatEmojiOnly(m.text) ? ' emoji-only' : '') + '">' +
        _chatRichText(m.text) + '</div>' +
        (mid ? _annBox(s, mid) : '') + '</div>';
      if (mid) {
        const annBtn = row.querySelector(".icd-ann-btn");
        if (annBtn) annBtn.onclick = () => {
          const host = row.querySelector(".icd-ann-host");
          _annFillHost(s, row, mid, !host || !host.dataset.open);
        };
      }
      // 点击黄色标注：按精确起止位置（行:列）选中对应字符串，兼容旧的「第 N–M 行」格式
      const loc = row.querySelector(".icd-chat-loc");
      if (loc) {
        const jump = () => {
          const mm = /第\s*(\d+)(?::(\d+))?(?:\s*[–—-]\s*(\d+)(?::(\d+))?)?\s*行/.exec(loc.textContent || "");
          if (!mm) return;
          const cm = active && active.cm;
          if (!cm) { toast("当前没有打开的编辑器", "warn"); return; }
          const sl = Math.max(0, parseInt(mm[1], 10) - 1);
          let sc = mm[2] ? Math.max(0, parseInt(mm[2], 10) - 1) : 0;
          let el = mm[3] ? Math.max(sl, parseInt(mm[3], 10) - 1) : sl;
          let ec = mm[4] ? Math.max(0, parseInt(mm[4], 10) - 1) : (cm.getLine(el) || "").length;
          el = Math.min(el, cm.lineCount() - 1);
          sc = Math.min(sc, (cm.getLine(sl) || "").length);
          ec = Math.min(ec, (cm.getLine(el) || "").length);
          cm.setSelection({ line: sl, ch: sc }, { line: el, ch: ec });
          cm.scrollIntoView({ line: sl, ch: sc });
          cm.focus();
        };
        loc.addEventListener("click", jump);
        loc.addEventListener("keydown", (e) => {
          if (e.key === "Enter" || e.key === " ") { e.preventDefault(); jump(); }
        });
      }
      box.appendChild(row);
      if (!silent) _chatScrollBottom();
    }
    function _chatSend() {
      const inp = _chatInput();
      if (!inp) return;
      const text = (inp.value || "").trim();
      if (!text) return;
      const s = (_chatDockToken && S.sessions[_chatDockToken]) || _activeSess();
      if (!s || !_isOpen(s)) { toast("连接断开，消息未发送", "warn"); return; }
      try { s.ws.send(JSON.stringify({ type: "chat", text: text })); } catch (e) { toast("发送失败", "err"); return; }
      inp.value = ""; inp.focus();
    }
    // 消息首行标注：精确起止位置（行 + 列）+ 字符数，点击可还原到具体字符串
    function _chatSelectionHeader(cm, text) {
      if (!cm) return "";
      const t = (text || "").trim();
      if (!t) return "";
      let from, to;
      try {
        if (cm.somethingSelected && cm.somethingSelected()) {
          from = cm.getCursor("from"); to = cm.getCursor("to");
        } else {
          const cur = cm.getCursor();
          from = { line: cur.line, ch: 0 };
          to = { line: cur.line, ch: (cm.getLine(cur.line) || "").length };
        }
      } catch (e) { return ""; }
      const range = "第 " + ((from.line || 0) + 1) + ":" + ((from.ch || 0) + 1) +
        "–" + ((to.line || 0) + 1) + ":" + ((to.ch || 0) + 1) + " 行";
      return "📄 " + range + " · " + Array.from(t).length + " 字符";
    }
    // 把一段文本发到当前协作会话的聊天室（右键菜单 / 一键发送按钮共用）
    function _chatSendSelectionText(text, header) {
      text = String(text || "").trim();
      if (!text) return;
      const s = _activeSess();
      if (!s || !_isOpen(s)) { toast("当前文件未在协作中", "warn"); return; }
      const dock = _ensureChatDock();
      _chatDockToken = s.token;
      dock.classList.remove("hidden"); dock.classList.remove("collapsed");
      _chatRenderHistory(s);
      const prefix = header ? header + "\n" : "";
      const room = 2000 - prefix.length;
      if (text.length > room) text = text.slice(0, room);
      const inp = _chatInput();
      if (inp) inp.value = prefix + text;
      _chatSend();
      _clearChatUnread(); _chatScrollBottom(); _saveChatDockPref();
    }
    // 聊天输入区的一键发送：取当前激活编辑器里选中的代码（没选中则用当前行）
    function _chatSendSelection() {
      let text = "";
      const cm = active && active.cm;
      if (cm) {
        text = cm.getSelection();
        if (!text) text = cm.getLine(cm.getCursor().line) || "";
      }
      text = (text || "").trim();
      if (!text) { toast("请先在编辑器中选中代码", "warn"); return; }
      _chatSendSelectionText(text, _chatSelectionHeader(cm, text));
    }
    document.addEventListener("collab-send-chat", function (e) {
      const text = String((e && e.detail) || "").trim();
      _chatSendSelectionText(text, _chatSelectionHeader(active && active.cm, text));
    });
    // 右键「批注选中代码」：把选中代码发到聊天室（带行列标注），发出后自动展开那条消息的批注框
    document.addEventListener("collab-annotate-selection", function (e) {
      const text = String((e && e.detail) || "").trim();
      if (!text) return;
      _pendingAnnotate = true;
      _chatSendSelectionText(text, _chatSelectionHeader(active && active.cm, text));
      // 若发送被拦截（未在协作/连接断开），清掉标记，避免影响下一条普通消息
      const s = _activeSess();
      if (!s || !_isOpen(s)) _pendingAnnotate = false;
    });

    /* ================= 成员管理面板（房主）：白名单增删 + 踢出在线成员 ================= */
    let _memberPanel = null;

    function _closeMemberPanel() {
      if (_memberPanel) { _memberPanel.remove(); _memberPanel = null; }
    }

    /* 打开面板：锚定在右上角按钮下方，异步拉取房间成员/白名单数据 */
    function _openMemberPanel(btn) {
      const s = _activeSess();
      if (!s || !s.isHost) { toast("仅房主可管理成员", "warn"); return; }
      if (_memberPanel) { _closeMemberPanel(); return; }
      _memberPanel = document.createElement("div");
      _memberPanel.className = "collab-mp";
      _memberPanel.innerHTML =
        '<div class="mp-hd"><i class="bi bi-people-fill"></i> 成员管理' +
        '<button class="mp-x" title="关闭"><i class="bi bi-x-lg"></i></button></div>' +
        '<div class="mp-bd"><div class="mp-loading">加载中…</div></div>';
      document.body.appendChild(_memberPanel);
      // 定位：贴在编辑区右上角容器下方
      const r = btn.getBoundingClientRect();
      const w = 340;
      _memberPanel.style.top = Math.round(r.bottom + 8) + "px";
      _memberPanel.style.right = Math.round(Math.max(10, window.innerWidth - r.right)) + "px";
      _memberPanel.style.width = w + "px";
      _memberPanel.querySelector(".mp-x").onclick = _closeMemberPanel;
      _memberPanel._token = s.token;
      // 点击面板外部关闭（延迟绑定，避免本次点击立即触发）
      setTimeout(() => {
        const outside = (ev) => {
          if (!_memberPanel) { document.removeEventListener("mousedown", outside); return; }
          if (!_memberPanel.contains(ev.target) && ev.target !== btn && !btn.contains(ev.target)) {
            _closeMemberPanel();
            document.removeEventListener("mousedown", outside);
          }
        };
        document.addEventListener("mousedown", outside);
      }, 0);
      _loadMemberData();
    }

    /* 拉取 GET /members，渲染面板。token 变了（切换文件）则关闭旧面板 */
    async function _loadMemberData() {
      if (!_memberPanel) return;
      const token = _memberPanel._token;
      try {
        const resp = await fetch("/api/collab/" + _enc(token) + "/members", { credentials: "same-origin" });
        const d = await resp.json();
        if (!_memberPanel || _memberPanel._token !== token) return;
        if (!resp.ok || d.error) throw new Error(d.error || "加载失败");
        _renderMemberPanel(d);
      } catch (e) {
        if (_memberPanel) _memberPanel.querySelector(".mp-bd").innerHTML =
          '<div class="mp-loading">加载失败：' + esc(e.message || String(e)) + '</div>';
      }
    }

    function _renderMemberPanel(d) {
      if (!_memberPanel) return;
      const s = _activeSess();
      const url = location.origin + "/?collab=" + _enc(_memberPanel._token);
      const allowed = d.allowedUsers || [];
      const online = d.peers || [];
      const peersHtml = online.length ? online.map((p) => {
        const nm = p.name || "协作者";
        const wlOn = allowed.indexOf(nm) >= 0;
        const wlBtn = '<button class="mp-wl' + (wlOn ? " on" : "") + '" data-user="' + esc(nm) +
          '" title="' + (wlOn ? "从白名单移除" : "加入白名单") + '">' +
          '<i class="bi ' + (wlOn ? "bi-person-check-fill" : "bi-person-plus") + '"></i>' +
          (wlOn ? "取消白名单" : "加白名单") + '</button>';
        return '<div class="mp-member">' +
          '<span class="mp-dot" style="background:' + esc(p.color || "#6cb6ff") + '">' +
            esc(_initial(p.name)) + '</span>' +
          '<span class="mp-name">' + esc(nm) +
            (p.host ? '<b class="c-host-badge">· 房主</b>' : "") +
            (p.viewer && !p.host ? ' <span class="c-view-badge">仅查看</span>' : "") +
          '</span>' +
          /* 房主不受白名单限制，也不显示白名单切换按钮 */
          (p.host ? '' : wlBtn) +
          (p.host ? '<span class="mp-self">不可移除</span>' :
            '<button class="mp-kick" data-id="' + esc(p.id) + '" title="踢出该成员"><i class="bi bi-person-x"></i> 踢出</button>') +
        '</div>';
      }).join("") : '<div class="mp-empty">暂无其他在线成员</div>';
      const allowedHtml = allowed.length ? allowed.map((u) =>
        '<span class="mp-chip">' + esc(u) +
        '<button class="mp-chip-x" data-user="' + esc(u) + '" title="移出白名单"><i class="bi bi-x"></i></button></span>'
      ).join("") : '<span class="mp-hint">未限制（任何人凭链接可加入）</span>';

      const bd = _memberPanel.querySelector(".mp-bd");
      bd.innerHTML =
        '<div class="mp-sec"><div class="mp-sec-hd"><i class="bi bi-people"></i> 在线成员（' + online.length + '）</div>' +
          '<div class="mp-members">' + peersHtml + '</div></div>' +
        '<div class="mp-sec"><div class="mp-sec-hd"><i class="bi bi-person-check"></i> 加入白名单' +
          '<span class="mp-sub">仅名单内昵称可加入；留空=不限</span></div>' +
          '<div class="mp-chips">' + allowedHtml + '</div>' +
          '<div class="mp-add"><input class="mp-input" id="mpAddUser" placeholder="输入允许的用户名" maxlength="40">' +
          '<button class="mp-addbtn" id="mpAddBtn"><i class="bi bi-plus-lg"></i> 添加</button></div></div>' +
        '<div class="mp-sec"><div class="mp-sec-hd"><i class="bi bi-link-45deg"></i> 邀请链接</div>' +
          '<div class="mp-add"><input class="mp-input" id="mpLink" readonly value="' + esc(url) + '">' +
          '<button class="mp-addbtn" id="mpCopy"><i class="bi bi-clipboard"></i> 复制</button></div></div>';

      // 行内白名单切换：点一下把该成员加入/移出白名单（昵称=名单项）
      bd.querySelectorAll(".mp-wl").forEach((b) => {
        b.onclick = () => {
          const nm = b.dataset.user;
          const wasOn = b.classList.contains("on");
          const next = wasOn ? allowed.filter((u) => u !== nm) : allowed.concat([nm]);
          _postAllowed(next, null, wasOn ? "已取消 " + nm + " 的白名单" : "已将 " + nm + " 加入白名单");
        };
      });

      // 踢人
      bd.querySelectorAll(".mp-kick").forEach((b) => {
        b.onclick = () => {
          const nm = b.closest(".mp-member").querySelector(".mp-name").textContent.trim();
          uiConfirmPop(b, {
            title: "踢出成员",
            msg: "将「" + nm + "」移出本次协作并断开其连接，确定继续？",
            okText: "踢出", danger: true,
          }).then((ok) => {
            if (!ok) return;
            const token = _memberPanel && _memberPanel._token;
            fetch("/api/collab/" + _enc(token) + "/kick", {
              method: "POST", headers: { "Content-Type": "application/json" },
              credentials: "same-origin",
              body: JSON.stringify({ hostKey: (_hostKeys()[token] || ""), peerId: b.dataset.id }),
            }).then(async (r) => {
              const j = await r.json();
              if (!r.ok || j.error) throw new Error(j.error || "踢出失败");
              toast("已踢出：" + (j.name || nm), "ok");
              _loadMemberData();
            }).catch((e) => toast((e && e.message) || "踢出失败", "err"));
          });
        };
      });

      // 白名单添加 / 移除
      const addUser = () => {
        const inp = bd.querySelector("#mpAddUser");
        const nm = (inp.value || "").trim();
        if (!nm) { toast("请输入用户名", "warn"); return; }
        const next = allowed.concat([nm]);
        _postAllowed(next, inp);
      };
      bd.querySelector("#mpAddBtn").onclick = addUser;
      bd.querySelector("#mpAddUser").onkeydown = (e) => { if (e.key === "Enter") addUser(); };
      bd.querySelectorAll(".mp-chip-x").forEach((b) => {
        b.onclick = () => _postAllowed(allowed.filter((u) => u !== b.dataset.user), null);
      });

      // 复制邀请链接
      bd.querySelector("#mpCopy").onclick = () => { copyText(url); toast("邀请链接已复制", "ok"); };
    }

    /* POST 更新白名单，成功后局部刷新面板与房间列表。msg 可覆盖默认提示语 */
    async function _postAllowed(users, inp, msg) {
      if (!_memberPanel) return;
      const token = _memberPanel._token;
      try {
        const resp = await fetch("/api/collab/" + _enc(token) + "/members", {
          method: "POST", headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify({ hostKey: (_hostKeys()[token] || ""), allowedUsers: users }),
        });
        const d = await resp.json();
        if (!resp.ok || d.error) throw new Error(d.error || "保存失败");
        if (inp) inp.value = "";
        toast(msg || (users.length ? "白名单已更新" : "已取消用户限制"), "ok");
        _loadMemberData();
        _refreshRooms();
      } catch (e) {
        toast((e && e.message) || "保存失败", "err");
      }
    }

    /* 从服务端重新拉取权威内容覆盖本地编辑器（修复两端不一致）。
       服务端 resync 会回发 welcome，welcome 处理会重置文本并聚焦该文件。 */
    function _reloadFromServer(s, path) {
      _openPath(path || (s && s.room && s.room.path));   // 立刻在编辑区打开 / 切到该文件
      if (!s || !_isOpen(s)) { toast("该文件未连接，无法载入最新内容", "warn"); return; }
      s.pending = [];
      s.wantFocus = true;
      s.reloading = true;
      try { s.ws.send(JSON.stringify({ type: "resync" })); toast("正在载入服务器最新内容…", "ok"); }
      catch (e) { s.reloading = false; toast("载入失败", "err"); }
    }

    /* ---------------- 结束会话 ---------------- */
    /* 清掉某个会话在编辑器里留下的全部协作标注：改动行淡色底、改动字符加粗着色、
       行末作者标签，并清空「已改动」图例。停止分享 / 协作结束后调用，让编辑器恢复正常显示。 */
    function _clearEditorMarks(s, cm) {
      cm = cm || (s && s.cm);
      if (!cm) return;
      const n = cm.lineCount();
      for (let i = 0; i < n; i++) _clearLineBg(cm, i);   // 行背景（无标注的行会直接跳过）
      if (s) {
        _clearAllInk(s);                                 // 字符级加粗着色
        _clearTags(s);                                   // 行末作者标签
        s.editedBy = {};
      }
      _updateLegend();                                   // 无会话时图例自动隐藏
      _updateOnline();                                   // 在线用户列表同步隐藏
    }

    function _endSession(token, opts) {
      opts = opts || {};
      const s = S.sessions[token];
      if (s) {
        if (s._bindTimer) { clearInterval(s._bindTimer); s._bindTimer = null; }
        if (s.ws) {
          // 主动关闭前先摘掉事件回调：ws.close() 是异步握手，紧随其后的
          // 「停止房间」DELETE 会在握手完成前向本连接广播 closed，连接被
          // 异常断开会触发 onerror 误报「协作连接出错」——这里摘掉即静默
          try { s.ws.onclose = s.ws.onerror = s.ws.onmessage = null; } catch (e) {}
          try { s.ws.close(); } catch (e) {}
          s.ws = null;
        }
        if (s.cm) {
          try { s.cm.off("changes", s.onChanges); s.cm.off("cursorActivity", s.onCursor); } catch (e) {}
          // 退出协作后把协作期留下的标注（改动行背景 / 字符着色 / 作者标签）全部清掉：
          // 编辑器自动恢复成正常代码编辑器显示效果
          try { _clearEditorMarks(s, s.cm); } catch (e) {}
        }
        Object.keys(s.marks).forEach((id) => _clearRemoteCursor(s, id));
        delete S.sessions[token];
      }
      if (opts.stopRoom) {
        fetch("/api/collab/rooms/" + _enc(token), { method: "DELETE" })
          .then(() => _refreshRooms())
          .catch(() => _refreshRooms());
      } else {
        _refreshRooms();
      }
      _updateUI();
    }

    /* ================= 批量分享：勾选文件夹/文件一起共同编辑 =================
       右键菜单「分享共同编辑…」打开选择器：勾选若干文件/文件夹 →
       为每个文件建一个房间（同批次共用一个「分享组」id）→ 受邀者页按组列出
       被勾选的文件，点击即可进入对应文件的共同编辑。 */
    const SHARE_SKIP_RE = /^(node_modules|\.git|__pycache__|\.venv|venv|dist|build|\.idea|\.vscode|logs?|site-packages|\.next|target)$/i;
    const SHARE_MAX_FILES = 120;
    let _shareOv = null;

    function _spClose() {
      if (_shareOv) { _shareOv.remove(); _shareOv = null; }
      document.removeEventListener("keydown", _spKey, true);
    }
    function _spKey(ev) { if (ev.key === "Escape") { ev.stopPropagation(); _spClose(); } }

    window.IDECollabSharePicker = function (rootDir) {
      _spClose();
      const ov = document.createElement("div");
      ov.className = "collab-overlay";
      ov.innerHTML =
        '<div class="collab-modal sp-modal">' +
          '<div class="collab-head"><i class="bi bi-share"></i> 分享共同编辑' +
            '<span class="sp-path">' + esc(rootDir) + '</span>' +
            '<button class="c-close" id="spClose" title="关闭 (Esc)">×</button></div>' +
          '<div class="sp-bar"><span class="sp-hint">勾选文件或文件夹（勾选文件夹＝共享其中全部文件，' +
            '最多 ' + SHARE_MAX_FILES + ' 个，自动跳过 node_modules / .git 等）</span></div>' +
          '<div class="sp-tree" id="spTree"></div>' +
          '<div class="sp-foot"><span class="sp-count" id="spCount">已勾选：0 个文件</span>' +
            '<button class="collab-btn" id="spGo">开始分享</button></div>' +
          '<div class="sp-link" id="spLink" style="display:none"></div>' +
        '</div>';
      document.body.appendChild(ov);
      _shareOv = ov;
      const pickedFiles = new Set(), pickedDirs = new Set();
      const treeEl = ov.querySelector("#spTree");
      const countEl = ov.querySelector("#spCount");
      const updCount = () => {
        countEl.textContent = "已勾选：文件 " + pickedFiles.size + " 个 · 文件夹 " + pickedDirs.size + " 个";
      };

      function mkRow(path, name, isDir, depth) {
        const item = document.createElement("div");
        item.className = "sp-item";
        const r = document.createElement("div");
        r.className = "sp-row" + (isDir ? " dir" : "");
        r.style.paddingLeft = (6 + depth * 16) + "px";
        r.innerHTML =
          '<span class="tw">' + (isDir ? '<i class="bi bi-chevron-right"></i>' : "") + '</span>' +
          '<input type="checkbox" class="sp-ck">' +
          '<span class="ic"><i class="bi ' + (isDir ? "bi-folder-fill" : "bi-file-earmark") + '"></i></span>' +
          '<span class="nm">' + esc(name) + '</span>';
        const kids = document.createElement("div");
        kids.className = "sp-kids";
        kids.style.display = "none";
        item.appendChild(r);
        item.appendChild(kids);
        const ck = r.querySelector(".sp-ck");
        if (isDir) {
          const toggleOpen = () => {
            const open = kids.style.display !== "none";
            if (!open && !kids.dataset.loaded) {
              kids.dataset.loaded = "1";
              loadDir(path, kids, depth + 1);
            }
            kids.style.display = open ? "none" : "block";
            r.querySelector(".tw").innerHTML =
              open ? '<i class="bi bi-chevron-right"></i>' : '<i class="bi bi-chevron-down"></i>';
          };
          r.querySelector(".tw").onclick = (e) => { e.stopPropagation(); toggleOpen(); };
          r.querySelector(".nm").onclick = toggleOpen;
          ck.onchange = () => {
            if (ck.checked) pickedDirs.add(path); else pickedDirs.delete(path);
            r.classList.toggle("on", ck.checked);
            updCount();
          };
        } else {
          ck.onchange = () => {
            if (ck.checked) pickedFiles.add(path); else pickedFiles.delete(path);
            r.classList.toggle("on", ck.checked);
            updCount();
          };
        }
        return item;
      }

      function loadDir(dir, box, depth) {
        box.innerHTML = '<div class="sp-row" style="padding-left:' + (6 + depth * 16) + 'px">' +
          '<span class="nm" style="color:#8a8a8a">加载中…</span></div>';
        fetch("/api/files?path=" + _enc(dir))
          .then((r) => r.json())
          .then((d) => {
            box.innerHTML = "";
            const items = (d && d.items) || [];
            if (!items.length) {
              box.innerHTML = '<div class="sp-row" style="padding-left:' + (6 + depth * 16) + 'px">' +
                '<span class="nm" style="color:#8a8a8a">（空）</span></div>';
              return;
            }
            items.sort((a, b) => (!!b.is_dir - !!a.is_dir) ||
              String(a.name || "").localeCompare(String(b.name || ""), "zh-CN"));
            items.forEach((it) => {
              const p = dir.replace(/\/+$/, "") + "/" + it.name;
              box.appendChild(mkRow(p, it.name || "", !!it.is_dir, depth));
            });
          })
          .catch(() => { box.innerHTML = '<div class="sp-row"><span class="nm" style="color:#c98">加载失败</span></div>'; });
      }

      /* 把勾选的文件夹展开成其中的文件清单（跳过依赖目录，限制数量） */
      function collectDir(dir, out, depth) {
        if (depth > 6 || out.length >= SHARE_MAX_FILES) return Promise.resolve();
        return fetch("/api/files?path=" + _enc(dir))
          .then((r) => r.json())
          .then((d) => Promise.all(((d && d.items) || []).map((it) => {
            if (out.length >= SHARE_MAX_FILES) return null;
            const p = dir.replace(/\/+$/, "") + "/" + it.name;
            if (it.is_dir) {
              if (SHARE_SKIP_RE.test(it.name)) return null;
              return collectDir(p, out, depth + 1);
            }
            if (out.indexOf(p) < 0) out.push(p);
            return null;
          })))
          .catch(() => {});
      }

      ov.querySelector("#spClose").onclick = _spClose;
      ov.addEventListener("mousedown", (e) => { if (e.target === ov) _spClose(); });
      document.addEventListener("keydown", _spKey, true);
      loadDir(rootDir, treeEl, 0);

      ov.querySelector("#spGo").onclick = async () => {
        const goBtn = ov.querySelector("#spGo");
        goBtn.disabled = true;
        goBtn.textContent = "正在创建…";
        const files = [];
        pickedFiles.forEach((f) => { if (files.indexOf(f) < 0) files.push(f); });
        for (const d of pickedDirs) await collectDir(d, files, 0);
        if (!files.length) {
          toast("请先勾选要共享的文件", "warn");
          goBtn.disabled = false; goBtn.textContent = "开始分享";
          return;
        }
        const gid = "g" + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
        const nm = _defaultName();
        let ok = 0, fail = 0;
        for (const f of files) {
          try {
            const r = await fetch("/api/collab/rooms", {
              method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ path: f, group: gid }),
            });
            const d = await r.json();
            if (d.error) { fail++; continue; }
            _saveHostKey(d.token, d.hostKey);
            // 已在编辑区打开的文件立刻接上会话；没打开的等用户打开时自动载入
            const tab = findTab(f);
            if (tab && tab.cm) {
              _connectSession(d.token, nm, _colorFor(nm), d.hostKey, { autoOpen: false });
            }
            ok++;
          } catch (e) { fail++; }
        }
        _refreshRooms();
        toast("已共享 " + ok + " 个文件" + (fail ? "（失败 " + fail + " 个）" : ""), ok ? "ok" : "err");
        // 展示一条组邀请链接：打开即看到被勾选的全部文件
        const link = location.origin + "/collab?collab=" + encodeURIComponent(gid);
        const linkEl = ov.querySelector("#spLink");
        linkEl.style.display = "block";
        linkEl.innerHTML =
          '<div class="sp-linktxt">邀请链接（打开后可见上面勾选的全部文件，点击即可共同编辑）：</div>' +
          '<div class="sp-linkrow"><input readonly value="' + esc(link) + '">' +
          '<button class="collab-btn ghost" id="spCopy">复制</button></div>';
        linkEl.querySelector("#spCopy").onclick = () => { copyText(link); toast("邀请链接已复制", "ok"); };
        goBtn.textContent = "已分享 " + ok + " 个文件";
      };
    };

    /* ---------------- 对外暴露：标题栏按钮 & 链接自动加入 ---------------- */
    window.openCollab = openCollab;
    window.IDECollabAutoJoin = function (token) {
      if (!token) return;
      const hk = _hostKeys()[token];          // 本机创建过的房间：带上房主密钥
      const name = _defaultName();      // 固定用登录用户名（不再是随机的房主/访客+数字）
      _render();
      _connectSession(token, name, _randColor(), hk, { focus: true });
    };

    // 页面带 ?collab=token 时自动弹窗加入
    try {
      const t = new URLSearchParams(location.search).get("collab");
      if (t) setTimeout(() => window.IDECollabAutoJoin(t), 400);
    } catch (e) {}

    /* 刷新页面后自动恢复本机创建、且服务端仍在的所有房间（每个文件一条连接）。
       否则房主一刷新就断线，服务端宽限期一过房间仍会被回收。 */
    function _autoRejoinOwned() {
      try { if (new URLSearchParams(location.search).get("collab")) return; } catch (e) {}
      const hk = _hostKeys();
      const owned = (S.knownRooms || []).filter((r) => r.token && hk[r.token] && !S.sessions[r.token]);
      if (!owned.length) return;
      // 自动恢复只重连房间：不打开文件、不切换标签，保持用户原来的标签组与焦点
      const nm = _defaultName();              // 所有恢复的会话共用同一个昵称
      owned.forEach((r) => {
        _connectSession(r.token, nm, _randColor(), hk[r.token], { focus: false, autoOpen: false });
      });
      toast("已恢复 " + owned.length + " 个协作房间（文件已打开时自动同步）", "ok");
    }

    // 标签切换立即同步协作工具栏：activate() 在设置完 active 后广播 activeTabChanged，
    // 这里同步收听，切到未共享文件即刻隐藏右上角在线成员/按钮，不再等 700ms 轮询。
    try {
      if (window.IDE && window.IDE.events && typeof window.IDE.events.on === "function") {
        ["activeTabChanged", "fileClosed"].forEach((ev) => {
          window.IDE.events.on(ev, () => { _syncFab(); });
        });
      }
    } catch (e) {}

    // 悬浮对比按钮：跟随标签切换 / 窗口尺寸变化保持显示与定位
    // 顺带 700ms 兜底：带「协作中」标记的标签若还没载入（编辑器就绪较晚、绑定失效等），补一次
    try {
      window.addEventListener("resize", _positionTopRight);
      setInterval(() => {
        _syncFab();
        try { (tabs || []).forEach((t) => _autoLoadTab(t)); } catch (e) {}
      }, 700);
      _syncFab();
    } catch (e) {}

    // 启动即拉取服务端现存房间：刷新后「协作中的文件」立即可见，并自动恢复本机房间
    _refreshRooms().then(_autoRejoinOwned);
  })();
