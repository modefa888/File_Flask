"""后台 WebHook 管理页 JS 回归测试。

项目前端没有 Node 测试框架，这里用 Node 的 vm 模块加载真实 JS 文件，
配一个最小 DOM/ADM 桩，验证历史 bug（新建时 h=null 解引用崩溃）不再复发，
以及「测试调用 / 创建测试 Hook」两个入口确实可用。
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

_JS = (Path(__file__).resolve().parents[1].parent /
       "app/templates/adm/js/25_入站WebHook.js")

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node 未安装")

_SCRIPT = r"""
const fs = require('fs'), vm = require('vm');
const code = fs.readFileSync(process.argv[1], 'utf8');
const acts = [{id:'cron',label:'触发定时任务'},{id:'reindex',label:'刷新文件索引'}];
function el() {
  const h = {_html:'', handlers:{},
    set innerHTML(v){this._html=v;}, get innerHTML(){return this._html;},
    querySelector(sel){return {addEventListener:(ev,fn)=>{h.handlers[sel]=fn;}};},
    querySelectorAll(){return [];}, addEventListener(ev,fn){h.handlers[ev]=fn;}};
  return h;
}
const calls = [], modals = [];
const ADM = {modules:[], esc:s=>String(s==null?'':s), badge:t=>t, loading:t=>t,
  api: async (u,o)=>{calls.push([u,o&&o.body]);
    if(u==='/api/hooks') return {hooks:[]};
    if(u==='/api/hooks/actions') return {actions:acts};
    if(u==='/api/hooks/test') return {ok:true,action:'reindex',result:'OK',test:true}; return {};},
  modal:o=>{modals.push(o);}, toast:()=>{}, confirm:async()=>true};
const sandbox = {ADM, console, JSON, Date, Promise, setTimeout};
vm.createContext(sandbox); vm.runInContext(code, sandbox, {filename:'25.js'});
(async()=>{
  const view = el();
  await ADM.modules[0].load(view);
  const out = {icon: ADM.modules[0].icon, demo: view._html.includes('whDemo')};
  // 历史 bug：_whEdit(null, ...) 直接读 h.action 抛 TypeError，弹窗打不开
  await view.handlers['#whNew']();
  out.newModal = modals.length > 0 && modals[modals.length-1].title.includes('新建');
  await view.handlers['#whDemo']();
  out.demoApi = calls.some(c => c[0]==='/api/hooks' && c[1] && c[1].action==='reindex');
  console.log(JSON.stringify(out));
})().catch(e=>{console.error(e.stack);process.exit(1);});
"""


def test_webhook_admin_js_regression():
    assert _JS.exists(), _JS
    p = subprocess.run(["node", "-e", _SCRIPT, str(_JS)],
                       capture_output=True, text=True, timeout=20)
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout.strip())
    assert out["icon"] == "bi-broadcast"
    assert out["demo"] is True, "空状态缺少「创建测试 Hook」入口"
    assert out["newModal"] is True, "点「新建 WebHook」没有打开弹窗（h=null 回归）"
    assert out["demoApi"] is True, "「创建测试 Hook」没有调用 reindex 新建接口"
