  /* ================================================================
     68_图片背景：IDE 图片背景引擎（设置 → 外观 → 界面背景）
     读取 ide.settings.bg*，通过 CSS 变量 + body.ide-bg-on 控制；
     背景图库由 /api/ide/wallpaper/bing 代理并落盘缓存，断网时回退本地缓存。
     ================================================================ */
  (function () {
    const BG_DEFAULTS = {
      bgEnabled: false, bgMode: "bing", bgUrl: "",
      bgVeil: 45, bgAlpha: 86, bgFit: "cover", bgId: "",
    };
    function bgCfg() {
      let saved = {};
      try { saved = JSON.parse(localStorage.getItem("ide.settings") || "{}"); } catch (_) {}
      return Object.assign({}, BG_DEFAULTS, saved);
    }
    function bgSafeUrl(u) {
      const s = String(u || "").trim();
      if (!s) return "";
      if (/^(\/api\/ide\/wallpaper\/|\/static\/)/.test(s)) return s;
      if (/^https?:\/\//i.test(s)) return s;
      if (/^data:image\/(png|jpe?g|webp|gif);base64,/i.test(s)) return s;
      return "";
    }
    // 供设置页/其它模块实时调用：cfg 不传时读 localStorage
    window.ideApplyBgSettings = function (cfg) {
      const c = Object.assign({}, BG_DEFAULTS, cfg || bgCfg());
      const root = document.documentElement, body = document.body;
      if (!body) return;
      const url = bgSafeUrl(c.bgUrl);
      const veil = Math.max(0, Math.min(90, Number(c.bgVeil) || 0)) / 100;
      const alpha = Math.max(40, Math.min(100, Number(c.bgAlpha) || 86)) / 100;
      const fit = ["cover", "contain", "auto"].indexOf(c.bgFit) >= 0 ? c.bgFit : "cover";
      root.style.setProperty("--ide-bg-veil", String(veil));
      root.style.setProperty("--ide-bg-panel", String(alpha));
      root.style.setProperty("--ide-bg-size", fit === "auto" ? "auto" : fit);
      if (url) {
        root.style.setProperty("--ide-bg-img", 'url("' + url.replace(/"/g, "%22") + '")');
      } else {
        root.style.removeProperty("--ide-bg-img");
      }
      body.classList.toggle("ide-bg-on", !!c.bgEnabled && !!url);
      // 开启但尚未选图且来源为 Bing 时，自动拉一张 Bing 今日壁纸兜底（本地/自定义不自动拉取）
      if (c.bgEnabled && !url && c.bgMode === "bing") {
        window.ideBgFetchBing(1).then(list => {
          if (list && list[0] && typeof ideSettingSet === "function") {
            ideSettingSet("bgUrl", list[0].url);
            ideSettingSet("bgId", list[0].id);
            const cur = bgCfg();
            cur.bgUrl = list[0].url; cur.bgId = list[0].id;
            window.ideApplyBgSettings(cur);
          }
        }).catch(() => {});
      }
    };
    window.ideBgFetchBing = function (n) {
      return fetch("/api/ide/wallpaper/bing?n=" + (n || 8), { credentials: "same-origin" })
        .then(r => r.ok ? r.json() : Promise.reject(new Error("HTTP " + r.status)))
        .then(d => (d && d.ok && Array.isArray(d.images)) ? d.images : Promise.reject(new Error(d && d.error || "图库为空")));
    };
    window.ideBgLocalList = function () {
      return fetch("/api/ide/wallpaper/local", { credentials: "same-origin" })
        .then(r => r.ok ? r.json() : Promise.reject(new Error("HTTP " + r.status)))
        .then(d => (d && Array.isArray(d.images)) ? d.images : []);
    };
    // 上传一张或多张本地背景图：逐张提交，避免多张大图合并请求超过 32MB 上限
    window.ideBgUpload = function (files) {
      const arr = Array.from(files || []);
      const out = { images: [], errors: [] };
      if (!arr.length) return Promise.resolve(out);
      let chain = Promise.resolve();
      arr.forEach(file => {
        chain = chain.then(() => {
          const fd = new FormData();
          fd.append("files", file, file.name || "image");
          return fetch("/api/ide/wallpaper/upload", { method: "POST", body: fd, credentials: "same-origin" })
            .then(r => r.json().catch(() => ({})).then(d => {
              if (r.ok && d && d.ok) {
                (d.images || []).forEach(im => out.images.push(im));
                (d.errors || []).forEach(er => out.errors.push(er));
              } else {
                out.errors.push((file.name || "图片") + "：" + ((d && (d.error || (d.errors && d.errors[0]))) || "上传失败"));
              }
            }))
            .catch(err => { out.errors.push((file.name || "图片") + "：上传失败（" + ((err && err.message) || "网络错误") + "）"); });
        });
      });
      return chain.then(() => out);
    };
    // 删除已上传的本地背景图
    window.ideBgDelete = function (name) {
      return fetch("/api/ide/wallpaper/upload/" + encodeURIComponent(name), { method: "DELETE", credentials: "same-origin" })
        .then(r => r.json().catch(() => ({})).then(d => {
          if (!r.ok || !d || !d.ok) return Promise.reject(new Error((d && d.error) || "删除失败"));
          return d;
        }));
    };
    // 页面加载即应用已保存的背景（在 15_ applyIdeSettings 启动时也再次同步）
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", () => window.ideApplyBgSettings());
    } else {
      window.ideApplyBgSettings();
    }
  })();
