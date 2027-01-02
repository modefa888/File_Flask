/* ==================================================================
   TG Bot 机器人：多 Bot 管理 + 可视化拖动式节点流编排工作台
   · 侧栏：多 Bot 列表（类型 / 状态 / 搜索 / 启停 / 复制 / 删除）
   · 工作台：节点库拖拽 → 无限画布拖动连线 → 右侧属性配置 → 保存 / 推演 / 日志
   · 支持 6 种类型模板（命令 / 菜单键盘 / 关键词回复 / AI 对话 / 推送广播 / 空白流程）
   须放在 16_（关闭大 IIFE）之前，复用闭包内的 $ / esc / toast / panels / titles /
   tabs / findTab / activate / renderTabsAll / curGroup / currentWrap / edGroups / uiModal。
   ================================================================== */

if (typeof panels !== "undefined") panels.tgbot = "tgbotPanel";
if (typeof titles !== "undefined") titles.tgbot = "TG Bot 机器人";

const TGB_VIEW_PATH = "\u0000tgbot";
const TGB = {
  meta: { bot_types: [], nodes: [], variables: [] },
  bots: [],
  filter: "all",
  keyword: "",
  palKeyword: "",       // 节点库卡片搜索词
  catGroup: "",         // 全部功能卡片：主分组筛选（trigger / logic / action）
  catSub: "",           // 全部功能卡片：二级子分类筛选
  catKeyword: "",       // 全部功能卡片：搜索词
  catalogOpen: false,
  catalogPos: null,
  tplOpen: false,         // 全部模板大悬浮框是否打开
  tplPos: null,           // 全部模板大悬浮框位置
  tplCat: "",             // 全部模板：分类筛选（"" 全部 / base / test / 自定义分类 key）
  tplKeyword: "",         // 全部模板：搜索词
  currentId: "",
  draft: null,             // { id, name, bot_type, token, api_base, proxy, canvases:[{id,name,graph}], canvasId, graph, enabled }
  canvasByBot: {},         // bot_id -> 上次停留的画布 ID（切换 Bot / 保存后恢复）
  selectedId: "",
  selectedIds: [],         // 多选节点 ID 列表（Ctrl+A / 框选 / Ctrl+点击）
  selectedEdge: "",
  marquee: null,           // 画布框选状态
  selectMode: false,       // 框选模式：开启后空白处左键拖动框选节点（关闭时左键拖动平移画布）
  clipboard: null,         // 节点/连线剪贴板（可跨 Bot 画布粘贴）
  lastVerifyErr: "",       // 最近一次 Token 验证失败的完整中文错误
  scale: 1, panX: 0, panY: 0,
  bottomTab: "test",
  varsBot: "", varsRows: [], varsAdd: false, varsEdit: "", // 变量管理页状态
  customVars: [], customVarsBot: "", // 当前 Bot 自定义变量（供输入框 {{ 提示显示 {{vars.名称}}）
  varsMeta: null, varsPhQ: "", varsPhAll: false, varsPhOpen: {}, // 卡片模板占位符目录 / 搜索 / 展开状态
  testMode: "message",     // message / callback / webhook（由测试区下拉框切换）
  testExtra: {},           // 触发入口附加字段：media_type / member_names / type 等
  logs: [],
  msgDirection: "",      // 消息列表方向筛选："" 全部 / in 收到 / out 发出
  msgQuery: "",          // 消息列表关键词筛选
  msgUnread: 0,          // 「消息列表」未读数量（底部标签右上角徽标）
  dirty: false,
  cfgDirty: false,          // 连接设置是否有待自动保存的修改
  cfgSaveTimer: null,       // 自动保存防抖定时器
  cfgSaveBusy: false,       // 自动保存请求进行中
  cfgSavePending: false,    // 请求期间又有新修改，完成后继续保存
  linkFrom: null,          // { id, branch } 正在拉线
  tmpWire: null,
  dragNode: null,
  panStart: null,
  pointerDown: false,        // 鼠标是否正按下（避免在拖拽过程中重建 DOM 造成浏览器原生拖放锁死）
  pendingSideRefresh: false,
  undoStack: [],             // 画布编辑快照栈（撤销）
  redoStack: [],             // 重做快照栈
  undoBase: "",              // 当前已入栈的基线 JSON
  undoMergeKey: "",          // 连续同类编辑合并键（如同一输入框连续打字）
  undoMergeAt: 0,
  cSearchOpen: false,        // 画布搜索框是否展开
  cSearchKeyword: "",        // 画布搜索关键词
  cSearchResults: [],        // 画布搜索结果 [{ node, snippet }]
  cSearchIds: [],            // 画布搜索结果节点 ID（用于节点高亮）
  cSearchIdx: -1,            // 当前定位结果下标
  flow: { nodes: {}, edges: {}, timers: [] },  // 测试执行路径高亮 + 连线传输特效
  varHint: null,           // 输入框 {{ 模板变量自动提示状态
  nfActiveVar: "",         // 实时预览中当前点选高亮的模板变量名
  saveSqlOpen: false,      // 保存类节点表单里「绑定参数」是否展开
  botTables: [],           // 当前 Bot 独立库数据表（含自定义表列结构），保存节点选表用
  botTablesBot: "",        // botTables 对应的 Bot id
  nfReal: {},              // 实时效果内置变量真实值缓存：${botId}|${type}|${var} -> {available,value,hint,at}
  nfRealPending: {},       // 正在请求中的变量 key
  nfRealNow: {},           // 当前渲染节点可用的真实值：var -> string
  simOpen: true,           // 模拟 Telegram 聊天窗口是否显示
  simMsgs: [],             // 模拟聊天记录 { who:'user'|'bot'|'sys', text, time, kind, media, markup }
  simBusy: false,          // 模拟发送中（避免连点）
  simTimers: [],           // 模拟逐条回复的定时器
  aiChatOpen: false,       // AI 改画布对话侧板是否打开
  aiChatPerm: "full",      // AI 权限：full 全部权限(可改画布) / readonly 只读(仅问答建议，不改画布)
  aiChatMsgs: [],          // AI 对话记录 [{role:'user'|'assistant', content, imgs?, kind:''|'err'|'loading'}]
  aiChatSid: "",           // 当前 AI 会话 id（localStorage 按 Bot 持久化，见 tgbAiHist*）
  aiChatImgs: [],          // 待发送图片 [{src:dataURL, name}]
  aiChatBusy: false,       // AI 修改请求进行中
  simPlayers: [],          // 当前模拟窗口里的 Plyr 播放器实例（重绘前销毁）
};
const TGB_VAR_DESC = {
  text: "消息正文", chat_id: "聊天 ID", first_name: "用户昵称", username: "用户名",
  command: "命令", args: "命令参数", callback: "按钮回调数据",
  cb_key: "回调前缀（第一个分隔符前）", cb_arg: "回调动态参数",
  cb_p1: "回调第 1 段参数", cb_p2: "回调第 2 段参数", cb_p3: "回调第 3 段参数",
  cb_m1: "正则第 1 个捕获组", cb_m2: "正则第 2 个捕获组", cb_m3: "正则第 3 个捕获组",
  media_type: "媒体类型",
  file_id: "文件 ID", file_name: "文件名", caption: "媒体说明", member_names: "入群成员",
  message_id: "消息 ID", bot_name: "Bot 名称", update: "完整 Update JSON",
  http_response: "HTTP 请求返回", "vars.<名称>": "自定义变量",
};

function tgbEsc(s) { return esc(s == null ? "" : s).replace(/"/g, "&quot;"); }
function tgbTypeInfo(id) {
  return (TGB.meta.bot_types || []).find(function (t) { return t.id === id; }) ||
    { id: id || "flow", name: "自定义流程", icon: "bi-diagram-3", color: "#94a3b8" };
}
function tgbNodeSpec(type) {
  return (TGB.meta.nodes || []).find(function (n) { return n.type === type; }) ||
    { name: type, group: "action", icon: "bi-circle", color: "#94a3b8", fields: [] };
}
function tgbErr(raw, fallback) {
  if (typeof window.ideErrText === "function") return window.ideErrText(raw, fallback);
  const s = String(raw == null ? "" : (raw.message || raw.error || raw)).trim();
  return (/[\u4e00-\u9fa5]/.test(s) && !/Failed to fetch|Connection refused|HTTP \d/i.test(s)) ? s : (fallback || "操作失败，请稍后重试");
}
function tgbHttpErr(status) {
  if (typeof window.ideHttpErr === "function") return window.ideHttpErr(status, "服务请求失败，请稍后重试");
  return "服务请求失败，请稍后重试";
}
function tgbApi(path, body, method) {
  const opt = { credentials: "same-origin", cache: "no-store",
    headers: { "Content-Type": "application/json" } };
  if (method) opt.method = method;
  if (body !== undefined) opt.body = JSON.stringify(body);
  return fetch(path, opt).then(function (r) {
    return r.json().then(function (d) {
      if (!r.ok || (d && d.ok === false)) {
        const msg = (d && d.error) ? tgbErr(d.error, tgbHttpErr(r.status))
                                  : tgbHttpErr(r.status);
        return { ok: false, error: msg };
      }
      return d;
    }).catch(function () { return { ok: false, error: tgbHttpErr(r.status) }; });
  }).catch(function (e) {
    return { ok: false, error: tgbErr(e, "无法连接到服务，请检查网络或确认服务已启动后重试") };
  });
}
function tgbTime(ts) {
  const d = new Date(Number(ts || 0) * 1000);
  if (isNaN(d.getTime())) return "--:--:--";
  return d.toLocaleTimeString("zh-CN", { hour12: false });
}

/* ---------------- 数据加载 ---------------- */
/* 前端兜底：后端未重启时 meta 仍是旧卡片目录，这里补齐「群设置」卡片 / 群管理类型，
   保证硬刷新即可在卡片库看到新卡片、在新建 Bot 里可选群管理机器人（重启后端后以服务端为准）。 */
function tgbLotteryFallbackFields() {
  const W_CAMP = [{flow: ["发起抽奖"]}];
  const W_BTN = [{flow: ["发起抽奖"], join_mode: ["点击按钮参与", "按钮+关键词"]}];
  const W_KW = [{flow: ["发起抽奖"], join_mode: ["发送关键词参与", "按钮+关键词"]}];
  const W_MSG = [{flow: ["发起抽奖"], join_mode: ["群消息计数参与"]}];
  const W_CNT = [{flow: ["发起抽奖"], draw_trigger: ["满足人数开奖", "时间或人数先到"]}];
  const W_TIME = [{flow: ["发起抽奖"], draw_trigger: ["指定时间开奖", "时间或人数先到"]}];
  return [
    {key: "flow", label: "抽奖模式", type: "select", options: ["即时开奖", "发起抽奖"], value: "即时开奖"},
    {key: "title", label: "活动标题", type: "text", value: "🎉 抽奖结果",
     placeholder: "发起抽奖时作为活动公告标题展示给群成员"},
    {key: "desc", label: "活动说明 / 奖品", type: "textarea", rows: 2,
     placeholder: "如：一等奖 1 名 · 奖励 100 元红包；支持 {{变量}}", when: W_CAMP},
    {key: "join_mode", label: "参与方式", type: "select",
     options: ["点击按钮参与", "发送关键词参与", "按钮+关键词", "群消息计数参与", "按名单参与"],
     value: "点击按钮参与", when: W_CAMP},
    {key: "keyword", label: "参与关键词（多个用逗号/换行）", type: "text", value: "我要抽奖",
     placeholder: "全员发送关键词即报名，多个关键词用逗号分隔", when: W_KW},
    {key: "keyword_match", label: "关键词匹配方式", type: "select",
     options: ["包含", "精确", "开头", "正则"], value: "包含", when: W_KW},
    {key: "min_messages", label: "群消息数量门槛（条）", type: "number", value: "10",
     placeholder: "用户在本群发满该条数自动获得参与资格", when: W_MSG},
    {key: "join_btn", label: "参与按钮文字", type: "text", value: "🎉 我要参与", when: W_BTN},
    {key: "draw_trigger", label: "开奖条件", type: "select",
     options: ["满足人数开奖", "指定时间开奖", "时间或人数先到", "手动开奖"],
     value: "满足人数开奖", when: W_CAMP},
    {key: "target_count", label: "开奖参与人数", type: "number", value: "10",
     placeholder: "报名人数达到该值自动开奖", when: W_CNT},
    {key: "draw_time", label: "开奖时间", type: "text", value: "+30分钟",
     placeholder: "支持 +30分钟 / 2小时 / 2026-12-31 20:00 / 20:00", when: W_TIME},
    {key: "draw_btn", label: "开奖按钮文字", type: "text", value: "🏁 立即开奖", when: W_CAMP},
    {key: "admin_only_draw", label: "仅管理员可点开奖按钮", type: "select",
     options: ["是", "否"], value: "是", when: W_CAMP},
    {key: "allow_rejoin", label: "允许重复报名", type: "select",
     options: ["否", "是"], value: "否", when: W_CAMP},
    {key: "session_tag", label: "活动标识（同群多活动）", type: "text", value: "",
     placeholder: "可选，留空为默认活动；不同标识可在同群并行多个抽奖", when: W_CAMP},
    {key: "mode", label: "抽奖算法（发起抽奖从报名者中抽取，随机数字仅即时开奖可用）", type: "select",
     options: ["随机抽取", "可重复抽取", "权重抽取", "顺序轮流", "全员中奖", "随机数字"], value: "随机抽取"},
    {key: "prizes", label: "奖项设置（每行：奖项,价值,数量）", type: "textarea", rows: 3,
     value: "一等奖,100元,1",
     placeholder: "每行一个奖项，如：\n一等奖,100元,1\n二等奖,50元,2\n三等奖,20元,3", when: W_CAMP},
    {key: "count", label: "中奖人数 / 个数", type: "number", value: "1"},
    {key: "range", label: "数字范围（随机数字算法）", type: "text", value: "1-100",
     placeholder: "如 1-100 或 1~100", when: [{mode: ["随机数字"]}]},
    {key: "shuffle", label: "打乱中奖顺序", type: "select", options: ["否", "是"], value: "否"},
    {key: "template", label: "消息模板", type: "textarea", rows: 4, value: "",
     placeholder: "留空 = 默认版式。即时开奖占位符：{{title}} {{mode}} {{total}} {{count}} {{winners}}（顿号分隔）{{list}}（每行一位）{{range}} {{error}}；发起抽奖占位符：{{title}} {{desc}} {{join}} {{draw}} {{prizes}}（每行一个奖项）{{total}} {{winners}} {{list}} {{count}} {{reason}}；也支持 {{vars.xxx}}"},
    {key: "parse_mode", label: "消息格式", type: "select",
     options: ["", "HTML", "Markdown", "MarkdownV2"], value: ""},
    {key: "save_as", label: "结果存入变量名", type: "text", value: "lottery",
     placeholder: "下游可用 {{vars.lottery}} / {{vars.lottery.winner}} 读取"}
  ];
}
function tgbPatchMetaFallback(d) {
  if (!d || !d.ok) return;
  const nodes = d.nodes || (d.nodes = []);
  if (!nodes.some(function (x) { return x.type === "action.group_settings"; })) {
    nodes.push({type: "action.group_settings", name: "群设置", group: "action",
      icon: "bi-gear-wide-connected", color: "#f59e0b",
      desc: "修改群名称 / 群简介、生成邀请链接、默认发言权限预设（正常 / 仅文字 / 全员禁言）、设置管理员头衔、查看管理员列表",
      fields: [
        {key: "action", label: "操作", type: "select",
         options: ["修改群名称", "修改群简介", "生成邀请链接", "全员禁言", "解除全员禁言",
                   "允许正常发言", "仅允许文字", "设置管理员头衔", "管理员列表",
                   "查看当前权限", "同步群设置"], value: "修改群名称"},
        {key: "chat_id", label: "群 ID", type: "text", placeholder: "留空 = 当前聊天"},
        {key: "value", label: "名称 / 简介 / 头衔", type: "text", placeholder: "支持 {{变量}}"},
        {key: "user_id", label: "目标管理员 ID", type: "text", placeholder: "设置头衔时填写"},
        {key: "admin_ids", label: "允许操作的管理员 ID", type: "text", placeholder: "可选，逗号分隔"},
        {key: "save_as", label: "结果存入变量名", type: "text", value: "group_settings"}
      ]});
  }
  if (!nodes.some(function (x) { return x.type === "action.group_members"; })) {
    nodes.push({type: "action.group_members", name: "群成员列表", group: "action",
      icon: "bi-people", color: "#f59e0b",
      desc: "读取群已知成员（群消息记录 + 群主 / 管理员表），支持昵称 / 用户名 / ID 搜索、身份筛选与人数限制，结果可存入变量或直接回复",
      fields: [
        {key: "chat_id", label: "群 / 频道 ID", type: "text", placeholder: "留空 = 当前聊天"},
        {key: "q", label: "搜索关键词", type: "text", placeholder: "昵称 / 用户名 / 用户 ID，留空 = 全部"},
        {key: "role", label: "身份筛选", type: "select",
         options: ["全部", "群主", "管理员", "机器人", "普通用户"], value: "全部"},
        {key: "limit", label: "显示人数（最多 200）", type: "number", value: "50"},
        {key: "reply", label: "直接回复列表", type: "select", options: ["是", "否"], value: "是"},
        {key: "admin_ids", label: "允许操作的管理员 ID", type: "text", placeholder: "可选，逗号分隔"},
        {key: "save_as", label: "结果存入变量名", type: "text", value: "group_members"}
      ]});
  }
  if (!nodes.some(function (x) { return x.type === "action.chat_picker"; })) {
    nodes.push({type: "action.chat_picker", name: "已加入群组列表", group: "action",
      icon: "bi-list-ul", color: "#f59e0b",
      desc: "列出机器人被用户拉入的群组 / 频道并生成选择按钮（仅能操作这些群 / 频道）；点击按钮回调为「前缀:chat_id」，后续节点可用 {{cb_p1}} 作为目标群 ID",
      fields: [
        {key: "prefix", label: "按钮回调前缀", type: "text", value: "gm_sel",
         placeholder: "点击后回调数据为 前缀:chat_id，如 gm_sel:-1001234567890"},
        {key: "title", label: "面板标题", type: "text", value: "🤖 机器人已加入的群组 / 频道"},
        {key: "mode", label: "列表范围", type: "select", options: ["我拉入的", "全部已加入"], value: "我拉入的"},
        {key: "template", label: "消息模板", type: "textarea", rows: 4,
         placeholder: "占位符：{{title}} 面板标题、{{total}} 群组 / 频道数、{{list}} 每行一个群组 / 频道、{{tip}} 底部提示；也支持 {{vars.xxx}}",
         value: "{{title}}\n\n{{list}}\n\n{{tip}}"},
        {key: "parse_mode", label: "消息格式", type: "select",
         options: ["", "HTML", "Markdown", "MarkdownV2"], value: ""},
        {key: "save_as", label: "列表存入变量名", type: "text", value: "bot_chats"}
      ]});
  }
  if (!nodes.some(function (x) { return x.type === "action.input"; })) {
    nodes.push({type: "action.input", name: "等待用户输入", group: "action",
      icon: "bi-keyboard", color: "#38bdf8",
      desc: "发送提示语并等待用户下一条文本消息，把动态输入存入变量后从后续节点继续执行（/cancel 或点取消按钮放弃）",
      fields: [
        {key: "prompt", label: "提示语", type: "textarea", rows: 2,
         value: "请输入内容：", placeholder: "支持 {{变量}}，如：请输入要修改的群名称"},
        {key: "save_as", label: "输入存入变量名", type: "text", value: "user_input"},
        {key: "cancel_text", label: "取消提示", type: "text", value: "发送 /cancel 或点击取消按钮放弃"},
        {key: "placeholder", label: "输入框占位提示", type: "text", value: "",
         placeholder: "可选，例如：请输入数字 ID；留空则按提示语输入"}
      ]});
  }
  const lotSpec = {type: "action.lottery", name: "抽奖", group: "action",
    icon: "bi-gift", color: "#ec4899",
    desc: "发起抽奖（按钮 / 关键词 / 群消息数报名，定时或满人数开奖）或即时抽取名单；支持 {{变量}} 与结果写入变量",
    fields: tgbLotteryFallbackFields()};
  const lotIdx = nodes.findIndex(function (x) { return x.type === "action.lottery"; });
  if (lotIdx >= 0) nodes[lotIdx] = lotSpec; else nodes.push(lotSpec);
  const setupSpec = {type: "action.lottery_setup", name: "抽奖设置", group: "action",
    icon: "bi-sliders2", color: "#db2777",
    desc: "在 Telegram 聊天里用按钮/对话自定义设置抽奖条件（参与方式、开奖条件、名额、标题等）并一键发起，建议接在 /抽奖 命令后",
    fields: [
      {key: "title", label: "默认活动标题", type: "text", value: "🎉 群抽奖活动",
       placeholder: "进入设置时的默认标题，用户可在 TG 里改"},
      {key: "desc", label: "默认活动说明 / 奖品", type: "textarea", rows: 2,
       placeholder: "如：一等奖 100 元红包；支持 {{变量}}"},
      {key: "join_mode", label: "默认参与方式", type: "select",
       options: ["点击按钮参与", "发送关键词参与", "按钮+关键词", "群消息计数参与", "按名单参与"],
       value: "点击按钮参与"},
      {key: "keyword", label: "默认参与关键词", type: "text", value: "我要抽奖"},
      {key: "min_messages", label: "默认发言门槛（条）", type: "number", value: "10"},
      {key: "draw_trigger", label: "默认开奖条件", type: "select",
       options: ["满足人数开奖", "指定时间开奖", "时间或人数先到", "手动开奖"],
       value: "满足人数开奖"},
      {key: "target_count", label: "默认开奖人数", type: "number", value: "10"},
      {key: "draw_time", label: "默认开奖时间", type: "text", value: "+30分钟",
       placeholder: "支持 +30分钟 / 2小时 / 2026-12-31 20:00 / 20:00"},
      {key: "count", label: "默认中奖名额", type: "number", value: "1"},
      {key: "prizes", label: "默认奖项设置（每行：奖项,价值,数量）", type: "textarea", rows: 3,
       value: "一等奖,100元,1",
       placeholder: "每行一个奖项，如：\n一等奖,100元,1\n二等奖,50元,2\n三等奖,20元,3"},
      {key: "admin_only_draw", label: "仅管理员可点开奖按钮", type: "select",
       options: ["是", "否"], value: "是"},
      {key: "admin_only_setup", label: "仅管理员可设置抽奖", type: "select",
       options: ["是", "否"], value: "是",
       placeholder: "设为「是」时普通用户点设置/输入参数会被拦截"},
      {key: "allow_rejoin", label: "允许重复报名", type: "select",
       options: ["否", "是"], value: "否"},
      {key: "save_as", label: "结果存入变量名", type: "text", value: "lottery"}
    ]};
  const setupIdx = nodes.findIndex(function (x) { return x.type === "action.lottery_setup"; });
  if (setupIdx >= 0) nodes[setupIdx] = setupSpec; else nodes.push(setupSpec);
  const types = d.bot_types || (d.bot_types = []);
  if (!types.some(function (x) { return x.id === "group"; })) {
    types.push({id: "group", name: "群管理机器人", icon: "bi-shield-lock", color: "#fb923c",
      desc: "私聊从机器人被拉入的群/频道里选择目标，群内 /group 管理当前群；含公告、话题、邀请链接、批量删除、成员管理与入群欢迎/审批"});
  }
}
function tgbLoadMeta() {
  return tgbApi("/api/tgbot/meta").then(function (d) {
    if (d && d.ok) {
      tgbPatchMetaFallback(d);
      TGB.meta = d;
      tgbBadge(d.workers);
      // 会话恢复可能抢在 meta 返回前就打开了工作台，这里补画节点库与类型下拉
      if ($("tgbPalette")) { tgbRenderPalette(); tgbRenderCanvasOptions(); }
    }
    return d;
  });
}
function tgbLoadBots(silent, opts) {
  const statusOnly = !!(opts && opts.statusOnly);
  return tgbApi("/api/tgbot/bots").then(function (d) {
    if (!d || !d.ok) { if (!silent) toast(tgbErr(d && d.error, "加载 Bot 列表失败"), "err"); return d; }
    TGB.bots = d.bots || [];
    tgbBadge(d.workers);
    if (statusOnly) tgbPatchSideStatus();
    else tgbRenderSide();
    if (!statusOnly) tgbSyncSelect();
    tgbSyncTopToggle();
    return d;
  });
}
/* 右上角「启用 / 已启用 / 连接异常」按钮：始终以服务端最新状态为准 */
function tgbSyncTopToggle() {
  const btn = $("tgbToggle"), d = TGB.draft;
  if (!btn || !d) return;
  const bot = d.id ? tgbBotById(d.id) : null;
  // enabled 为服务端即时生效字段，即使存在未保存草稿也以列表最新值为准，避免异步竞态滞后
  if (bot && !!bot.enabled !== !!d.enabled) d.enabled = !!bot.enabled;
  const on = !!d.enabled;
  const bad = on && bot && bot.last_error;
  btn.classList.toggle("on", on && !bad);
  btn.classList.toggle("err", !!bad);
  btn.innerHTML = '<i class="bi bi-power"></i> ' + (bad ? "连接异常" : on ? "已启用" : "启用");
  btn.title = bad ? ("后台轮询异常：" + bot.last_error + "，点击停用") :
    on ? "后台轮询运行中，点击停用" : "点击启用后台轮询";
}
/* 定时刷新状态：只改文本与 class，不重建侧栏 DOM，避免打断点击/拖动 */
function tgbPatchSideStatus() {
  const box = $("tgbBotList");
  if (!box || TGB.pointerDown) return;
  const byId = {};
  TGB.bots.forEach(function (b) { byId[b.id] = b; });
  Array.prototype.forEach.call(box.querySelectorAll(".tgb-card"), function (card) {
    const b = byId[card.dataset.id];
    if (!b) return;
    const sub = card.querySelector(".tgb-card-sub");
    if (sub) {
      const dot = sub.querySelector(".tgb-dot");
      const stateEl = sub.children[1];
      if (dot) dot.className = "tgb-dot " + (b.enabled ? (b.last_error ? "err" : "on") : "");
      if (stateEl) stateEl.textContent = b.enabled ? (b.last_error ? "连接异常" : "运行中") : "已停用";
    }
    const op = card.querySelector('[data-op="toggle"]');
    if (op) {
      op.classList.toggle("on", !!b.enabled);
      op.textContent = b.enabled ? "停用" : "启用";
      op.title = b.enabled ? "停用轮询" : "启用轮询";
    }
  });
}
function tgbBadge(workers) {
  const badge = $("actTgBotBadge");
  if (!badge) return;
  const n = TGB.bots.filter(function (b) { return b.enabled; }).length;
  badge.textContent = String(n);
  badge.style.display = n ? "" : "none";
  badge.title = n + " 个 Bot 正在后台轮询";
}
function tgbBotById(id) {
  return (TGB.bots || []).find(function (b) { return b.id === id; }) || null;
}

/* ---------------- 侧栏渲染 ---------------- */
function tgbRenderSide() {
  const box = $("tgbBotList");
  if (!box) return;
  // 复制/启停等异步返回后若用户正按住鼠标拖动，先不 innerHTML 重建侧栏，
  // 否则会销毁 mousedown 的目标节点，导致 mouseup 丢失、浏览器进入拖放锁定（页面“卡住”）。
  if (TGB.pointerDown) { TGB.pendingSideRefresh = true; return; }
  if (typeof window.hideIdeTip === "function") window.hideIdeTip();
  const kw = (TGB.keyword || "").toLowerCase();
  const list = TGB.bots.filter(function (b) {
    if (TGB.filter === "on" && !b.enabled) return false;
    if (TGB.filter === "off" && b.enabled) return false;
    if (kw && (String(b.name || "").toLowerCase().indexOf(kw) < 0 &&
        String(b.bot_type || "").toLowerCase().indexOf(kw) < 0)) return false;
    return true;
  });
  const cnt = $("tgbCount");
  if (cnt) cnt.textContent = list.length + " / " + TGB.bots.length;
  if (!list.length) {
    box.innerHTML = '<div class="tgb-empty"><i class="bi bi-telegram"></i>' +
      (TGB.bots.length ? "没有符合条件的 Bot" : "还没有 Bot<br>点击上方「新建 Bot」选择类型，即可拖动节点创建") +
      "</div>";
    return;
  }
  box.innerHTML = list.map(function (b) {
    const t = tgbTypeInfo(b.bot_type);
    const dot = b.enabled ? (b.last_error ? "err" : "on") : "";
    const state = b.enabled ? (b.last_error ? "连接异常" : "运行中") : "已停用";
    return '<div class="tgb-card' + (TGB.currentId === b.id ? " active" : "") +
      '" data-id="' + tgbEsc(b.id) + '" style="--tgb-color:' + tgbEsc(t.color) + '">' +
      '<div class="tgb-card-hd"><span class="tgb-card-ic"><i class="bi ' + tgbEsc(t.icon) + '"></i></span>' +
      '<span class="tgb-card-nm">' + tgbEsc(b.name) + "</span></div>" +
      '<div class="tgb-card-sub"><span class="tgb-dot ' + dot + '"></span>' +
      "<span>" + state + "</span><span>·</span><span>" + tgbEsc(t.name) + "</span>" +
      '<span style="margin-left:auto">' + (b.msg_count || 0) + ' 条消息</span></div>' +
      '<div class="tgb-card-ops">' +
      '<button data-op="open" title="在编排工作台打开">编排</button>' +
      '<button data-op="admin" title="打开根据当前 Bot 功能动态生成的后台管理网页">后台</button>' +
      '<button data-op="toggle" class="' + (b.enabled ? "on" : "") + '" title="' +
        (b.enabled ? "停用轮询" : "启用轮询") + '">' + (b.enabled ? "停用" : "启用") + "</button>" +
      '<button data-op="copy" title="复制 Bot">复制</button>' +
      '<button data-op="export" title="导出 Bot（JSON / Python 独立运行包）">导出</button>' +
      '<button data-op="del" class="danger" title="删除 Bot">删除</button>' +
      "</div></div>";
  }).join("");
}

/* ---------------- 新建 Bot 类型选择向导 ---------------- */
function tgbWizard() {
  const ov = $("modalOverlay");
  if (!ov) return;
  const types = TGB.meta.bot_types || [];
  const baseTypes = types.filter(function (t) { return t.group !== "test"; });
  const testTypes = types.filter(function (t) { return t.group === "test"; });
  let sel = (baseTypes[0] || types[0] || {}).id || "flow";
  let aiDraft = null;           // AI 生成后的草稿（name / bot_type / graph / summary）
  let aiBusy = false;
  let aiCreating = false;       // 正在创建 Bot（AI 生成后自动创建），防重复提交
  let aiAutoTimer = 0;          // AI 生成成功后自动创建并进入画布的定时器
  const clearAiAuto = function () { if (aiAutoTimer) { clearTimeout(aiAutoTimer); aiAutoTimer = 0; } };
  const cardsOf = function (arr) {
    return arr.map(function (t) {
      return '<div class="tgb-wiz-card' + (t.id === sel ? " sel" : "") + '" data-t="' + tgbEsc(t.id) +
        '" style="--tgb-color:' + tgbEsc(t.color) + '">' +
        '<div class="tgb-wiz-card-hd"><i class="bi ' + tgbEsc(t.icon) + '"></i><span>' + tgbEsc(t.name) + "</span></div>" +
        "<p>" + tgbEsc(t.desc) + "</p></div>";
    }).join("");
  };
  const sectionOf = function (title, note, arr) {
    return arr.length ? '<div class="tgb-wiz-sec"><div class="tgb-wiz-sec-t">' + title +
      "<small>" + note + "</small></div>" +
      '<div class="tgb-wiz-grid">' + cardsOf(arr) + "</div></div>" : "";
  };
  const aiExamples = [
    "点餐菜单机器人：/start 欢迎语+菜单按钮，点「奶茶」「咖啡」回复价格，/help 查看说明",
    "入群欢迎+关键词自动回复：新人入群发欢迎语，群消息包含「群规」时自动回复规则",
    "抽奖机器人：/draw 发起抽奖，按钮参与，满 5 人自动开奖并公布中奖名单",
  ];
  const defName = ((baseTypes[0] || types[0]) && (baseTypes[0] || types[0]).name) || "我的 Bot";
  ov.innerHTML = '<div class="ide-modal tgb-wizard tgb-wiz-mode-ai">' +
    '<div class="m-title"><i class="bi bi-telegram"></i><span>新建 TG Bot</span>' +
      '<div class="tgb-wiz-steps">' +
        '<button type="button" class="tgb-wiz-step on" data-s="1"><b>1</b>AI 描述创建</button>' +
        '<i class="bi bi-chevron-right tgb-wiz-sep"></i>' +
        '<button type="button" class="tgb-wiz-step" data-s="2"><b>2</b>手动选择模板</button>' +
      "</div>" +
    "</div>" +
    '<div class="m-body">' +
    '<div class="tgb-wiz-pane" id="tgbWizPaneAi">' +
      '<div class="tgb-wiz-ai">' +
        '<div class="tgb-wiz-ai-hd"><i class="bi bi-stars"></i>AI 一句话生成机器人' +
          '<span>描述功能，AI 自动设计画布节点与连线并直接创建</span></div>' +
        '<textarea id="tgbWizAiDesc" rows="5" placeholder="例如：做一个点餐机器人，/menu 打开菜单，按钮选择奶茶 / 咖啡并回复价格，/help 查看说明"></textarea>' +
        '<div class="tgb-wiz-ai-row">' +
          '<span class="tgb-wiz-ai-exs"><span class="tgb-wiz-ai-exs-t">试试：</span>' + aiExamples.map(function (ex, i) {
            return '<button type="button" class="tgb-wiz-ai-ex" data-i="' + i + '" title="' + tgbEsc(ex) + '">' +
              ["点餐菜单", "入群欢迎", "抽奖"][i] + "</button>";
          }).join("") + "</span>" +
        "</div>" +
        '<div class="tgb-wiz-ai-tip" id="tgbWizAiTip">填写描述后点右下角「AI 生成并创建」，成功后自动进入画布编排</div>' +
        '<div class="tgb-wiz-ai-res" id="tgbWizAiRes" style="display:none"></div>' +
      "</div>" +
      '<div class="tgb-wiz-ai-or"><span>想自己动手搭？</span>' +
        '<button type="button" class="tgb-wiz-ai-manual" id="tgbWizManual">' +
          '<i class="bi bi-grid"></i> 手动选择模板创建</button>' +
      "</div>" +
    "</div>" +
    '<div class="tgb-wiz-pane" id="tgbWizPaneTpl" style="display:none">' +
    '<div class="tgb-wiz-groups">' +
    sectionOf("基础机器人类型", "按用途预置的常用模板", baseTypes) +
    sectionOf("测试机器人", "按全部功能卡片编排，创建后即可推演各类节点", testTypes) +
    "</div>" +
    '<div class="tgb-wiz-fields">' +
    "<label>Bot 名称</label><input id=\"tgbWizName\" value=\"" + tgbEsc(defName) +
      '" placeholder="例如：我的通知机器人">' +
    "<label>Bot Token（可留空，创建后在工作台填写）</label>" +
    '<input id="tgbWizToken" placeholder="123456:AABBcc... 从 @BotFather 获取">' +
    "</div></div></div>" +
    '<div class="m-foot"><button class="m-cancel" id="tgbWizCancel">取消</button>' +
    '<span class="tgb-wiz-foot-sp"></span>' +
    '<button class="tgb-btn tgb-wiz-ai-gen" id="tgbWizAiGen"><i class="bi bi-magic"></i> AI 生成并创建</button>' +
    '<button class="tgb-btn tgb-wiz-back" id="tgbWizBack" style="display:none">' +
      '<i class="bi bi-arrow-left"></i> 上一步</button>' +
    '<button class="m-ok" id="tgbWizOk" style="display:none">创建并进入编排</button></div></div>';
  ov.classList.add("show");
  const openedAt = Date.now();
  const close = function () { clearAiAuto(); ov.classList.remove("show"); ov.innerHTML = ""; tgbClickThroughGuard(350); };
  const clearAiDraft = function () {
    if (!aiDraft && !aiBusy) return;
    clearAiAuto();
    aiDraft = null;
    const resBox = $("tgbWizAiRes");
    if (resBox) { resBox.style.display = "none"; resBox.innerHTML = ""; resBox.className = "tgb-wiz-ai-res"; }
    const ok = $("tgbWizOk");
    if (ok) ok.textContent = "创建并进入编排";
    const genBtn = $("tgbWizAiGen");
    if (genBtn && !aiBusy) genBtn.innerHTML = '<i class="bi bi-magic"></i> AI 生成并创建';
    const tip = $("tgbWizAiTip");
    if (tip) tip.textContent = "使用系统 AI，需先在「设置 → AI 助手」配置接口";
  };
  // 分步：第 1 步 AI 描述创建；第 2 步手动选择模板（两者互斥，AI 创建无需选模板）
  let step = 1;
  const paneAi = $("tgbWizPaneAi");
  const paneTpl = $("tgbWizPaneTpl");
  const showStep = function (n) {
    if (aiCreating) return;
    step = n === 2 ? 2 : 1;
    const isTpl = step === 2;
    // AI 步骤用紧凑弹窗且隐藏「手动选择模板」步骤条；模板步骤才展开宽版
    const wizRoot = ov.querySelector(".tgb-wizard");
    if (wizRoot) {
      wizRoot.classList.toggle("tgb-wiz-mode-ai", !isTpl);
      wizRoot.classList.toggle("tgb-wiz-mode-tpl", isTpl);
    }
    if (paneAi) paneAi.style.display = isTpl ? "none" : "";
    if (paneTpl) paneTpl.style.display = isTpl ? "" : "none";
    const ok = $("tgbWizOk");
    if (ok) ok.style.display = isTpl ? "" : "none";
    const back = $("tgbWizBack");
    if (back) back.style.display = isTpl ? "" : "none";
    ov.querySelectorAll(".tgb-wiz-step").forEach(function (el) {
      const s = Number(el.dataset.s);
      el.classList.toggle("on", s === step);
      el.classList.toggle("done", s < step);
    });
    const body = ov.querySelector(".tgb-wizard .m-body");
    if (body) body.scrollTop = 0;
    if (isTpl) {
      const nm = $("tgbWizName");
      if (nm) setTimeout(function () { nm.focus(); nm.select(); }, 0);
    } else {
      const ta = $("tgbWizAiDesc");
      if (ta) setTimeout(function () { ta.focus(); }, 0);
    }
  };
  const toManual = function () {
    if (aiBusy || aiCreating) { toast("AI 正在生成/创建画布，请稍候…", "ok"); return; }
    clearAiDraft();
    showStep(2);
  };
  const toAiStep = function () {
    if (aiBusy || aiCreating) { toast("AI 正在生成/创建画布，请稍候…", "ok"); return; }
    showStep(1);
  };
  ov.querySelectorAll(".tgb-wiz-card").forEach(function (c) {
    c.onclick = function () {
      if (aiBusy || aiCreating) { toast("AI 正在生成/创建画布，请稍候…", "ok"); return; }
      clearAiDraft();
      ov.querySelectorAll(".tgb-wiz-card").forEach(function (x) { x.classList.remove("sel"); });
      c.classList.add("sel");
      sel = c.dataset.t;
      const info = tgbTypeInfo(sel);
      const nm = $("tgbWizName");
      if (nm) nm.value = sel.indexOf("test_") === 0 ? info.name : ("我的" + info.name);
    };
  });
  // AI 一句话生成：示例 chips 回填描述
  ov.querySelectorAll(".tgb-wiz-ai-ex").forEach(function (b) {
    b.onclick = function () {
      const ta = $("tgbWizAiDesc");
      if (!ta) return;
      ta.value = aiExamples[Number(b.dataset.i) || 0];
      ta.focus();
    };
  });
  // 创建 Bot（手动点「创建并进入编排」或 AI 生成成功后自动触发）
  const doCreate = function (auto) {
    if (aiCreating) return;
    clearAiAuto();
    const nameEl = $("tgbWizName");
    const name = ((nameEl && nameEl.value) || "").trim();
    const resBox = $("tgbWizAiRes");
    if (!name) {
      if (auto && resBox) {
        resBox.style.display = "block";
        resBox.className = "tgb-wiz-ai-res err";
        resBox.innerHTML = '<i class="bi bi-exclamation-triangle"></i> 自动创建失败：Bot 名称不能为空，请填写后点「创建并进入编排」';
      }
      toast("请填写 Bot 名称", "err");
      if (nameEl) nameEl.focus();
      return;
    }
    const token = (($("tgbWizToken") || {}).value || "").trim();
    const useAi = !!(aiDraft && aiDraft.graph && (aiDraft.graph.nodes || []).length);
    const payload = { name: name, bot_type: useAi ? (aiDraft.bot_type || sel) : sel, token: token };
    const aiNodes = useAi ? (aiDraft.node_count || (aiDraft.graph.nodes || []).length) : 0;
    if (useAi) {
      payload.description = aiDraft.description || "";
      payload.graph = aiDraft.graph;
    }
    aiCreating = true;
    const ok = $("tgbWizOk");
    if (ok) {
      ok.disabled = true;
      ok.innerHTML = '<span class="tgb-wiz-spin"></span> 正在创建并进入画布…';
    }
    tgbApi("/api/tgbot/bots", payload, "POST").then(function (d) {
      aiCreating = false;
      if (!d || !d.ok) {
        if (ok) {
          ok.disabled = false;
          ok.textContent = useAi ? "创建并进入编排（AI 画布）" : "创建并进入编排";
        }
        const msg = tgbErr((d && d.error) || "", "创建失败，请稍后重试");
        if (useAi && resBox) {
          resBox.style.display = "block";
          resBox.className = "tgb-wiz-ai-res err";
          resBox.innerHTML = '<i class="bi bi-exclamation-triangle"></i> ' +
            (auto ? "自动创建失败：" : "创建失败：") + tgbEsc(msg) + "，可点下方按钮重试";
        }
        toast(msg, "err");
        return;
      }
      close();
      toast(useAi ? ("已创建「" + name + "」并载入 AI 生成的画布（" + aiNodes + " 个节点）")
                  : ("已创建「" + name + "」并生成类型模板"), "ok");
      tgbLoadBots(true).then(function () { tgbOpenWorkbench(d.bot.id); });
    });
  };
  // AI 生成画布
  const aiWrap = ov.querySelector(".tgb-wiz-ai");
  const aiSetState = function (cls) {
    if (!aiWrap) return;
    aiWrap.classList.remove("is-ai-loading", "is-ai-done", "is-ai-err");
    if (cls) aiWrap.classList.add(cls);
  };
  const aiGen = function () {
    if (aiBusy || aiCreating) return;
    const descEl = $("tgbWizAiDesc");
    const desc = descEl ? String(descEl.value || "").trim() : "";
    if (!desc) { toast("请先描述你想要的机器人功能", "err"); if (descEl) descEl.focus(); return; }
    const genBtn = $("tgbWizAiGen");
    const tip = $("tgbWizAiTip");
    const resBox = $("tgbWizAiRes");
    clearAiAuto();
    aiBusy = true;
    aiSetState("is-ai-loading");
    if (genBtn) { genBtn.disabled = true; genBtn.innerHTML = '<span class="tgb-wiz-spin"></span> AI 正在设计画布…'; }
    if (tip) tip.textContent = "正在调用系统 AI，通常需要 10~60 秒，请稍候…";
    if (resBox) {
      resBox.style.display = "block";
      resBox.className = "tgb-wiz-ai-res loading";
      resBox.innerHTML = '<span class="tgb-wiz-spin"></span> 正在生成节点与连线' +
        '<span class="tgb-wiz-dots"><i></i><i></i><i></i></span>';
    }
    const nameNow = ($("tgbWizName") && $("tgbWizName").value || "").trim();
    fetch("/api/tgbot/ai_generate", {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ desc: desc, name: nameNow })
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        return { status: r.status, d: d || {} };
      });
    }).then(function (out) {
      aiBusy = false;
      if (genBtn) { genBtn.disabled = false; genBtn.innerHTML = '<i class="bi bi-magic"></i> AI 生成并创建（重新生成）'; }
      const d = out.d || {};
      if (out.status >= 400 || d.ok === false || !d.draft) {
        aiSetState("is-ai-err");
        let msg = d.error || ("AI 生成失败（HTTP " + out.status + "）");
        if (d.disabled) msg += "；可在「设置 → 系统 AI」重新开启该模块";
        else if (d.need_config) msg += "；请先到「设置 → AI 助手」添加接口";
        if (resBox) {
          resBox.style.display = "block";
          resBox.className = "tgb-wiz-ai-res err";
          resBox.innerHTML = '<i class="bi bi-exclamation-triangle"></i> ' + tgbEsc(msg);
        }
        if (tip) tip.textContent = "生成失败：可调整描述后重试，或在设置里检查 AI 接口";
        return;
      }
      const dr = d.draft || {};
      aiDraft = dr;
      const nm = $("tgbWizName");
      if (nm && dr.name) nm.value = dr.name;
      if (dr.bot_type) {
        const card = ov.querySelector('.tgb-wiz-card[data-t="' + dr.bot_type + '"]');
        if (card) {
          ov.querySelectorAll(".tgb-wiz-card").forEach(function (x) { x.classList.remove("sel"); });
          card.classList.add("sel");
          sel = dr.bot_type;
        }
      }
      const tinfo = tgbTypeInfo(dr.bot_type || sel);
      const nNodes = dr.node_count != null ? dr.node_count : ((dr.graph && dr.graph.nodes) || []).length;
      const nEdges = dr.edge_count != null ? dr.edge_count : ((dr.graph && dr.graph.edges) || []).length;
      if (resBox) {
        resBox.style.display = "block";
        resBox.className = "tgb-wiz-ai-res ok";
        resBox.innerHTML = '<div class="hd"><i class="bi bi-check-circle"></i> 已生成画布：' +
            nNodes + " 个节点 · " + nEdges + " 条连线</div>" +
          '<div class="meta">模板类型：' + tgbEsc(tinfo.name) +
            (d.model ? " · 模型：" + tgbEsc(d.model) : "") +
            (d.elapsed_ms ? " · 耗时：" + (d.elapsed_ms / 1000).toFixed(1) + "s" : "") + "</div>" +
          (dr.summary ? '<div class="sm">' + tgbEsc(dr.summary) + "</div>" : "") +
          (d.warning ? '<div class="warn"><i class="bi bi-info-circle"></i> ' + tgbEsc(d.warning) + "</div>" : "") +
          '<div class="hint">即将自动创建 Bot 并进入画布编排（也可先修改名称再手动创建）</div>';
      }
      const ok = $("tgbWizOk");
      if (ok) ok.textContent = "创建并进入编排（AI 画布）";
      if (tip) tip.textContent = "生成完成，正在自动创建并进入画布…";
      aiSetState("is-ai-done");
      // 留出成功动效的展示时间后自动创建 Bot 并打开画布编排
      aiAutoTimer = setTimeout(function () {
        aiAutoTimer = 0;
        if (!aiBusy && !aiCreating && aiDraft === dr) doCreate(true);
      }, 750);
    }).catch(function (e) {
      aiBusy = false;
      aiSetState("is-ai-err");
      if (genBtn) { genBtn.disabled = false; genBtn.innerHTML = '<i class="bi bi-magic"></i> AI 生成并创建'; }
      if (resBox) {
        resBox.style.display = "block";
        resBox.className = "tgb-wiz-ai-res err";
        resBox.innerHTML = '<i class="bi bi-exclamation-triangle"></i> ' +
          tgbEsc(tgbErr(e && e.message, "无法连接到服务，请稍后重试"));
      }
      if (tip) tip.textContent = "生成失败：请检查网络或服务状态后重试";
    });
  };
  $("tgbWizAiGen").onclick = aiGen;
  $("tgbWizManual").onclick = toManual;
  $("tgbWizBack").onclick = toAiStep;
  ov.querySelectorAll(".tgb-wiz-step").forEach(function (el) {
    el.onclick = function () {
      const n = Number(el.dataset.s);
      if (n === step) return;
      if (n === 2) toManual(); else toAiStep();
    };
  });
  $("tgbWizCancel").onclick = close;
  $("tgbWizOk").onclick = function () { doCreate(false); };
  ov.onmousedown = function (e) { if (e.target === ov) e.preventDefault(); };
  ov.onclick = function (e) { if (Date.now() - openedAt > 320 && e.target === ov) { e.stopPropagation(); close(); } };
  ov.onkeydown = function (e) { if (Date.now() - openedAt > 320 && e.key === "Escape") close(); };
  setTimeout(function () { const i = $("tgbWizAiDesc"); if (i) i.focus(); }, 0);
}

/* ---------------- 导出 Bot（选择性导出 / Python 独立运行包） ---------------- */
function tgbDownload(url, body, fallbackName) {
  toast("正在生成导出文件…", "ok");
  fetch(url, { method: "POST", credentials: "same-origin",
    headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) })
    .then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      const cd = r.headers.get("Content-Disposition") || "";
      const m = cd.match(/filename="?([^";]+)"?/);
      return r.blob().then(function (b) { return [b, m ? m[1] : fallbackName]; });
    })
    .then(function (t) {
      const a = document.createElement("a");
      a.href = URL.createObjectURL(t[0]);
      a.download = t[1];
      document.body.appendChild(a);
      a.click();
      setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 800);
      toast("已生成并开始下载：" + t[1], "ok");
    })
    .catch(function (e) {
      toast(tgbErr(e && e.message, "导出失败，请稍后重试"), "err");
    });
}
function tgbExportModal(bot) {
  const ov = $("modalOverlay");
  if (!ov) return;
  ov.innerHTML = '<div class="ide-modal tgb-export">' +
    '<div class="m-title"><i class="bi bi-box-arrow-up"></i><span>导出 Bot · ' + tgbEsc(bot.name) + "</span></div>" +
    '<div class="m-body">' +
    '<div class="tgb-exp-tip">勾选要导出的内容。「Python 独立运行包」会打包通用引擎 + 节点图，' +
    "解压后在任何装有 Python 3.8+ 的机器上运行 <b>python bot.py</b> 即可独立运行同一画布逻辑。</div>" +
    '<label class="tgb-exp-item"><input type="checkbox" id="tgbExpBase" checked>' +
    "<span>基础信息</span><small>名称 / 类型 / 描述 / API 地址 / 代理</small></label>" +
    '<label class="tgb-exp-item"><input type="checkbox" id="tgbExpGraph" checked>' +
    "<span>节点图</span><small>画布上的全部节点与连线</small></label>" +
    '<label class="tgb-exp-item"><input type="checkbox" id="tgbExpData">' +
    "<span>运行数据</span><small>消息 / 日志 / 保存记录 / 用户列表（仅 JSON 导出）</small></label>" +
    '<label class="tgb-exp-item warn"><input type="checkbox" id="tgbExpToken">' +
    "<span>包含 Bot Token（明文）</span><small>勾选后导出文件可直接运行 / 完整迁移，请妥善保管，勿外传</small></label>" +
    "</div>" +
    '<div class="m-foot tgb-exp-foot">' +
    '<button class="m-cancel" id="tgbExpCancel">取消</button>' +
    '<span style="flex:1"></span>' +
    '<button class="tgb-btn" id="tgbExpJson"><i class="bi bi-filetype-json"></i> 导出 JSON 配置</button>' +
    '<button class="m-ok" id="tgbExpPy"><i class="bi bi-filetype-py"></i> 导出 Python 独立运行包</button>' +
    "</div></div>";
  ov.classList.add("show");
  const openedAt = Date.now();
  const close = function () { ov.classList.remove("show"); ov.innerHTML = ""; tgbClickThroughGuard(350); };
  $("tgbExpCancel").onclick = close;
  const partsOf = function () {
    const p = [];
    if ($("tgbExpBase").checked) p.push("base");
    if ($("tgbExpGraph").checked) p.push("graph");
    if ($("tgbExpData").checked) p.push("data");
    if ($("tgbExpToken").checked) p.push("token");
    return p;
  };
  $("tgbExpJson").onclick = function () {
    const p = partsOf();
    if (!p.length) { toast("请至少勾选一项导出内容", "err"); return; }
    close();
    tgbDownload("/api/tgbot/bots/" + encodeURIComponent(bot.id) + "/export",
      { parts: p }, "tgbot-export.json");
  };
  $("tgbExpPy").onclick = function () {
    const inc = $("tgbExpToken").checked;
    close();
    tgbDownload("/api/tgbot/bots/" + encodeURIComponent(bot.id) + "/export_py",
      { include_token: inc }, "tgbot-standalone.zip");
  };
  ov.onmousedown = function (e) { if (e.target === ov) e.preventDefault(); };
  ov.onclick = function (e) { if (Date.now() - openedAt > 320 && e.target === ov) { e.stopPropagation(); close(); } };
  ov.onkeydown = function (e) { if (Date.now() - openedAt > 320 && e.key === "Escape") close(); };
}

/* ---------------- 工作台标签页 ---------------- */
function tgbBuildApp() {
  const host = document.createElement("div");
  host.className = "cm-host tgb-host";
  host.innerHTML = '<div class="tgb-app" id="tgbRoot">' +
    '<div class="tgb-bar"><div class="tgb-bar-left">' +
    '<span class="tgb-logo"><i class="bi bi-telegram"></i></span>' +
    '<select id="tgbBotSelect" title="切换当前编辑的 Bot"></select>' +
    '<input id="tgbName" type="text" placeholder="Bot 名称" title="Bot 名称">' +
    '<select id="tgbCanvasSelect" title="切换当前画布"></select>' +
    '<button class="tgb-btn" id="tgbCanvasNew" title="新建画布（选择模板）"><i class="bi bi-plus-lg"></i> 新建画布</button>' +
    '<button class="tgb-btn tgb-icon-btn" id="tgbCanvasRename" title="重命名当前画布"><i class="bi bi-pencil"></i></button>' +
    '<button class="tgb-btn tgb-icon-btn danger" id="tgbCanvasDel" title="删除当前画布" style="display:none"><i class="bi bi-trash3"></i></button>' +
    '<button class="tgb-btn tgb-icon-btn" id="tgbSettings" title="Bot 设置（Token / API 地址 / 代理）"><i class="bi bi-gear"></i></button>' +
    "</div><div class=\"tgb-bar-right\">" +
    '<span class="tgb-status" id="tgbStatus"></span>' +
    '<button class="tgb-btn" id="tgbAdminOpen" title="打开根据当前 Bot 功能卡片动态生成的后台管理网页"><i class="bi bi-window-stack"></i> 管理后台</button>' +
    '<button class="tgb-btn" id="tgbAiChat" title="AI 助手：对话式新增 / 修改当前画布节点"><i class="bi bi-stars"></i> AI</button>' +
    '<button class="tgb-btn primary" id="tgbSave" title="保存配置与节点图"><i class="bi bi-save"></i> 保存</button>' +
    '<button class="tgb-btn" id="tgbToggle" title="启用 / 停用后台轮询"><i class="bi bi-power"></i> 启用</button>' +
    '<button class="tgb-btn" id="tgbNewInline" title="新建一个 Bot"><i class="bi bi-plus-lg"></i> 新建</button>' +
    "</div></div>" +
    '<div class="tgb-main">' +
    '<div class="tgb-palette" id="tgbPalette">' +
    '<div class="tgb-pal-search-wrap">' +
    '<input class="tgb-pal-search" id="tgbPalSearch" type="text" placeholder="搜索功能卡片…" autocomplete="off">' +
    '<button class="tgb-pal-all-btn" id="tgbPalAllBtn" title="查看全部功能卡片（大悬浮框）"><i class="bi bi-grid-3x3-gap"></i></button>' +
    '<button class="tgb-pal-all-btn" id="tgbTplAllBtn" title="查看全部模板（大悬浮框：按分类浏览 / 自定义分类）"><i class="bi bi-collection"></i></button>' +
    '</div>' +
    '<div id="tgbPalList"></div></div>' +
    '<div class="tgb-stage" id="tgbStage">' +
    '<div class="tgb-canvas" id="tgbCanvas">' +
    '<svg class="tgb-wires" id="tgbWires" width="100%" height="100%"></svg>' +
    '<div class="tgb-nodes" id="tgbNodes"></div>' +
    "</div>" +
    '<div class="tgb-stage-tools">' +
    '<button id="tgbSelectMode" title="框选模式：开启后拖动空白处框选卡片（Shift/Ctrl+拖动也可框选）"><i class="bi bi-cursor"></i></button>' +
    '<button id="tgbCanvasSearch" title="搜索画布内容（Ctrl+F）"><i class="bi bi-search"></i></button>' +
    '<button id="tgbUndo" title="撤销（Ctrl+Z）"><i class="bi bi-arrow-counterclockwise"></i></button>' +
    '<button id="tgbRedo" title="重做（Ctrl+Y）"><i class="bi bi-arrow-clockwise"></i></button>' +
    '<button id="tgbZoomIn" title="放大"><i class="bi bi-plus-lg"></i></button>' +
    '<button id="tgbZoomOut" title="缩小"><i class="bi bi-dash-lg"></i></button>' +
    '<button id="tgbZoomFit" title="复位视图"><i class="bi bi-arrows-fullscreen"></i></button>' +
    '<button id="tgbAutoLayout" title="自动排序卡片：按流程从左到右自动排版，自动避让重叠（可 Ctrl+Z 撤销）"><i class="bi bi-magic"></i></button>' +
    '<button id="tgbAutoExpand" title="自动展开画布（隐藏左右面板，状态自动保存）"><i class="bi bi-arrows-angle-expand"></i></button>' +
    '<button id="tgbClear" title="清空画布节点"><i class="bi bi-trash"></i></button>' +
    '<button id="tgbSimToggle" title="显示 / 隐藏模拟 Telegram 聊天窗口"><i class="bi bi-telegram"></i></button>' +
    "</div>" +
    '<div class="tgb-csearch" id="tgbCSearch" style="display:none">' +
    '<div class="tgb-csearch-hd">' +
    '<i class="bi bi-search"></i>' +
    '<input id="tgbCSearchInput" type="text" placeholder="搜索画布节点 / 参数内容…" autocomplete="off">' +
    '<button type="button" id="tgbCSearchClose" title="关闭搜索（Esc）"><i class="bi bi-x-lg"></i></button>' +
    "</div>" +
    '<div class="tgb-csearch-meta" id="tgbCSearchCount"></div>' +
    '<div class="tgb-csearch-list" id="tgbCSearchList"></div>' +
    "</div>" +
    '<div class="tgb-zoom" id="tgbZoom">100%</div>' +
    '<div class="tgb-sim" id="tgbTgSim">' +
    '<div class="tgb-sim-hd">' +
    '<span class="tgb-sim-grip" title="按住标题栏拖动窗口"><i class="bi bi-grip-vertical"></i></span>' +
    '<span class="tgb-sim-avatar" id="tgbSimAvatar"></span>' +
    '<span class="tgb-sim-title"><span class="tgb-sim-nm"><b id="tgbSimName">Bot</b><span class="tgb-sim-badge">bot</span></span>' +
    '<small id="tgbSimSub"><i class="tgb-sim-online"></i> 在线 · 模拟实时推演</small></span>' +
    '<button class="tgb-sim-ico" id="tgbSimClear" title="清空聊天记录"><i class="bi bi-trash3"></i></button>' +
    '<button class="tgb-sim-ico" id="tgbSimClose" title="收起模拟窗口"><i class="bi bi-x-lg"></i></button>' +
    "</div>" +
    '<div class="tgb-sim-chips-wrap">' +
    '<button type="button" class="tgb-sim-chips-arrow left" id="tgbSimChipsL" title="向左滚动"><i class="bi bi-chevron-left"></i></button>' +
    '<div class="tgb-sim-chips scroll-thin" id="tgbSimChips"></div>' +
    '<button type="button" class="tgb-sim-chips-arrow right" id="tgbSimChipsR" title="向右滚动"><i class="bi bi-chevron-right"></i></button>' +
    '</div>' +
    '<div class="tgb-sim-body scroll-thin" id="tgbSimBody"></div>' +
    '<div class="tgb-sim-menu-pop" id="tgbSimMenuPop" style="display:none"></div>' +
    '<div class="tgb-sim-typing" id="tgbSimTyping" style="display:none"><i class="bi bi-three-dots"></i> Bot 正在输入…</div>' +
    '<div class="tgb-sim-attach" id="tgbSimAttach" style="display:none">' +
    '<button data-m="photo"><i class="bi bi-image"></i> 发送图片</button>' +
    '<button data-m="video"><i class="bi bi-camera-video"></i> 发送视频</button>' +
    '<button data-m="audio"><i class="bi bi-music-note"></i> 发送音频</button>' +
    '<button data-m="document"><i class="bi bi-file-earmark"></i> 发送文件</button>' +
    "</div>" +
    '<div class="tgb-sim-foot">' +
    '<button class="tgb-sim-menu-btn" id="tgbSimMenuBtn" title="查看 Bot 命令菜单" style="display:none">菜单</button>' +
    '<button class="tgb-sim-ico" id="tgbSimAttachBtn" title="模拟发送媒体文件"><i class="bi bi-paperclip"></i></button>' +
    '<input id="tgbSimInput" type="text" placeholder="给 Bot 发消息，如 /start…" autocomplete="off">' +
    '<button class="tgb-sim-send" id="tgbSimSendBtn" title="发送"><i class="bi bi-send-fill"></i></button>' +
    "</div>" +
    '<div class="tgb-sim-resize" id="tgbSimResize" title="上下拖动调整窗口高度（双击恢复默认）"><i class="bi bi-grip-horizontal"></i></div>' +
    "</div>" +
    "</div>" +
    '<div class="tgb-inspector" id="tgbInspector"></div>' +
    "</div>" +
    '<div class="tgb-resizer" id="tgbResizer" title="上下拖动调整测试面板高度（双击恢复默认）"></div>' +
    '<div class="tgb-bottom" id="tgbBottom">' +
    '<div class="tgb-bottom-hd">' +
    '<button class="tgb-hd-btn tab-active" data-b="test" id="tgbTabTest">流程测试</button>' +
    '<button class="tgb-hd-btn" data-b="msgs" id="tgbTabMsgs">消息列表<span class="tgb-tab-badge" id="tgbMsgBadge" style="display:none" title="未查看的新消息"></span></button>' +
    '<button class="tgb-hd-btn" data-b="logs" id="tgbTabLogs">运行日志</button>' +
    '<button class="tgb-hd-btn" data-b="saved" id="tgbTabSaved">保存记录</button>' +
    '<button class="tgb-hd-btn" data-b="users" id="tgbTabUsers">用户列表</button>' +
    '<button class="tgb-hd-btn" data-b="db" id="tgbTabDb"><i class="bi bi-database"></i> 数据库管理</button>' +
    '<button class="tgb-hd-btn" data-b="vars" id="tgbTabVars"><i class="bi bi-braces"></i> 变量管理</button>' +
    '<span class="sp"></span>' +
    '<button class="tgb-hd-btn" id="tgbBottomFold" title="折叠 / 展开"><i class="bi bi-chevron-down"></i></button>' +
    "</div>" +
    '<div id="tgbTestPane">' +
    '<div class="tgb-test-row">' +
    '<select id="tgbTestCmd" title="选择已配置的触发入口快速测试"><option value="">选择触发入口…</option></select>' +
    '<select id="tgbTestBtn" title="选择按钮功能快速测试"><option value="">按钮功能…</option></select>' +
    '<input id="tgbTestChat" type="text" placeholder="测试 Chat ID（可选）">' +
    '<input id="tgbTestText" type="text" placeholder="输入模拟消息，如 /start 或 你好，支持回调数据">' +
    '<button class="tgb-btn" id="tgbTestDry" title="只推演节点流，不真正发消息"><i class="bi bi-play"></i> 推演</button>' +
    '<button class="tgb-btn" id="tgbTestReal" title="真实调用 Telegram Bot API 发送消息"><i class="bi bi-send"></i> 真实发送</button>' +
    "</div>" +
    '<div class="tgb-out scroll-thin" id="tgbOut"><span style="color:#838e9c">点击「推演」查看节点流转，或点「真实发送」验证 Telegram 连通性。</span></div>' +
    "</div>" +
    '<div class="tgb-out scroll-thin" id="tgbMsgsPane" style="display:none"></div>' +
    '<div class="tgb-out scroll-thin" id="tgbLogsPane" style="display:none"></div>' +
    '<div class="tgb-out scroll-thin" id="tgbSavedPane" style="display:none"></div>' +
    '<div class="tgb-out scroll-thin" id="tgbUsersPane" style="display:none"></div>' +
    '<div class="tgb-db" id="tgbDbPane" style="display:none"></div>' +
    '<div class="tgb-out scroll-thin" id="tgbVarsPane" style="display:none"></div>' +
    "</div>" +
    '<div class="tgb-aichat" id="tgbAiChatPanel" style="display:none">' +
    '<div class="tgb-ai-hd" id="tgbAiChatHd" title="按住拖动移动面板"><i class="bi bi-stars"></i><span class="tgb-ai-hd-t">AI 改画布</span>' +
    '<span class="tgb-ai-hd-sub">对话式新增 / 修改当前画布节点</span>' +
    '<button class="tgb-ai-ico" id="tgbAiChatNew" title="新建对话（当前对话自动保存到历史）"><i class="bi bi-plus-lg"></i></button>' +
    '<button class="tgb-ai-ico" id="tgbAiChatHistBtn" title="历史对话"><i class="bi bi-clock-history"></i></button>' +
    '<button class="tgb-ai-ico" id="tgbAiChatClear" title="清空当前对话记录"><i class="bi bi-eraser"></i></button>' +
    '<button class="tgb-ai-ico" id="tgbAiChatClose" title="关闭"><i class="bi bi-x-lg"></i></button>' +
    "</div>" +
    '<div class="tgb-ai-hist scroll-thin" id="tgbAiChatHistPop" style="display:none"></div>' +
    '<div class="tgb-ai-curbot" id="tgbAiChatBotBar"><i class="bi bi-robot"></i>' +
    '<span class="tgb-ai-curbot-label">当前机器人</span>' +
    '<strong class="tgb-ai-curbot-name" id="tgbAiChatBotName">-</strong></div>' +
    '<div class="tgb-ai-perm" id="tgbAiChatPermBar">' +
    '<span class="tgb-ai-perm-label"><i class="bi bi-shield-lock"></i> AI 权限</span>' +
    '<button type="button" class="tgb-ai-perm-btn" id="tgbAiChatPermRo" data-perm="readonly" title="只读：AI 只读取画布回答问题或给建议，不会改动画布"><i class="bi bi-eye"></i> 只读</button>' +
    '<button type="button" class="tgb-ai-perm-btn on" id="tgbAiChatPermFull" data-perm="full" title="全部权限：AI 可直接修改画布，支持 Ctrl+Z 撤销"><i class="bi bi-lightning-charge"></i> 全部权限</button>' +
    "</div>" +
    '<div class="tgb-ai-msgs scroll-thin" id="tgbAiMsgs"></div>' +
    '<div class="tgb-ai-ft">' +
    '<div class="tgb-ai-compose" id="tgbAiChatCompose">' +
    '<div class="tgb-ai-imgs" id="tgbAiChatImgs" style="display:none"></div>' +
    '<textarea class="tgb-ai-input" id="tgbAiChatInput" rows="2" placeholder="描述要新增或修改的功能…"></textarea>' +
    '<div class="tgb-ai-compose-bar">' +
    '<div class="tgb-ai-compose-left">' +
    '<button type="button" class="tgb-ai-attach" id="tgbAiChatAttach" title="发送图片（支持选择 / 粘贴 / 拖入）"><i class="bi bi-image"></i></button>' +
    '<input type="file" id="tgbAiChatFile" accept="image/*" multiple style="display:none">' +
    '<span class="tgb-ai-compose-hint"><i class="bi bi-arrow-return-left"></i> 发送 · Shift+Enter 换行</span>' +
    "</div>" +
    '<button class="tgb-ai-send" id="tgbAiChatSend" title="发送（Enter）"><i class="bi bi-arrow-up"></i></button>' +
    "</div></div>" +
    "</div>" +
    '<div class="tgb-ai-rs" id="tgbAiChatRs" title="拖动调整面板大小"></div>' +
    "</div>" +
    "</div></div>";
  const dw = (typeof currentWrap === "function") ? currentWrap() : null;
  (dw || edGroups).appendChild(host);
  return host;
}

/* 顶部齿轮按钮：Token / API 地址 / 代理 全部收进悬浮框设置 */
function tgbTokenFieldHtml() {
  // 用 text + -webkit-text-security 做圆点遮盖，避免浏览器把 type=password 识别为
  // 登录密码而弹出「是否保存账号密码」；不支持该 CSS 的浏览器回退 password + new-password。
  const mask = (typeof CSS !== "undefined" && CSS.supports && CSS.supports("-webkit-text-security", "disc"));
  return '<div class="tgb-token-field">' +
    '<input id="tgbToken" type="' + (mask ? "text" : "password") + '"' +
    (mask ? ' class="tgb-token-mask"' : "") +
    ' autocomplete="' + (mask ? "off" : "new-password") + '"' +
    ' spellcheck="false" data-lpignore="true" data-1p-ignore="true" data-form-type="other"' +
    ' placeholder="123456:ABC…，留空或掩码表示不修改">' +
    (mask ? '<button type="button" class="tgb-token-eye" id="tgbTokenEye" title="显示 / 隐藏 Token"><i class="bi bi-eye"></i></button>' : "") +
    "</div>";
}

/* ---------------- Bot 连接设置内的「当前机器人全局管理员账号」 ---------------- */
function tgbAdmParse(raw) {
  const out = [];
  String(raw || "").replace(/[，,；;\s]+/g, ",").split(",").forEach(function (x) {
    x = x.trim().replace(/^@/, "");
    if (x && out.indexOf(x) < 0) out.push(x);
  });
  return out;
}
function tgbAdmStatus(cls, text) {
  const st = $("tgbAdmStatus");
  if (!st) return;
  st.className = "tgb-status" + (cls ? " " + cls : "");
  st.textContent = text || "";
  st.title = text || "";
}
function tgbAdmRender() {
  const ui = TGB.admUI;
  if (!ui || !$("tgbAdmChips")) return;
  const cnt = $("tgbAdmCount");
  if (cnt) cnt.textContent = ui.admins.length ? "已配置 " + ui.admins.length + " 人" : "未配置";
  const uMap = Object.create(null);
  (ui.users || []).forEach(function (u) { uMap[String(u.user_id)] = u; });
  const chips = $("tgbAdmChips");
  chips.innerHTML = ui.admins.length ? ui.admins.map(function (a) {
    const uid = String(a.user_id || "");
    const u = uMap[uid] || {};
    const nm = a.first_name || u.first_name || a.username || u.username || "";
    const label = uid + (nm ? " · " + nm : "");
    return '<span class="tgb-cfg-adm-chip" title="全局管理员 ' + tgbEsc(label) + '">' +
      '<i class="bi bi-shield-check"></i>' + tgbEsc(label) +
      '<button type="button" class="tgb-cfg-adm-x" data-adm-uid="' + tgbEsc(uid) + '" title="移除该管理员"><i class="bi bi-x"></i></button></span>';
  }).join("") : '<span class="tgb-cfg-adm-empty">暂无全局管理员，管理类节点将使用各自的管理员 ID 设置</span>';

  const pick = $("tgbAdmPick");
  if (pick && !pick.classList.contains("hidden")) {
    const cur = Object.create(null);
    ui.admins.forEach(function (a) { cur[String(a.user_id)] = 1; });
    const cand = (ui.users || []).filter(function (u) { return !cur[String(u.user_id)]; });
    pick.innerHTML = cand.length ? cand.slice(0, 40).map(function (u) {
      const uid = String(u.user_id || "");
      const nm = u.first_name || u.username || "未知用户";
      const un = u.username ? " @" + tgbEsc(u.username) : "";
      return '<button type="button" class="tgb-cfg-adm-opt" data-pick-uid="' + tgbEsc(uid) +
        '" data-pick-name="' + tgbEsc(u.first_name || "") + '" data-pick-un="' + tgbEsc(u.username || "") +
        '" title="设为当前 Bot 全局管理员"><span><b>' + tgbEsc(nm) + "</b>" + un +
        ' <small>' + tgbEsc(uid) + '</small></span><i class="bi bi-plus-lg"></i></button>';
    }).join("") : '<span class="tgb-cfg-adm-empty">用户列表暂无可添加的用户（Bot 收到消息后会自动记录）</span>';
  }
}
function tgbAdmInit(botId) {
  TGB.admUI = { botId: botId || "", admins: [], users: [] };
  tgbAdmStatus("", "");
  tgbAdmRender();
  if (!botId) { tgbAdmStatus("", "保存 Bot 后可设置"); return; }
  tgbApi("/api/tgbot/users?bot_id=" + encodeURIComponent(botId) + "&limit=200").then(function (res) {
    if (!TGB.admUI || TGB.admUI.botId !== botId || !$("tgbAdmChips")) return;
    if (!res || !res.ok) { tgbAdmStatus("err", tgbErr(res && res.error, "加载管理员列表失败")); return; }
    TGB.admUI.admins = res.admins || [];
    TGB.admUI.users = res.users || [];
    tgbAdmRender();
  });
}
function tgbAdmAddRaw(raw) {
  const ui = TGB.admUI;
  if (!ui || !ui.botId) { tgbAdmStatus("err", "请先保存 Bot"); return Promise.resolve(false); }
  const ids = tgbAdmParse(raw).filter(function (x) { return /^-?\d+$/.test(x); });
  const bad = tgbAdmParse(raw).filter(function (x) { return !/^-?\d+$/.test(x); });
  if (bad.length) {
    tgbAdmStatus("err", "管理员须为 Telegram 数字用户 ID：" + bad.join("、"));
    return Promise.resolve(false);
  }
  if (!ids.length) { tgbAdmStatus("", ""); return Promise.resolve(true); }
  tgbAdmStatus("", "添加中…");
  const inp = $("tgbAdmInput");
  if (inp) inp.value = "";
  return Promise.all(ids.map(function (uid) {
    return tgbApi("/api/tgbot/users/manage",
      { bot_id: ui.botId, user_id: uid, op: "set_admin" }, "POST");
  })).then(function (results) {
    const last = results[results.length - 1] || {};
    if (!last.ok) {
      tgbAdmStatus("err", tgbErr(last.error, "添加管理员失败"));
      return false;
    }
    ui.admins = last.admins || ui.admins;
    tgbAdmStatus("ok", "已添加 " + ids.length + " 位全局管理员");
    tgbAdmRender();
    return true;
  });
}
function tgbAdmRemove(uid) {
  const ui = TGB.admUI;
  if (!ui || !ui.botId) return;
  tgbAdmStatus("", "移除中…");
  tgbApi("/api/tgbot/users/manage",
    { bot_id: ui.botId, user_id: uid, op: "remove_admin" }, "POST").then(function (res) {
    if (!res || !res.ok) { tgbAdmStatus("err", tgbErr(res && res.error, "移除失败")); return; }
    ui.admins = res.admins || [];
    tgbAdmStatus("ok", "已移除管理员 " + uid);
    tgbAdmRender();
  });
}
function tgbAdmCommitPending() {
  const inp = $("tgbAdmInput");
  if (inp && inp.value.trim()) tgbAdmAddRaw(inp.value);
}

/* ---------------- 连接设置自动保存（防抖，不重绘画布） ---------------- */
function tgbCfgSavedSet(cls, text) {
  const el = $("tgbCfgSaved");
  if (!el) return;
  el.className = "tgb-cfg-saved" + (cls ? " " + cls : "");
  el.textContent = text || "";
}
function tgbCfgAutoSaveSchedule() {
  TGB.cfgDirty = true;
  tgbCfgSavedSet("", "即将自动保存…");
  if (TGB.cfgSaveTimer) clearTimeout(TGB.cfgSaveTimer);
  TGB.cfgSaveTimer = setTimeout(function () {
    TGB.cfgSaveTimer = null;
    tgbCfgAutoSaveFlush();
  }, 600);
}
function tgbCfgAutoSaveFlush() {
  if (TGB.cfgSaveTimer) { clearTimeout(TGB.cfgSaveTimer); TGB.cfgSaveTimer = null; }
  const d = TGB.draft;
  if (!d || !TGB.cfgDirty) return Promise.resolve(null);
  if (TGB.cfgSaveBusy) { TGB.cfgSavePending = true; return Promise.resolve(null); }
  const nm = (d.name || "").trim();
  if (!d.id && !nm) {
    tgbCfgSavedSet("", "填写 Bot 名称后自动保存");
    return Promise.resolve(null);
  }
  TGB.cfgSaveBusy = true;
  TGB.cfgSavePending = false;
  tgbCfgSavedSet("", "自动保存中…");
  const isNew = !d.id;
  const oldId = d.id;
  const body = {
    name: nm || undefined,
    bot_type: d.bot_type,
    token: d.token,
    api_base: d.api_base || "",
    proxy: d.proxy || "",
    avatar: d.avatar || "",
    graph: tgbGraph(),
    canvases: tgbCanvasPayload(),
  };
  if (!body.name) delete body.name;
  const url = isNew ? "/api/tgbot/bots"
    : "/api/tgbot/bots/" + encodeURIComponent(oldId);
  return tgbApi(url, body, isNew ? "POST" : "PUT").then(function (res) {
    TGB.cfgSaveBusy = false;
    if (!res || !res.ok || !res.bot) {
      tgbCfgSavedSet("err", "自动保存失败");
      return null;
    }
    const nb = res.bot;
    if (isNew) {
      if (!tgbBotById(nb.id)) TGB.bots.unshift(nb);
      d.id = nb.id;
      TGB.currentId = nb.id;
      try { localStorage.setItem("ide.tgbot.currentBot", nb.id); } catch (_) {}
    }
    const b = tgbBotById(nb.id);
    if (b) {
      b.name = nb.name || b.name;
      b.bot_type = nb.bot_type || b.bot_type;
      b.token = nb.token || b.token;
      b.has_token = !!nb.has_token;
      b.api_base = nb.api_base || "";
      b.proxy = nb.proxy || "";
      b.avatar = nb.avatar || "";
    }
    if (TGB.draft === d && d.token === body.token && typeof nb.token === "string") {
      d.token = nb.token;
    }
    TGB.dirty = false;
    const st = $("tgbStatus");
    if (st && TGB.currentId === nb.id) {
      st.className = "tgb-status ok";
      st.textContent = "已自动保存";
      st.title = "连接设置已自动保存";
    }
    if (isNew) {
      tgbRenderSide();
      tgbSyncSelect();
      const bs = $("tgbBotSelect");
      if (bs) bs.value = nb.id;
    }
    if (TGB.cfgSavePending) {
      TGB.cfgSavePending = false;
      tgbCfgAutoSaveFlush();
    } else {
      TGB.cfgDirty = false;
      tgbCfgSavedSet("ok", "已自动保存");
    }
    return nb;
  }).catch(function () {
    TGB.cfgSaveBusy = false;
    tgbCfgSavedSet("err", "自动保存失败");
    return null;
  });
}
function tgbOpenSettings() {
  const d = TGB.draft;
  if (TGB.cfgSaveTimer) { clearTimeout(TGB.cfgSaveTimer); TGB.cfgSaveTimer = null; }
  TGB.cfgDirty = false;
  uiModal({
    title: "Bot 连接设置",
    icon: "bi-gear",
    wide: true,
    hideCancel: true,
    okText: "完成",
    html: '<div class="tgb-cfg-form">' +
      '<div class="tgb-cfg-row"><label for="tgbToken">Bot Token</label>' +
      tgbTokenFieldHtml() + "</div>" +
      '<div class="tgb-cfg-row"><label for="tgbApiBase">API 地址</label>' +
      '<input id="tgbApiBase" type="text" placeholder="https://api.telegram.org"></div>' +
      '<div class="tgb-cfg-row"><label for="tgbProxy">代理（可选）</label>' +
      '<input id="tgbProxy" type="text" placeholder="http:// / socks5://"></div>' +
      '<div class="tgb-cfg-row"><label for="tgbAvatar">Bot 头像链接（可选）</label>' +
      '<input id="tgbAvatar" type="text" placeholder="留空则自动获取 Telegram 真实头像"></div>' +
      '<div class="tgb-cfg-adm">' +
      '<div class="tgb-cfg-row"><label for="tgbAdmInput"><i class="bi bi-shield-check"></i> 当前机器人全局管理员账号' +
      '<span class="tgb-cfg-adm-count" id="tgbAdmCount"></span></label>' +
      '<div class="tgb-cfg-adm-input">' +
      '<input id="tgbAdmInput" type="text" placeholder="输入 Telegram 数字用户 ID，多个用逗号 / 空格分隔">' +
      '<button type="button" class="tgb-btn" id="tgbAdmAddBtn" title="添加输入的管理员"><i class="bi bi-plus-lg"></i> 添加</button>' +
      "</div></div>" +
      '<div class="tgb-cfg-adm-bar">' +
      '<button type="button" class="tgb-btn" id="tgbAdmPickBtn" title="从该 Bot 的用户列表勾选"><i class="bi bi-people"></i> 从用户列表选择</button>' +
      '<span class="tgb-status" id="tgbAdmStatus"></span></div>' +
      '<div class="tgb-cfg-adm-chips" id="tgbAdmChips"></div>' +
      '<div class="tgb-cfg-adm-pick hidden" id="tgbAdmPick"></div>' +
      '<div class="tgb-cfg-adm-tip">全局管理员对该 Bot 的所有管理类操作（群设置、成员管理、仅管理员命令、视频 / 频道管理等）始终放行，无需在每个节点重复填写管理员 ID。用户 ID 可在「用户列表」中查看，或让成员私聊 Bot 发送 <code>/setadmin 你的ID</code> 添加。</div>' +
      "</div>" +
      '<div class="tgb-cfg-foot">' +
      '<button class="tgb-btn" id="tgbVerify" title="调用 getMe 验证 Token"><i class="bi bi-patch-check"></i> 验证 Token</button>' +
      '<span class="tgb-status" id="tgbCfgStatus"></span>' +
      '<span class="tgb-cfg-saved" id="tgbCfgSaved"></span></div>' +
      '<div class="tgb-cfg-err" id="tgbCfgErr" style="display:none"></div>' +
      '<div class="tgb-cfg-tip">API 地址须为 Telegram Bot API 入口（默认 https://api.telegram.org，或自建反代），不要填本系统网站地址；需科学上网时把本地代理填到「代理」栏。头像链接留空时会自动拉取 Telegram 上该 Bot 的真实头像。Token 加密落库，留空或掩码表示不修改。修改 Token / API 地址 / 代理 / 头像后会自动保存。</div>' +
      "</div>",
  }).then(function () { tgbAdmCommitPending(); tgbCfgAutoSaveFlush(); });
  const set = function (id, val) { const e = $(id); if (e) e.value = val || ""; };
  if (d) {
    set("tgbToken", d.token);
    set("tgbApiBase", d.api_base || "https://api.telegram.org");
    set("tgbProxy", d.proxy);
    set("tgbAvatar", d.avatar || "");
  }
  const topSt = $("tgbStatus"), cfgSt = $("tgbCfgStatus");
  if (topSt && cfgSt) {
    cfgSt.className = "tgb-status" + (topSt.classList.contains("ok") ? " ok" : topSt.classList.contains("err") ? " err" : "");
    cfgSt.textContent = topSt.textContent;
    cfgSt.title = topSt.textContent || "";
  }
  if (TGB.lastVerifyErr) tgbCfgErrSet("验证失败（完整信息）：" + TGB.lastVerifyErr);
  /* 管理员区块事件 */
  tgbAdmInit(d && d.id);
  const admInp = $("tgbAdmInput"), admAdd = $("tgbAdmAddBtn"), admPick = $("tgbAdmPickBtn");
  if (admInp) admInp.addEventListener("keydown", function (e) {
    if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); tgbAdmAddRaw(admInp.value); }
  });
  if (admAdd) admAdd.addEventListener("click", function () { tgbAdmAddRaw(admInp ? admInp.value : ""); });
  if (admPick) admPick.addEventListener("click", function () {
    const box = $("tgbAdmPick");
    if (!box) return;
    const willShow = box.classList.contains("hidden");
    box.classList.toggle("hidden", !willShow);
    admPick.classList.toggle("tab-active", willShow);
    if (willShow) tgbAdmRender();
  });
  const chipsBox = $("tgbAdmChips");
  if (chipsBox) chipsBox.addEventListener("click", function (e) {
    const btn = e.target && e.target.closest ? e.target.closest("[data-adm-uid]") : null;
    if (btn) tgbAdmRemove(btn.getAttribute("data-adm-uid"));
  });
  const pickBox = $("tgbAdmPick");
  if (pickBox) pickBox.addEventListener("click", function (e) {
    const btn = e.target && e.target.closest ? e.target.closest("[data-pick-uid]") : null;
    if (!btn) return;
    const uid = btn.getAttribute("data-pick-uid");
    const ui = TGB.admUI;
    if (!ui || !ui.botId) return;
    tgbApi("/api/tgbot/users/manage",
      { bot_id: ui.botId, user_id: uid, op: "set_admin",
        first_name: btn.getAttribute("data-pick-name") || "",
        username: btn.getAttribute("data-pick-un") || "" }, "POST").then(function (res) {
      if (!res || !res.ok) { tgbAdmStatus("err", tgbErr(res && res.error, "添加失败")); return; }
      ui.admins = res.admins || [];
      tgbAdmStatus("ok", "已设为全局管理员：" + uid);
      tgbAdmRender();
    });
  });
  setTimeout(function () { const t = $("tgbToken"); if (t) t.focus(); }, 0);
}

/* ---------------- 底部面板上下拖动调整高度 ---------------- */
const TGB_BOTTOM_H_KEY = "ide.tgbot.bottomH";
const TGB_AUTO_EXPAND_KEY = "ide.tgbot.autoExpand";
function tgbApplyBottomHeight() {
  const bottom = $("tgbBottom"), rz = $("tgbResizer"), root = $("tgbRoot");
  if (!bottom || !rz || !root) return;
  if (root.getBoundingClientRect().height < 100) {
    requestAnimationFrame(tgbApplyBottomHeight);
    return;
  }
  let h = 176;
  try { h = Number(localStorage.getItem(TGB_BOTTOM_H_KEY)) || 176; } catch (_) {}
  const max = Math.max(64, root.getBoundingClientRect().height - 180);
  bottom.style.height = Math.min(max, Math.max(64, h)) + "px";
  rz.classList.toggle("hidden", bottom.classList.contains("collapsed"));
}
function tgbBindResizer() {
  if (window.__tgbResizerBound) return;
  window.__tgbResizerBound = true;
  document.addEventListener("mousedown", function (e) {
    if (e.button !== 0) return;
    if (!e.target || !e.target.closest || !e.target.closest("#tgbResizer")) return;
    const bottom = $("tgbBottom"), rz = $("tgbResizer"), root = $("tgbRoot");
    if (!bottom || !rz || !root || bottom.classList.contains("collapsed")) return;
    e.preventDefault(); e.stopPropagation();
    const startY = e.clientY, startH = bottom.getBoundingClientRect().height;
    const maxH = Math.max(64, root.getBoundingClientRect().height - 160);
    rz.classList.add("dragging");
    document.documentElement.style.cursor = "ns-resize";
    document.documentElement.style.userSelect = "none";
    function move(ev) {
      const h = Math.min(maxH, Math.max(64, startH + (startY - ev.clientY)));
      bottom.style.height = h + "px";
    }
    function up() {
      rz.classList.remove("dragging");
      document.documentElement.style.cursor = "";
      document.documentElement.style.userSelect = "";
      document.removeEventListener("mousemove", move);
      document.removeEventListener("mouseup", up);
      window.removeEventListener("blur", up);
      try { localStorage.setItem(TGB_BOTTOM_H_KEY, String(Math.round(bottom.getBoundingClientRect().height))); } catch (_) {}
    }
    document.addEventListener("mousemove", move);
    document.addEventListener("mouseup", up);
    window.addEventListener("blur", up);
  }, true);
  document.addEventListener("dblclick", function (e) {
    if (!e.target || !e.target.closest || !e.target.closest("#tgbResizer")) return;
    const bottom = $("tgbBottom");
    if (bottom) {
      bottom.style.height = "176px";
      try { localStorage.setItem(TGB_BOTTOM_H_KEY, "176"); } catch (_) {}
    }
  }, true);
}

function tgbAutoExpandSet(on, silent) {
  TGB.autoExpand = !!on;
  const root = $("tgbRoot");
  if (root) root.classList.toggle("tgb-auto-expand", TGB.autoExpand);
  const btn = $("tgbAutoExpand");
  if (btn) {
    btn.classList.toggle("on", TGB.autoExpand);
    btn.setAttribute("aria-pressed", TGB.autoExpand ? "true" : "false");
    btn.title = TGB.autoExpand ? "自动展开画布：已开启（点击关闭）"
      : "自动展开画布（隐藏左右面板，状态自动保存）";
  }
  if (!silent) {
    try { localStorage.setItem(TGB_AUTO_EXPAND_KEY, TGB.autoExpand ? "1" : "0"); } catch (_) {}
    toast(TGB.autoExpand ? "已开启自动展开画布" : "已关闭自动展开画布", "ok");
    setTimeout(function () {
      try { tgbDrawWiresOnly(); tgbApplyTransform(); } catch (_) {}
    }, 30);
  }
}
function tgbAutoExpandInit() {
  let on = false;
  try { on = localStorage.getItem(TGB_AUTO_EXPAND_KEY) === "1"; } catch (_) {}
  tgbAutoExpandSet(on, true);
}

function tgbOpenWorkbench(botId, opts) {
  // 用户主动打开编排工作台时同步切到 TG Bot 侧栏（并展开被收起的侧栏）。
  // 会话恢复标签时传 { keepPanel: true }：保留刷新前用户所在的面板，
  // 否则刷新后侧栏会被强制抢到 TG Bot 面板（比如原先停在源代码管理）。
  const keepPanel = !!(opts && opts.keepPanel);
  if (!keepPanel && typeof showPanel === "function" && panels && panels.tgbot) {
    const sb = $("sidebar");
    if (sb && sb.classList.contains("collapsed") && typeof toggleSidebar === "function") toggleSidebar();
    showPanel("tgbot");
  }
  let tab = findTab(TGB_VIEW_PATH);
  if (!tab) {
    const host = tgbBuildApp();
    tab = {
      path: TGB_VIEW_PATH, host: host, cm: null, original: "", dirty: false,
      group: curGroup, name: "TG Bot 编排", displayPath: "TG Bot 编排", relPath: "",
      iconHtml: '<i class="bi bi-telegram" style="color:var(--ide-c-tgbot)"></i>',
      isTgBot: true,
    };
    tabs.push(tab);
    renderTabsAll();
    tgbBindWorkbench();
    tgbRenderPalette();
    tgbRenderCanvasOptions();
  }
  activate(tab);
  tgbAutoExpandInit();
  tgbSimPosApply();
  tgbApplyBottomHeight();
  tgbAiChatRestoreState();
  tgbLoadMeta().then(function () {
    return tgbLoadBots(true);
  }).then(function () {
    let saved = "";
    if (!botId) { try { saved = localStorage.getItem("ide.tgbot.currentBot") || ""; } catch (_) {} }
    if (botId && tgbBotById(botId)) tgbSelectBot(botId);
    else if (saved && tgbBotById(saved)) tgbSelectBot(saved);
    else if (!tgbBotById(TGB.currentId)) tgbSelectBot(TGB.bots.length ? TGB.bots[0].id : "");
    else tgbRenderApp();
    tgbAiChatSyncBot();   // 异步加载完 Bot 后同步「当前机器人」信息条
  });
  return tab;
}

/* 把服务端返回的 Bot 数据规范成草稿画布列表 [{id,name,graph}]（旧 Bot 只有 graph 时生成主画布） */
function tgbDraftCanvases(bot) {
  let list;
  if (bot && Array.isArray(bot.canvases) && bot.canvases.length) {
    list = JSON.parse(JSON.stringify(bot.canvases));
  } else {
    list = [{ id: "main", name: "主画布",
      graph: JSON.parse(JSON.stringify((bot && bot.graph) || { nodes: [], edges: [] })) }];
  }
  const seen = Object.create(null);
  list = list.map(function (c, i) {
    if (!c || typeof c !== "object") c = {};
    if (!c.id || seen[c.id]) c.id = "c" + Math.random().toString(36).slice(2, 8);
    seen[c.id] = 1;
    if (!c.name) c.name = "画布 " + (i + 1);
    if (!c.graph || typeof c.graph !== "object") c.graph = { nodes: [], edges: [] };
    if (!Array.isArray(c.graph.nodes)) c.graph.nodes = [];
    if (!Array.isArray(c.graph.edges)) c.graph.edges = [];
    return c;
  });
  return list.length ? list : [{ id: "main", name: "主画布", graph: { nodes: [], edges: [] } }];
}

function tgbSelectBot(id, keepUndo) {
  // 切换 Bot 前若当前画布有未保存修改，先自动保存当前 Bot；保存失败则阻止切换，避免编辑丢失
  const _curDraft = TGB.draft;
  if (_curDraft && _curDraft.id && TGB.dirty) {
    if (TGB._switchSaving) return;
    if (TGB.cfgDirty) {
      if (TGB.cfgSaveTimer) { clearTimeout(TGB.cfgSaveTimer); TGB.cfgSaveTimer = null; }
      tgbCfgAutoSaveFlush();
    }
    TGB._switchSaving = true;
    const _saveCanvases = tgbCanvasPayload();
    const _saveBody = {
      name: String(_curDraft.name || "").trim(), bot_type: _curDraft.bot_type,
      token: _curDraft.token, api_base: _curDraft.api_base, proxy: _curDraft.proxy,
      avatar: _curDraft.avatar || "", graph: JSON.parse(JSON.stringify(tgbGraph())),
      canvases: _saveCanvases,
    };
    tgbApi("/api/tgbot/bots/" + encodeURIComponent(_curDraft.id), _saveBody, "PUT")
      .then(function (res) {
        TGB._switchSaving = false;
        if (!res || !res.ok) {
          toast(tgbErr(res && res.error, "切换前保存失败，已取消切换"), "err");
          tgbSyncSelect();
          return;
        }
        TGB.dirty = false;
        const _oldBot = tgbBotById(_curDraft.id);
        if (_oldBot) {
          _oldBot.graph = _saveBody.graph;
          _oldBot.canvases = _saveCanvases;
          if (_saveBody.name) _oldBot.name = _saveBody.name;
          _oldBot.has_token = !!((res.bot && res.bot.has_token) || _oldBot.has_token);
        }
        toast("已自动保存「" + (_saveBody.name || _curDraft.name || "当前 Bot") + "」", "ok");
        tgbSelectBot(id, keepUndo);
      }).catch(function () {
        TGB._switchSaving = false;
        toast("切换前保存失败，已取消切换", "err");
        tgbSyncSelect();
      });
    return;
  }
  TGB.currentId = id || "";
  tgbNfRealClear();
  try { localStorage.setItem("ide.tgbot.currentBot", TGB.currentId); } catch (_) {}
  TGB.selectedId = "";
  TGB.selectedIds = [];
  TGB.selectedEdge = "";
  TGB.lastVerifyErr = "";
  tgbDragStateClean();
  tgbCSearchReset();
  tgbFlowClear();
  tgbSimClearTimers();
  TGB.simMsgs = [];
  const bot = tgbBotById(id);
  if (bot) {
    const _canvases = tgbDraftCanvases(bot);
    const _remember = TGB.canvasByBot[bot.id] || "";
    const _cur = _canvases.find(function (c) { return c.id === _remember; }) || _canvases[0];
    TGB.draft = {
      id: bot.id, name: bot.name, bot_type: bot.bot_type, token: bot.token || "",
      has_token: !!bot.has_token,
      api_base: bot.api_base || "https://api.telegram.org", proxy: bot.proxy || "",
      avatar: bot.avatar || "", enabled: !!bot.enabled,
      canvases: _canvases, canvasId: _cur.id, graph: _cur.graph,
    };
  } else {
    const _empty = { nodes: [], edges: [] };
    TGB.draft = { id: "", name: "", bot_type: "flow", token: "", has_token: false,
      api_base: "https://api.telegram.org", proxy: "", enabled: false,
      canvases: [{ id: "main", name: "主画布", graph: _empty }], canvasId: "main", graph: _empty };
  }
  TGB.dirty = false;
  tgbAiHistLoadForBot(id || "");   // 切 Bot 时载入该 Bot 自己的 AI 对话记录
  if (keepUndo) { TGB.undoBase = tgbGraphSnap(); TGB.undoMergeKey = ""; tgbSyncUndoButtons(); }
  else tgbUndoReset();
  tgbRenderSide();
  tgbSyncSelect();
  tgbRenderApp();
  if (id && $("tgbLogsPane")) tgbLoadLogs(id);
  if (id && TGB.bottomTab === "msgs") tgbLoadMsgs(id);
  if (id && TGB.bottomTab === "saved") tgbLoadSaved(id);
  if (id && TGB.bottomTab === "users") tgbLoadUsers(id);
  if (id && TGB.bottomTab === "db") tgbLoadDb(id);
  if (id && TGB.bottomTab === "vars") tgbLoadVars(id);
  else tgbVarsPrefetch(id || "");
  if (id) tgbLoadBotTables(id);
  else { TGB.botTables = []; TGB.botTablesBot = ""; }
  tgbRefreshMsgBadge();
}

function tgbSyncSelect() {
  const sel = $("tgbBotSelect");
  if (!sel) return;
  if (!TGB.bots.length) {
    sel.innerHTML = '<option value="">（暂无 Bot，请先新建）</option>';
    return;
  }
  sel.innerHTML = TGB.bots.map(function (b) {
    const t = tgbTypeInfo(b.bot_type);
    return '<option value="' + tgbEsc(b.id) + '">' + tgbEsc(t.icon ? "" : "") +
      tgbEsc(b.name) + " · " + tgbEsc(t.name) + "</option>";
  }).join("");
  if (tgbBotById(TGB.currentId)) sel.value = TGB.currentId;
}
function tgbRenderCanvasOptions() {
  const sel = $("tgbCanvasSelect");
  if (!sel) return;
  const d = TGB.draft;
  const list = d ? tgbCanvasEnsure() : [];
  const cur = d ? (list.find(function (c) { return c.id === d.canvasId; }) || list[0]) : null;
  sel.innerHTML = list.map(function (c, i) {
    return '<option value="' + tgbEsc(c.id) + '">画布 ' + (i + 1) + ' · ' + tgbEsc(c.name) + "</option>";
  }).join("");
  if (cur) sel.value = cur.id;
  sel.title = list.length > 1
    ? "共 " + list.length + " 个画布：事件按画布顺序依次匹配，首个命中的画布执行"
    : "当前 Bot 只有 1 个画布，点击右侧「新建画布」可添加";
  const del = $("tgbCanvasDel");
  if (del) del.style.display = list.length > 1 ? "" : "none";
}
/* 功能卡片二级分类：主分组 -> 子分类（key / 名称 / 图标） */
const TGB_CAT_TREE = {
  trigger: [
    ["msg", "消息与命令", "bi-chat-dots"],
    ["button", "按钮交互", "bi-hand-index-thumb"],
    ["member", "群组事件", "bi-people"],
    ["external", "外部入口", "bi-globe2"],
    ["other", "其他", "bi-grid"],
  ],
  logic: [
    ["cond", "条件与时间", "bi-bezier2"],
    ["var", "变量处理", "bi-braces"],
    ["flow", "流程控制", "bi-hourglass-split"],
    ["other", "其他", "bi-grid"],
  ],
  action: [
    ["send", "消息发送", "bi-send"],
    ["media", "媒体与位置", "bi-images"],
    ["interact", "互动与抽奖", "bi-gift"],
    ["groupmgr", "群组管理", "bi-shield-lock"],
    ["content", "媒体库管理", "bi-collection-play"],
    ["data", "数据与存储", "bi-database"],
    ["ai", "AI 与集成", "bi-stars"],
    ["code", "代码与扩展", "bi-code-slash"],
    ["other", "其他", "bi-grid"],
  ],
};
/* 卡片类型 -> 主分组:子分类（后端 meta 若已带 cat 字段则优先使用后端值） */
const TGB_CAT_TYPE_SUB = {
  "trigger.command": "trigger:msg", "trigger.message": "trigger:msg",
  "trigger.edited_message": "trigger:msg", "trigger.media": "trigger:msg",
  "trigger.channel_post": "trigger:msg",
  "trigger.edited_channel_post": "trigger:msg",
  "trigger.business_connection": "trigger:msg",
  "trigger.business_message": "trigger:msg",
  "trigger.edited_business_message": "trigger:msg",
  "trigger.deleted_business_messages": "trigger:msg",
  "trigger.callback": "trigger:button",
  "trigger.newmember": "trigger:member", "trigger.join_request": "trigger:member",
  "trigger.left_member": "trigger:member",
  "trigger.chat_member": "trigger:member", "trigger.my_chat_member": "trigger:member",
  "trigger.chat_change": "trigger:member", "trigger.pinned_message": "trigger:member",
  "trigger.group_migrate": "trigger:member", "trigger.video_chat": "trigger:member",
  "trigger.forum_topic": "trigger:member",
  "trigger.inline_query": "trigger:button", "trigger.chosen_inline_result": "trigger:button",
  "trigger.poll_answer": "trigger:button", "trigger.message_reaction": "trigger:button",
  "trigger.web_app_data": "trigger:button", "trigger.users_shared": "trigger:button",
  "trigger.chat_shared": "trigger:button", "trigger.pre_checkout_query": "trigger:button",
  "trigger.shipping_query": "trigger:button",
  "trigger.message_reaction_count": "trigger:button",
  "trigger.poll": "trigger:button",
  "trigger.purchased_paid_media": "trigger:button",
  "trigger.chat_boost": "trigger:member",
  "trigger.removed_chat_boost": "trigger:member",
  "trigger.webhook": "trigger:external",
  "logic.condition": "logic:cond", "logic.timewindow": "logic:cond",
  "logic.random": "logic:cond", "logic.combo": "logic:cond",
  "logic.setvar": "logic:var", "logic.extract": "logic:var",
  "logic.math": "logic:var", "logic.randomin": "logic:var",
  "logic.textop": "logic:var", "logic.timecalc": "logic:var",
  "logic.jget": "logic:var",
  "logic.delay": "logic:flow", "logic.loop": "logic:flow",
  "logic.break": "logic:flow", "logic.array": "logic:var",
  "action.reply": "action:send", "action.keyboard": "action:send",
  "action.setmenu": "action:send", "action.edit_message": "action:send",
  "action.delete_message": "action:send", "action.answer_callback": "action:send",
  "action.forward": "action:send", "action.pin_message": "action:send",
  "action.chataction": "action:send",
  "action.copy_message": "action:send", "action.edit_caption": "action:send",
  "action.photo": "action:media", "action.video": "action:media",
  "action.audio": "action:media", "action.document": "action:media",
  "action.location": "action:media", "action.contact": "action:media",
  "action.voice": "action:media", "action.sticker": "action:media",
  "action.venue": "action:media",
  "action.poll": "action:interact", "action.lottery": "action:interact",
  "action.lottery_setup": "action:interact",
  "action.answer_inline": "action:interact", "action.react": "action:interact",
  "action.stop_poll": "action:interact", "action.quiz": "action:interact",
  "action.dice": "action:interact", "action.pre_checkout": "action:interact",
  "action.member_manage": "action:groupmgr", "action.group_settings": "action:groupmgr",
  "action.group_members": "action:groupmgr",
  "action.channel_manage": "action:groupmgr", "action.chat_info": "action:groupmgr",
  "action.user_manage": "action:groupmgr",
  "action.forum_topic": "action:groupmgr", "action.purge_messages": "action:groupmgr",
  "action.invite_link": "action:groupmgr", "action.leave_chat": "action:groupmgr",
  "action.announce": "action:groupmgr", "action.announce_media": "action:groupmgr",
  "action.chat_picker": "action:groupmgr",
  "action.input": "action:interact",
  "action.media_nav": "action:content", "action.video_manage": "action:content",
  "action.media_stats": "action:content",
  "action.save_message": "action:data", "action.save_custom": "action:data",
  "action.save_db": "action:data", "action.query_messages": "action:data",
  "action.query_logs": "action:data", "action.db_query": "action:data",
  "action.data_stats": "action:data", "action.create_table": "action:data",
  "action.log": "action:data",
  "action.ai": "action:ai", "action.http": "action:ai",
  "action.json": "action:ai", "action.template": "action:ai",
  "action.translate": "action:ai",
  "action.code": "action:code",
};
function tgbNodeCat(n) {
  const hit = String(TGB_CAT_TYPE_SUB[n.type] || "").split(":");
  const grp = TGB_CAT_TREE[n.group] ? n.group : (TGB_CAT_TREE[hit[0]] ? hit[0] : "action");
  const subs = TGB_CAT_TREE[grp];
  const sub = n.cat && subs.some(function (x) { return x[0] === n.cat; })
    ? n.cat
    : (subs.some(function (x) { return x[0] === hit[1]; }) ? hit[1] : "other");
  return { group: grp, sub: sub };
}
function tgbCatSubMeta(grp, sub) {
  const hit = (TGB_CAT_TREE[grp] || []).find(function (x) { return x[0] === sub; });
  return hit ? { key: hit[0], name: hit[1], icon: hit[2] } : { key: "other", name: "其他", icon: "bi-grid" };
}
function tgbCatMatch(n, kw) {
  if (!kw) return true;
  const c = tgbNodeCat(n);
  return (String(n.name || "") + " " + String(n.desc || "") + " " + String(n.type || "") +
    " " + tgbCatSubMeta(c.group, c.sub).name).toLowerCase().indexOf(kw) >= 0;
}
function tgbRenderPalette() {
  const pal = $("tgbPalList");
  if (!pal) return;
  const kw = (TGB.palKeyword || "").trim().toLowerCase();
  const groups = [["trigger", "触发器"], ["logic", "逻辑控制"], ["action", "动作节点"]];
  const nodes = (TGB.meta.nodes || []).filter(function (n) { return tgbCatMatch(n, kw); });
  pal.innerHTML = groups.map(function (g) {
    return (TGB_CAT_TREE[g[0]] || []).map(function (s) {
      const items = nodes.filter(function (n) {
        const c = tgbNodeCat(n);
        return c.group === g[0] && c.sub === s[0];
      });
      if (!items.length) return "";
      return '<div class="tgb-pal-title"><i class="bi ' + s[2] + '"></i> ' + g[1] + " · " + s[1] +
        "（" + items.length + "）</div>" + items.map(function (n) {
          return '<div class="tgb-pal-item" data-type="' + tgbEsc(n.type) +
            '" title="' + tgbEsc(n.desc) + " · 拖到画布或直接单击添加" +
            '" style="--tgb-color:' + tgbEsc(n.color) + '">' +
            '<span class="tgb-pal-ic"><i class="bi ' + tgbEsc(n.icon) + '"></i></span>' +
            '<span class="tgb-pal-tx"><b>' + tgbEsc(n.name) + "</b><small>" +
            tgbEsc(n.desc) + "</small></span></div>";
        }).join("");
    }).join("");
  }).join("");
}

/* ---------------- 全部功能卡片大悬浮框（搜索栏右侧图标按钮打开） ---------------- */
const TGB_CAT_GROUPS = [["", "全部"], ["trigger", "触发器"], ["logic", "逻辑控制"], ["action", "动作节点"]];
function tgbCatalogBox() {
  let el = $("tgbCatalogFloat");
  if (!el) {
    el = document.createElement("div");
    el.id = "tgbCatalogFloat";
    el.className = "tgb-node-float tgb-catalog-float";
    el.style.display = "none";
    (document.body || document.documentElement).appendChild(el);
    let dragging = null;
    el.addEventListener("mousedown", function (e) {
      const it = e.target.closest(".tgb-cat-item");
      if (it && e.button === 0) {
        e.preventDefault();
        TGB.palDrag = { type: it.dataset.type, sx: e.clientX, sy: e.clientY, started: false, fromCatalog: true };
        return;
      }
      if (!e.target.closest("#tgbCatHd") || e.target.closest("button") || e.target.closest("input")) return;
      const r = el.getBoundingClientRect();
      dragging = { dx: e.clientX - r.left, dy: e.clientY - r.top };
      e.preventDefault();
    });
    document.addEventListener("mousemove", function (e) {
      if (!dragging) return;
      el.style.left = Math.max(0, Math.min(e.clientX - dragging.dx, window.innerWidth - 120)) + "px";
      el.style.top = Math.max(0, Math.min(e.clientY - dragging.dy, window.innerHeight - 40)) + "px";
    });
    document.addEventListener("mouseup", function () {
      if (!dragging) return;
      dragging = null;
      const r = el.getBoundingClientRect();
      TGB.catalogPos = { left: Math.round(r.left), top: Math.round(r.top) };
    });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && TGB.catalogOpen && !TGB.kbViz) {
        e.preventDefault(); tgbCatalogClose();
      }
    });
    el.addEventListener("click", function (e) {
      if (e.target.closest("#tgbCatClose") || e.target.closest("#tgbCatDone")) { tgbCatalogClose(); return; }
      const tab = e.target.closest(".tgb-cat-tab");
      if (tab) {
        TGB.catGroup = tab.dataset.g || "";
        TGB.catSub = "";
        tgbCatalogRender();
        return;
      }
      const sub = e.target.closest(".tgb-cat-sub");
      if (sub) {
        TGB.catSub = sub.dataset.s || "";
        tgbCatalogRender();
        return;
      }
    });
    el.addEventListener("input", function (e) {
      if (e.target.id === "tgbCatSearch") { TGB.catKeyword = e.target.value || ""; tgbCatalogRender(); }
    });
  }
  return el;
}
function tgbCatalogOpen() {
  const el = tgbCatalogBox();
  const all = (TGB.meta && TGB.meta.nodes) || [];
  el.innerHTML =
    '<div class="tgb-nf-hd" id="tgbCatHd">' +
      '<span class="tgb-nf-ico" style="background:rgba(82,182,255,.18);color:#52b6ff"><i class="bi bi-grid-3x3-gap"></i></span>' +
      '<div class="tgb-nf-hd-tx"><span class="tgb-nf-title">全部功能卡片</span>' +
        '<span class="tgb-nf-sub">共 ' + all.length + ' 张卡片 · 单击或拖入画布即可添加</span></div>' +
      '<span class="tgb-nf-tip"><i class="bi bi-arrows-move"></i> 拖动移动 · 右下角缩放</span>' +
      '<button class="tgb-nf-x" id="tgbCatClose" title="关闭"><i class="bi bi-x-lg"></i></button>' +
    '</div>' +
    '<div class="tgb-cat-tools">' +
      '<div class="tgb-cat-tabs">' + TGB_CAT_GROUPS.map(function (g) {
        return '<button class="tgb-cat-tab' + ((TGB.catGroup || "") === g[0] ? " active" : "") + '" data-g="' + g[0] + '">' + g[1] + '</button>';
      }).join("") + '</div>' +
      '<input class="tgb-cat-search" id="tgbCatSearch" type="text" placeholder="搜索卡片名称 / 分类 / 说明 / 类型…"' +
        ' value="' + tgbEsc(TGB.catKeyword || "") + '" autocomplete="off">' +
      '<span class="tgb-cat-count" id="tgbCatCount"></span>' +
    '</div>' +
    '<div class="tgb-cat-subs" id="tgbCatSubs" style="display:none"></div>' +
    '<div class="tgb-cat-body scroll-thin" id="tgbCatBody"></div>' +
    '<div class="tgb-nf-foot"><span class="tgb-nf-desc">按 Esc 关闭 · 支持单击快速添加与鼠标拖拽定位</span>' +
      '<button class="tgb-btn primary" id="tgbCatDone"><i class="bi bi-check-lg"></i> 完成</button></div>';
  el.style.display = "flex";
  if (TGB.catalogPos) {
    el.style.left = Math.max(0, Math.min(TGB.catalogPos.left, window.innerWidth - 120)) + "px";
    el.style.top = Math.max(0, Math.min(TGB.catalogPos.top, window.innerHeight - 40)) + "px";
  } else {
    const w = Math.min(1040, window.innerWidth - 60), h = Math.min(680, window.innerHeight - 60);
    el.style.width = w + "px";
    el.style.height = h + "px";
    el.style.left = Math.max(16, Math.round((window.innerWidth - w) / 2)) + "px";
    el.style.top = Math.max(16, Math.round((window.innerHeight - h) / 2)) + "px";
    TGB.catalogPos = { left: parseInt(el.style.left, 10), top: parseInt(el.style.top, 10) };
  }
  TGB.catalogOpen = true;
  tgbCatalogRender();
}
function tgbCatalogClose() {
  const el = $("tgbCatalogFloat");
  if (el) el.style.display = "none";
  TGB.catalogOpen = false;
}
function tgbCatalogRender() {
  const body = $("tgbCatBody");
  if (!body) return;
  const kw = (TGB.catKeyword || "").trim().toLowerCase();
  const grp = TGB.catGroup || "";
  const subSel = TGB.catSub || "";
  const box = $("tgbCatalogFloat");
  if (box) box.querySelectorAll(".tgb-cat-tab").forEach(function (b) {
    b.classList.toggle("active", (b.dataset.g || "") === grp);
  });
  const groups = [["trigger", "触发器"], ["logic", "逻辑控制"], ["action", "动作节点"]];
  const all = (TGB.meta && TGB.meta.nodes) || [];
  const matched = all.filter(function (n) { return tgbCatMatch(n, kw); });

  const subsEl = $("tgbCatSubs");
  if (subsEl) {
    if (!grp) {
      subsEl.style.display = "none";
      subsEl.innerHTML = "";
    } else {
      const inGrp = matched.filter(function (n) { return tgbNodeCat(n).group === grp; });
      const chips = ['<button class="tgb-cat-sub' + (subSel ? "" : " active") +
        '" data-s="">全部 <em>' + inGrp.length + '</em></button>'];
      (TGB_CAT_TREE[grp] || []).forEach(function (s) {
        const cnt = inGrp.filter(function (n) { return tgbNodeCat(n).sub === s[0]; }).length;
        if (!cnt && s[0] !== subSel) return;
        chips.push('<button class="tgb-cat-sub' + (subSel === s[0] ? " active" : "") + '" data-s="' + s[0] + '">' +
          '<i class="bi ' + s[2] + '"></i> ' + s[1] + ' <em>' + cnt + '</em></button>');
      });
      subsEl.style.display = "flex";
      subsEl.innerHTML = chips.join("");
    }
  }

  let shown = 0;
  const html = groups.map(function (g) {
    if (grp && grp !== g[0]) return "";
    return (TGB_CAT_TREE[g[0]] || []).map(function (s) {
      if (subSel && subSel !== s[0]) return "";
      const items = matched.filter(function (n) {
        const c = tgbNodeCat(n);
        return c.group === g[0] && c.sub === s[0];
      });
      if (!items.length) return "";
      shown += items.length;
      return '<div class="tgb-cat-group"><div class="tgb-cat-group-hd"><i class="bi ' + s[2] + '"></i> ' +
        g[1] + ' · ' + s[1] + '<span>' + items.length + ' 张</span></div><div class="tgb-cat-grid">' + items.map(function (n) {
        return '<div class="tgb-cat-item" data-type="' + tgbEsc(n.type) + '"' +
          ' title="单击或拖入画布添加：' + tgbEsc(n.name) + '"' +
          ' style="--tgb-color:' + tgbEsc(n.color) + '">' +
          '<span class="tgb-cat-ic"><i class="bi ' + tgbEsc(n.icon) + '"></i></span>' +
          '<span class="tgb-cat-tx"><b>' + tgbEsc(n.name) + '</b><small>' + tgbEsc(n.desc) + '</small>' +
          '<code>' + tgbEsc(n.type) + '</code></span>' +
          '<span class="tgb-cat-add"><i class="bi bi-plus-lg"></i></span></div>';
      }).join("") + '</div></div>';
    }).join("");
  }).join("");
  body.innerHTML = html || '<div class="tgb-cat-empty"><i class="bi bi-search"></i> 没有匹配的卡片</div>';
  const cnt = $("tgbCatCount");
  if (cnt) cnt.textContent = "显示 " + shown + " / " + all.length + " 张";
}

/* ---------------- 全部模板大悬浮框（按分类展示 · 支持自定义分类） ---------------- */
const TGB_TPL_STORE_KEY = "ide.tgbot.tplCats";
function tgbTplStoreRead() {
  const st = { custom: [], assign: {} };
  try {
    const raw = localStorage.getItem(TGB_TPL_STORE_KEY);
    if (raw) {
      const p = JSON.parse(raw);
      if (p && Array.isArray(p.custom)) {
        st.custom = p.custom.filter(function (x) {
          return x && typeof x.key === "string" && typeof x.name === "string" && x.key && x.name;
        }).map(function (x) { return { key: x.key, name: x.name }; });
      }
      if (p && p.assign && typeof p.assign === "object") {
        Object.keys(p.assign).forEach(function (k) {
          if (typeof p.assign[k] === "string") st.assign[k] = p.assign[k];
        });
      }
    }
  } catch (_) {}
  return st;
}
function tgbTplStoreWrite(st) {
  try { localStorage.setItem(TGB_TPL_STORE_KEY, JSON.stringify(st)); } catch (_) {}
}
function tgbTplCatList(st) {
  st = st || tgbTplStoreRead();
  const cats = [
    { key: "base", name: "基础机器人类型", icon: "bi-robot", builtin: true },
    { key: "test", name: "测试机器人", icon: "bi-bug", builtin: true },
  ];
  (st.custom || []).forEach(function (c) {
    cats.push({ key: c.key, name: c.name, icon: "bi-folder", custom: true });
  });
  return cats;
}
function tgbTplCatKey(t, st, cats) {
  st = st || tgbTplStoreRead();
  cats = cats || tgbTplCatList(st);
  const k = st.assign && st.assign[t.id];
  if (k && cats.some(function (c) { return c.key === k; })) return k;
  return t.group === "test" ? "test" : "base";
}
function tgbTplStats(tid) {
  const tpl = (TGB.meta && TGB.meta.templates || {})[tid];
  if (!tpl || !Array.isArray(tpl.nodes)) return null;
  return { nodes: tpl.nodes.length, edges: Array.isArray(tpl.edges) ? tpl.edges.length : 0 };
}
function tgbTplBox() {
  let el = $("tgbTplFloat");
  if (!el) {
    el = document.createElement("div");
    el.id = "tgbTplFloat";
    el.className = "tgb-node-float tgb-tpl-float";
    el.style.display = "none";
    (document.body || document.documentElement).appendChild(el);
    let dragging = null;
    let tplDrag = null;
    let tplJustDragged = false;
    el.addEventListener("mousedown", function (e) {
      if (e.button !== 0) return;
      const item = e.target.closest(".tgb-tpl-item");
      if (item) {
        const b = item.querySelector(".tgb-cat-tx b");
        tplDrag = { tid: item.dataset.t || "", name: b ? b.textContent : "模板",
          sx: e.clientX, sy: e.clientY, started: false, itemEl: item,
          ghost: null, target: null, allTab: false };
        e.preventDefault();
        return;
      }
      if (!e.target.closest("#tgbTplFloatHd") || e.target.closest("button") || e.target.closest("input")) return;
      const r = el.getBoundingClientRect();
      dragging = { dx: e.clientX - r.left, dy: e.clientY - r.top };
      e.preventDefault();
    });
    document.addEventListener("mousemove", function (e) {
      if (dragging) {
        el.style.left = Math.max(0, Math.min(e.clientX - dragging.dx, window.innerWidth - 120)) + "px";
        el.style.top = Math.max(0, Math.min(e.clientY - dragging.dy, window.innerHeight - 40)) + "px";
        return;
      }
      if (!tplDrag) return;
      const d = tplDrag;
      if (!d.started) {
        if (Math.abs(e.clientX - d.sx) < 5 && Math.abs(e.clientY - d.sy) < 5) return;
        d.started = true;
        const g = document.createElement("div");
        g.className = "tgb-tpl-ghost";
        g.innerHTML = '<i class="bi bi-collection"></i><span>' + tgbEsc(d.name) +
          '</span><small>拖到分类标签归类</small>';
        document.body.appendChild(g);
        d.ghost = g;
        if (d.itemEl) d.itemEl.classList.add("tgb-tpl-dragging");
      }
      d.ghost.style.left = (e.clientX + 12) + "px";
      d.ghost.style.top = (e.clientY + 12) + "px";
      const under = document.elementFromPoint(e.clientX, e.clientY);
      const tab = under && under.closest ? under.closest(".tgb-tpl-tab") : null;
      let target = null;
      let allTab = false;
      if (tab) {
        if (tab.dataset.c) target = { el: tab, cat: tab.dataset.c };
        else allTab = true;
      } else {
        const grp = under && under.closest ? under.closest(".tgb-tpl-group") : null;
        if (grp && grp.dataset.cat) target = { el: grp, cat: grp.dataset.cat };
      }
      d.target = target; d.allTab = allTab;
      el.querySelectorAll(".tgb-tpl-drop-on").forEach(function (x) { x.classList.remove("tgb-tpl-drop-on"); });
      if (target) target.el.classList.add("tgb-tpl-drop-on");
    });
    document.addEventListener("mouseup", function () {
      if (dragging) {
        dragging = null;
        const r = el.getBoundingClientRect();
        TGB.tplPos = { left: Math.round(r.left), top: Math.round(r.top) };
        return;
      }
      if (!tplDrag) return;
      const d = tplDrag;
      tplDrag = null;
      if (!d.started) return;
      tplJustDragged = true;
      setTimeout(function () { tplJustDragged = false; }, 250);
      if (d.ghost && d.ghost.parentNode) d.ghost.parentNode.removeChild(d.ghost);
      if (d.itemEl) d.itemEl.classList.remove("tgb-tpl-dragging");
      el.querySelectorAll(".tgb-tpl-drop-on").forEach(function (x) { x.classList.remove("tgb-tpl-drop-on"); });
      if (d.target) {
        if (d.target.el.classList.contains("tgb-tpl-tab")) TGB.tplCat = d.target.cat;
        tgbTplAssign(d.tid, d.target.cat);
      } else if (d.allTab) {
        toast("请拖到具体的分类标签上（不能拖到「全部」）", "err");
      } else {
        toast("请把模板卡片拖到上方的分类标签或分类分组上完成归类", "err");
      }
    });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && TGB.tplOpen && !TGB.kbViz) {
        e.preventDefault(); tgbTplClose();
      }
    });
    el.addEventListener("click", function (e) {
      if (tplJustDragged) { tplJustDragged = false; return; }
      if (e.target.closest("#tgbTplClose") || e.target.closest("#tgbTplDone")) { tgbTplClose(); return; }
      if (e.target.closest("#tgbTplAddCatBtn")) {
        const row = $("tgbTplNewCatRow");
        if (row) {
          row.style.display = row.style.display === "none" ? "flex" : "none";
          if (row.style.display !== "none") { const i = $("tgbTplNewCatName"); if (i) { i.value = ""; i.focus(); } }
        }
        return;
      }
      if (e.target.closest("#tgbTplNewCatOk")) { tgbTplAddCat(); return; }
      if (e.target.closest("#tgbTplNewCatCancel")) {
        const row = $("tgbTplNewCatRow");
        if (row) row.style.display = "none";
        return;
      }
      const del = e.target.closest(".tgb-tpl-cat-del");
      if (del) { tgbTplDelCat(del.dataset.delcat || ""); return; }
      const tab = e.target.closest(".tgb-tpl-tab");
      if (tab) {
        TGB.tplCat = tab.dataset.c || "";
        tgbTplRender();
        return;
      }
      const item = e.target.closest(".tgb-tpl-item");
      if (item) tgbTplApply(item.dataset.t || "");
    });
    el.addEventListener("input", function (e) {
      if (e.target.id === "tgbTplSearch") { TGB.tplKeyword = e.target.value || ""; tgbTplRender(); }
    });
    el.addEventListener("keydown", function (e) {
      if (e.target.id === "tgbTplNewCatName" && e.key === "Enter") {
        e.preventDefault(); tgbTplAddCat();
      }
    });
  }
  return el;
}
function tgbTplOpen() {
  const el = tgbTplBox();
  const all = (TGB.meta && TGB.meta.bot_types) || [];
  el.innerHTML =
    '<div class="tgb-nf-hd" id="tgbTplFloatHd">' +
      '<span class="tgb-nf-ico" style="background:rgba(167,139,250,.18);color:#a78bfa"><i class="bi bi-collection"></i></span>' +
      '<div class="tgb-nf-hd-tx"><span class="tgb-nf-title">全部模板</span>' +
        '<span class="tgb-nf-sub">共 ' + all.length + ' 个模板 · 单击卡片应用 · 拖动卡片到分类标签归类</span></div>' +
      '<span class="tgb-nf-tip"><i class="bi bi-arrows-move"></i> 拖动移动 · 右下角缩放</span>' +
      '<button class="tgb-nf-x" id="tgbTplClose" title="关闭"><i class="bi bi-x-lg"></i></button>' +
    '</div>' +
    '<div class="tgb-cat-tools tgb-tpl-tools">' +
      '<div class="tgb-cat-tabs tgb-tpl-tabs" id="tgbTplTabs"></div>' +
      '<input class="tgb-cat-search" id="tgbTplSearch" type="text" placeholder="搜索模板名称 / 分类 / 说明 / 类型…"' +
        ' value="' + tgbEsc(TGB.tplKeyword || "") + '" autocomplete="off">' +
      '<button class="tgb-tpl-addcat" id="tgbTplAddCatBtn" title="新建自定义分类"><i class="bi bi-folder-plus"></i> 新建分类</button>' +
      '<span class="tgb-cat-count" id="tgbTplCount"></span>' +
    '</div>' +
    '<div class="tgb-tpl-newcat-row" id="tgbTplNewCatRow" style="display:none">' +
      '<span class="tgb-tpl-newcat-label"><i class="bi bi-folder-plus"></i> 新分类名称</span>' +
      '<input class="tgb-cat-search tgb-tpl-newcat-input" id="tgbTplNewCatName" type="text" maxlength="16"' +
        ' placeholder="例如：客服机器人 / 群运营 / 个人工具（最多 16 字）" autocomplete="off">' +
      '<button class="tgb-btn primary" id="tgbTplNewCatOk"><i class="bi bi-check-lg"></i> 添加分类</button>' +
      '<button class="tgb-btn" id="tgbTplNewCatCancel">取消</button>' +
    '</div>' +
    '<div class="tgb-cat-body scroll-thin" id="tgbTplBody"></div>' +
    '<div class="tgb-nf-foot"><span class="tgb-nf-desc">拖动模板卡片到分类标签或分类分组即可归类 · 删除自定义分类后其中模板自动回到默认分类 · Esc 关闭</span>' +
      '<button class="tgb-btn primary" id="tgbTplDone"><i class="bi bi-check-lg"></i> 完成</button></div>';
  el.style.display = "flex";
  if (TGB.tplPos) {
    el.style.left = Math.max(0, Math.min(TGB.tplPos.left, window.innerWidth - 120)) + "px";
    el.style.top = Math.max(0, Math.min(TGB.tplPos.top, window.innerHeight - 40)) + "px";
  } else {
    const w = Math.min(1120, window.innerWidth - 60), h = Math.min(760, window.innerHeight - 60);
    el.style.width = w + "px";
    el.style.height = h + "px";
    el.style.left = Math.max(16, Math.round((window.innerWidth - w) / 2)) + "px";
    el.style.top = Math.max(16, Math.round((window.innerHeight - h) / 2)) + "px";
    TGB.tplPos = { left: parseInt(el.style.left, 10), top: parseInt(el.style.top, 10) };
  }
  const row = $("tgbTplNewCatRow");
  if (row) row.style.display = "none";
  TGB.tplOpen = true;
  tgbTplRender();
}
function tgbTplClose() {
  const el = $("tgbTplFloat");
  if (el) el.style.display = "none";
  TGB.tplOpen = false;
}
function tgbTplAddCat() {
  const inp = $("tgbTplNewCatName");
  const name = (inp ? inp.value : "").trim().replace(/\s+/g, " ");
  if (!name) { toast("请输入新分类名称", "err"); if (inp) inp.focus(); return; }
  if (Array.from(name).length > 16) { toast("分类名称最多 16 个字", "err"); if (inp) inp.focus(); return; }
  const st = tgbTplStoreRead();
  const low = name.toLowerCase();
  if (tgbTplCatList(st).some(function (c) { return c.name.toLowerCase() === low; })) {
    toast("已存在同名分类「" + name + "」", "err"); if (inp) inp.focus(); return;
  }
  const key = "c" + Date.now().toString(36) + Math.floor(Math.random() * 1296).toString(36);
  st.custom.push({ key: key, name: name });
  tgbTplStoreWrite(st);
  if (inp) inp.value = "";
  const row = $("tgbTplNewCatRow");
  if (row) row.style.display = "none";
  tgbTplRender();
  toast("已添加分类「" + name + "」，把模板卡片拖到上方该分类标签即可归入", "ok");
}
function tgbTplDelCat(key) {
  if (!key) return;
  const st = tgbTplStoreRead();
  const hit = st.custom.find(function (c) { return c.key === key; });
  if (!hit) return;
  st.custom = st.custom.filter(function (c) { return c.key !== key; });
  Object.keys(st.assign).forEach(function (k) { if (st.assign[k] === key) delete st.assign[k]; });
  tgbTplStoreWrite(st);
  if (TGB.tplCat === key) TGB.tplCat = "";
  tgbTplRender();
  toast("已删除分类「" + hit.name + "」，其中模板已回到默认分类", "ok");
}
function tgbTplAssign(tid, cat) {
  const all = (TGB.meta && TGB.meta.bot_types) || [];
  const t = all.find(function (x) { return x.id === tid; });
  if (!t) return;
  const st = tgbTplStoreRead();
  const cats = tgbTplCatList(st);
  const hit = cats.find(function (c) { return c.key === cat; });
  if (!hit) return;
  st.assign[tid] = cat;
  tgbTplStoreWrite(st);
  tgbTplRender();
  toast("已将模板「" + t.name + "」归入分类「" + hit.name + "」", "ok");
}
function tgbTplApply(tid) {
  if (!tid) return;
  if (!TGB.draft) { toast("请先打开或新建一个 Bot", "err"); return; }
  const all = (TGB.meta && TGB.meta.bot_types) || [];
  const info = all.find(function (x) { return x.id === tid; }) || tgbTypeInfo(tid);
  const tpl = (TGB.meta && TGB.meta.templates || {})[tid];
  if (!tpl || !Array.isArray(tpl.nodes)) {
    toast("该模板暂无节点图数据，请重启后端刷新模板后重试", "err");
    return;
  }
  TGB.draft.bot_type = tid;
  const _cid = (tgbCanvasCurrent() || {}).id || "main";
  tgbSetGraph(tgbCanvasRekey(tpl, _cid));
  TGB.selectedId = ""; TGB.selectedIds = []; TGB.selectedEdge = "";
  TGB.panX = 0; TGB.panY = 0; TGB.scale = 1;
  tgbRenderApp();
  tgbMarkDirty();
  toast("已应用「" + info.name + "」模板到当前画布，可继续拖动编辑或 Ctrl+Z 撤销", "ok");
  tgbTplClose();
}
function tgbTplRender() {
  const all = (TGB.meta && TGB.meta.bot_types) || [];
  const st = tgbTplStoreRead();
  const cats = tgbTplCatList(st);
  if (TGB.tplCat && !cats.some(function (c) { return c.key === TGB.tplCat; })) TGB.tplCat = "";
  const selCat = TGB.tplCat || "";
  const kw = (TGB.tplKeyword || "").trim().toLowerCase();
  const catOf = function (t) { return tgbTplCatKey(t, st, cats); };
  const catByKey = function (k) { return cats.find(function (c) { return c.key === k; }) || cats[0]; };
  const match = function (t) {
    if (!kw) return true;
    const c = catByKey(catOf(t));
    return [t.name, t.desc, t.id, c.name].some(function (v) {
      return String(v == null ? "" : v).toLowerCase().indexOf(kw) >= 0;
    });
  };

  const tabsEl = $("tgbTplTabs");
  if (tabsEl) {
    const tabHtml = ['<button class="tgb-cat-tab tgb-tpl-tab' + (selCat ? "" : " active") +
      '" data-c=""><i class="bi bi-grid-3x3-gap"></i> 全部 <em>' + all.length + '</em></button>'];
    cats.forEach(function (c) {
      const n = all.filter(function (t) { return catOf(t) === c.key; }).length;
      tabHtml.push('<button class="tgb-cat-tab tgb-tpl-tab' + (selCat === c.key ? " active" : "") +
        '" data-c="' + tgbEsc(c.key) + '" title="' + tgbEsc(c.name) + '">' +
        '<i class="bi ' + tgbEsc(c.icon || "bi-folder") + '"></i> ' + tgbEsc(c.name) +
        ' <em>' + n + '</em>' +
        (c.custom ? '<span class="tgb-tpl-cat-del" data-delcat="' + tgbEsc(c.key) +
          '" title="删除自定义分类（模板回到默认分类）"><i class="bi bi-x"></i></span>' : "") +
        "</button>");
    });
    tabsEl.innerHTML = tabHtml.join("");
  }

  const body = $("tgbTplBody");
  if (!body) return;
  let shown = 0;
  const html = cats.filter(function (c) { return !selCat || c.key === selCat; }).map(function (c) {
    const items = all.filter(function (t) { return catOf(t) === c.key && match(t); });
    shown += items.length;
    if (!items.length) {
      if (kw) return "";
      if (!c.custom && selCat !== c.key) return "";
    }
    const cards = items.length ? '<div class="tgb-cat-grid">' + items.map(function (t) {
      const stat = tgbTplStats(t.id);
      return '<div class="tgb-cat-item tgb-tpl-item" data-t="' + tgbEsc(t.id) + '"' +
        ' title="单击应用「' + tgbEsc(t.name) + '」模板到当前 Bot 画布；按住拖动到分类标签可修改分类"' +
        ' style="--tgb-color:' + tgbEsc(t.color || "#52b6ff") + '">' +
        '<span class="tgb-cat-ic"><i class="bi ' + tgbEsc(t.icon || "bi-diagram-3") + '"></i></span>' +
        '<span class="tgb-cat-tx"><b>' + tgbEsc(t.name) + '</b><small>' + tgbEsc(t.desc || "") + '</small>' +
        '<span class="tgb-tpl-meta">' +
          (stat ? '<code>' + stat.nodes + ' 个节点</code><code>' + stat.edges + ' 条连线</code>'
                : '<code class="warn">无节点图数据</code>') +
          '<code>' + tgbEsc(t.id) + '</code></span>' +
        '</span>' +
        '<span class="tgb-cat-add"><i class="bi bi-play-fill"></i></span></div>';
    }).join("") + "</div>"
      : '<div class="tgb-tpl-empty-cat"><i class="bi bi-folder-plus"></i> 该分类暂无模板：先切换到「全部」或其它分类，再把模板卡片直接拖到上方「' +
        tgbEsc(c.name) + '」分类标签或本分组，即可归入这里。</div>';
    return '<div class="tgb-cat-group tgb-tpl-group" data-cat="' + tgbEsc(c.key) + '"><div class="tgb-cat-group-hd"><i class="bi ' +
      tgbEsc(c.icon || "bi-folder") + '"></i> ' + tgbEsc(c.name) +
      '<span>' + items.length + ' 个模板' + (c.custom ? " · 自定义分类" : "") + '</span></div>' + cards + '</div>';
  }).join("");
  body.innerHTML = html || ('<div class="tgb-cat-empty"><i class="bi bi-search"></i> ' +
    (kw ? "没有匹配的模板" : "该分类暂无模板") + '</div>');
  const cnt = $("tgbTplCount");
  if (cnt) cnt.textContent = "显示 " + shown + " / " + all.length + " 个";
}
function tgbRenderApp() {
  const d = TGB.draft;
  if (!d) return;
  const set = function (id, val) { const e = $(id); if (e && e.value !== val) e.value = val || ""; };
  set("tgbName", d.name);
  set("tgbToken", d.token);
  set("tgbApiBase", d.api_base);
  set("tgbProxy", d.proxy);
  set("tgbAvatar", d.avatar);
  tgbRenderCanvasOptions();
  const _sm = $("tgbSelectMode"); if (_sm) _sm.classList.toggle("on", !!TGB.selectMode);
  const _stg = $("tgbStage"); if (_stg) _stg.classList.toggle("select-mode", !!TGB.selectMode);
  const bs = $("tgbBotSelect"); if (bs && tgbBotById(d.id)) bs.value = d.id;
  tgbSyncTopToggle();
  const st = $("tgbStatus");
  if (st) {
    st.className = "tgb-status" + (TGB.dirty ? " err" : "");
    st.textContent = TGB.dirty ? "有未保存更改" : (d.id ? "已保存" : "尚未创建");
  }
  tgbRenderCanvas();
  tgbRenderInspector();
  tgbSyncUndoButtons();
  tgbSimRender();
}

/* ---------------- 撤销 / 重做（画布快照栈） ---------------- */
const TGB_UNDO_MAX = 80;
function tgbGraphSnap() { return JSON.stringify(tgbGraph()); }
function tgbSyncUndoButtons() {
  const u = $("tgbUndo"), r = $("tgbRedo");
  if (u) {
    u.disabled = !TGB.undoStack.length;
    u.title = TGB.undoStack.length ? ("撤销上一步（Ctrl+Z，可撤销 " + TGB.undoStack.length + " 步）") : "暂无可撤销的操作";
  }
  if (r) {
    r.disabled = !TGB.redoStack.length;
    r.title = TGB.redoStack.length ? ("重做（Ctrl+Y，可重做 " + TGB.redoStack.length + " 步）") : "暂无可重做的操作";
  }
}
function tgbUndoReset() {
  TGB.undoStack = []; TGB.redoStack = [];
  TGB.undoBase = tgbGraphSnap();
  TGB.undoMergeKey = ""; TGB.undoMergeAt = 0;
  tgbSyncUndoButtons();
}
function tgbUndoStep(stack, other, tip) {
  if (!stack.length) return;
  const cur = tgbGraphSnap();
  const prev = stack.pop();
  other.push(cur);
  tgbSetGraph(JSON.parse(prev));
  TGB.selectedId = ""; TGB.selectedIds = []; TGB.selectedEdge = "";
  TGB.dirty = true;
  TGB.undoBase = prev; TGB.undoMergeKey = "";
  tgbRenderApp();
  toast(tip, "ok");
}
function tgbUndo() { tgbUndoStep(TGB.undoStack, TGB.redoStack, "已撤销上一步操作"); }
function tgbRedo() { tgbUndoStep(TGB.redoStack, TGB.undoStack, "已重做操作"); }

/* ---------------- 多画布：同一 Bot 共享 Token / 数据，可切换多个画布 ---------------- */
function tgbCanvasEnsure() {
  const d = TGB.draft;
  if (!d) return [];
  if (!Array.isArray(d.canvases) || !d.canvases.length) {
    const g = d.graph && typeof d.graph === "object" ? d.graph : { nodes: [], edges: [] };
    d.canvases = [{ id: "main", name: "主画布", graph: g }];
  }
  const seen = Object.create(null);
  d.canvases = d.canvases.map(function (c, i) {
    if (!c || typeof c !== "object") c = {};
    if (!c.id || seen[c.id]) c.id = "c" + Math.random().toString(36).slice(2, 8);
    seen[c.id] = 1;
    if (!c.name) c.name = "画布 " + (i + 1);
    if (!c.graph || typeof c.graph !== "object") c.graph = { nodes: [], edges: [] };
    if (!Array.isArray(c.graph.nodes)) c.graph.nodes = [];
    if (!Array.isArray(c.graph.edges)) c.graph.edges = [];
    return c;
  });
  const cur = d.canvases.find(function (c) { return c.id === d.canvasId; }) || d.canvases[0];
  d.canvasId = cur.id;
  if (d.graph !== cur.graph) d.graph = cur.graph;
  return d.canvases;
}
function tgbCanvasCurrent() {
  const list = tgbCanvasEnsure();
  if (!list.length) return null;
  return list.find(function (c) { return c.id === TGB.draft.canvasId; }) || list[0];
}
function tgbGraph() {
  if (!TGB.draft) return { nodes: [], edges: [] };
  const cur = tgbCanvasCurrent();
  if (!cur) return { nodes: [], edges: [] };
  if (!cur.graph) cur.graph = { nodes: [], edges: [] };
  if (!Array.isArray(cur.graph.nodes)) cur.graph.nodes = [];
  if (!Array.isArray(cur.graph.edges)) cur.graph.edges = [];
  TGB.draft.graph = cur.graph;
  return cur.graph;
}
function tgbSetGraph(g) {
  const d = TGB.draft;
  if (!d) return;
  const cur = tgbCanvasCurrent();
  if (!cur) return;
  const ng = g && typeof g === "object" ? g : { nodes: [], edges: [] };
  if (!Array.isArray(ng.nodes)) ng.nodes = [];
  if (!Array.isArray(ng.edges)) ng.edges = [];
  cur.graph = ng;
  d.graph = ng;
}
function tgbCanvasPayload() {
  if (!TGB.draft) return [];
  const list = tgbCanvasEnsure();
  const cur = list.find(function (c) { return c.id === TGB.draft.canvasId; }) || list[0];
  if (cur) cur.graph = tgbGraph();
  return list.map(function (c) { return { id: c.id, name: c.name, graph: c.graph }; });
}
function tgbNewCanvasId() {
  return "c" + Date.now().toString(36).slice(-4) + Math.random().toString(36).slice(2, 6);
}
/* 模板节点 ID 重新编号（前缀当前画布 ID），避免多画布间节点 / 回调 ID 冲突 */
function tgbCanvasRekey(graph, cid) {
  const g = JSON.parse(JSON.stringify(graph || { nodes: [], edges: [] }));
  const prefix = String(cid || "").replace(/[^a-zA-Z0-9_]/g, "") + "_";
  const map = Object.create(null);
  (Array.isArray(g.nodes) ? g.nodes : []).forEach(function (n) {
    if (!n || typeof n !== "object") return;
    const old = String(n.id || "");
    const nid = old ? prefix + old : prefix + Math.random().toString(36).slice(2, 8);
    if (old) map[old] = nid;
    n.id = nid;
  });
  (Array.isArray(g.edges) ? g.edges : []).forEach(function (e) {
    if (!e || typeof e !== "object") return;
    if (map[e.from]) e.from = map[e.from];
    if (map[e.to]) e.to = map[e.to];
    if (e.id) e.id = prefix + e.id;
  });
  return g;
}
function tgbCanvasSwitch(cid, silent) {
  const d = TGB.draft;
  if (!d || !cid) return;
  const list = tgbCanvasEnsure();
  const cur = list.find(function (c) { return c.id === cid; });
  if (!cur) return;
  d.canvasId = cur.id;
  d.graph = cur.graph;
  TGB.canvasByBot[d.id || ""] = cur.id;
  TGB.selectedId = ""; TGB.selectedIds = []; TGB.selectedEdge = "";
  TGB.linkFrom = null; TGB.tmpWire = null;
  TGB.panX = 0; TGB.panY = 0; TGB.scale = 1;
  tgbDragStateClean();
  tgbCSearchReset();
  tgbFlowClear();
  tgbUndoReset();
  tgbRenderApp();
  if (!silent) toast("已切换到画布「" + cur.name + "」", "ok");
}
function tgbCanvasRename() {
  const d = TGB.draft;
  if (!d) return;
  const cur = tgbCanvasCurrent();
  if (!cur) return;
  const oldName = cur.name || "";
  const ask = (typeof uiPrompt === "function") ? uiPrompt : window.uiPrompt;
  if (typeof ask !== "function") return;
  Promise.resolve(ask("重命名画布", oldName, "输入画布名称")).then(function (val) {
    if (val === null || val === undefined) return;
    const nm = String(val).trim().slice(0, 60);
    if (!nm || nm === oldName) return;
    const c = tgbCanvasCurrent();
    if (!c || c.id !== cur.id) return;
    c.name = nm;
    tgbRenderCanvasOptions();
    tgbMarkDirty();
    toast("画布已重命名为「" + nm + "」，保存 Bot 后生效", "ok");
  });
}
function tgbCanvasDelete() {
  const d = TGB.draft;
  if (!d) return;
  const list = tgbCanvasEnsure();
  if (list.length <= 1) { toast("至少保留 1 个画布", "err"); return; }
  const cur = list.find(function (c) { return c.id === d.canvasId; }) || list[0];
  const doDel = function () {
    const cur2 = tgbCanvasEnsure().find(function (c) { return c.id === d.canvasId; }) || list[0];
    const idx = list.indexOf(cur2);
    const next = list[idx + 1] || list[idx - 1] || list[0];
    d.canvases = list.filter(function (c) { return c !== cur2; });
    tgbCanvasSwitch(next.id, true);
    tgbMarkDirty();
    toast("已删除画布「" + cur2.name + "」，保存 Bot 后生效", "ok");
  };
  if (typeof uiConfirm === "function") {
    Promise.resolve(uiConfirm("删除画布", "确定删除画布「" + cur.name + "」及其全部节点吗？保存 Bot 后生效。",
      "删除", true)).then(function (ok) { if (ok) doDel(); });
  } else doDel();
}
function tgbCanvasNewDialog() {
  if (!TGB.draft) { toast("请先打开或新建一个 Bot", "err"); return; }
  const ov = $("modalOverlay");
  if (!ov) return;
  const list = tgbCanvasEnsure();
  if (list.length >= 20) { toast("单个 Bot 最多 20 个画布", "err"); return; }
  const types = TGB.meta.bot_types || [];
  const baseTypes = types.filter(function (t) { return t.group !== "test"; });
  const testTypes = types.filter(function (t) { return t.group === "test"; });
  let sel = (baseTypes[0] || types[0] || {}).id || "flow";
  const defName = "画布 " + (list.length + 1);
  const cardsOf = function (arr) {
    return arr.map(function (t) {
      const tpl = (TGB.meta.templates || {})[t.id];
      const hasTpl = !!(tpl && Array.isArray(tpl.nodes) && tpl.nodes.length);
      return '<div class="tgb-wiz-card' + (t.id === sel ? " sel" : "") + '" data-t="' + tgbEsc(t.id) +
        '" style="--tgb-color:' + tgbEsc(t.color) + '">' +
        '<div class="tgb-wiz-card-hd"><i class="bi ' + tgbEsc(t.icon) + '"></i><span>' + tgbEsc(t.name) + "</span>" +
        (hasTpl ? "" : '<small class="tgb-cv-tpl-empty">空白</small>') + "</div>" +
        "<p>" + tgbEsc(t.desc) + "</p></div>";
    }).join("");
  };
  const sectionOf = function (title, note, arr) {
    return arr.length ? '<div class="tgb-wiz-sec"><div class="tgb-wiz-sec-t">' + title +
      "<small>" + note + "</small></div>" +
      '<div class="tgb-wiz-grid">' + cardsOf(arr) + "</div></div>" : "";
  };
  ov.innerHTML = '<div class="ide-modal wide tgb-wizard tgb-cv-dialog">' +
    '<div class="m-title"><i class="bi bi-window-stack"></i><span>新建画布 · 选择模板</span></div>' +
    '<div class="m-body"><div class="tgb-wiz-groups">' +
    sectionOf("基础模板", "为当前 Bot 新增一个独立画布并预置节点流", baseTypes) +
    sectionOf("测试模板", "按全部功能卡片编排的示例画布", testTypes) +
    "</div>" +
    '<div class="tgb-wiz-fields">' +
    '<label>画布名称</label><input id="tgbCvName" value="' + tgbEsc(defName) + '" placeholder="例如：客服问答">' +
    '<div class="tgb-cv-tip"><i class="bi bi-info-circle"></i> 同一 Bot 的多个画布共用 Token 与数据，保存后全部画布生效；收到消息时按画布顺序依次匹配，首个命中的画布执行。</div>' +
    "</div></div>" +
    '<div class="m-foot"><button class="m-cancel" id="tgbCvCancel">取消</button>' +
    '<button class="m-ok" id="tgbCvOk">创建画布</button></div></div>';
  ov.classList.add("show");
  const openedAt = Date.now();
  const close = function () { ov.classList.remove("show"); ov.innerHTML = ""; tgbClickThroughGuard(350); };
  ov.querySelectorAll(".tgb-wiz-card").forEach(function (c) {
    c.onclick = function () {
      ov.querySelectorAll(".tgb-wiz-card").forEach(function (x) { x.classList.remove("sel"); });
      c.classList.add("sel");
      sel = c.dataset.t;
    };
  });
  $("tgbCvCancel").onclick = close;
  $("tgbCvOk").onclick = function () {
    const nm = ((($("tgbCvName") || {}).value) || "").trim() || defName;
    const tpl = (TGB.meta.templates || {})[sel];
    const cid = tgbNewCanvasId();
    const graph = (tpl && Array.isArray(tpl.nodes))
      ? tgbCanvasRekey(tpl, cid) : { nodes: [], edges: [] };
    const curList = tgbCanvasEnsure();
    if (curList.length >= 20) { toast("单个 Bot 最多 20 个画布", "err"); return; }
    curList.push({ id: cid, name: nm, graph: graph });
    close();
    tgbCanvasSwitch(cid, true);
    tgbMarkDirty();
    toast("已新建画布「" + nm + "」，保存 Bot 后生效", "ok");
  };
  ov.onmousedown = function (e) { if (e.target === ov) e.preventDefault(); };
  ov.onclick = function (e) { if (Date.now() - openedAt > 320 && e.target === ov) { e.stopPropagation(); close(); } };
  ov.onkeydown = function (e) { if (Date.now() - openedAt > 320 && e.key === "Escape") close(); };
  setTimeout(function () { const i = $("tgbCvName"); if (i) { i.focus(); i.select(); } }, 0);
}

/* ---------------- 画布：节点 / 连线渲染 ---------------- */

/* 从当前节点图自动提取「命令」与「按钮功能」供测试区下拉框选择 */
function tgbTestOptions() {
  const nodes = [];
  tgbCanvasEnsure().forEach(function (c) {
    (c.graph.nodes || []).forEach(function (n) { nodes.push(n); });
  });
  const cmds = [], btns = [], seenC = Object.create(null), seenB = Object.create(null);
  const addBtn = function (kind, cb, label) {
    const sig = kind + "|" + cb;   // 按回调数据去重，同一按钮功能只显示一次
    if (seenB[sig]) return;
    seenB[sig] = 1;
    btns.push({ label: (kind === "callback" ? "[回调] " : "[文本] ") + label + " · " + cb,
      value: cb, text: label, kind: kind });
  };
  // ① 命令触发节点
  nodes.forEach(function (n) {
    if (n.type !== "trigger.command") return;
    const c = String((n.params || {}).command || "").trim();
    if (c && !seenC[c]) { seenC[c] = 1; cmds.push({ label: (n.label || "命令") + " · " + c, value: c }); }
  });
  // ①-b HTTP 入口：模拟外部 POST /api/tgbot/hook/<id> 的入站事件
  nodes.some(function (n) {
    if (n.type !== "trigger.webhook") return false;
    cmds.push({ label: "HTTP 入口 · 模拟 Webhook", value: "__webhook__", isWebhook: true });
    return true;
  });
  // ①-c 媒体文件触发：按节点配置的媒体类型自动填入测试事件
  nodes.forEach(function (n) {
    if (n.type !== "trigger.media") return;
    const p = n.params || {};
    const mt = String(p.media_type || "any").trim() || "any";
    const kw = String(p.keyword || "").trim();
    const sig = "media|" + mt + "|" + kw;
    if (seenC[sig]) return;
    seenC[sig] = 1;
    const sampleName = mt === "photo" ? "示例图片.jpg" :
      (mt === "document" ? "示例文件.pdf" : (mt === "audio" ? "示例音频.mp3" :
        (mt === "video" ? "示例视频.mp4" : "示例媒体文件")));
    cmds.push({ label: "媒体文件 · " + (mt === "any" ? "任意类型" : mt) +
      (kw ? "（" + kw + "）" : ""), value: kw || sampleName,
      isMedia: true, mediaType: mt, fileId: "TEST_FILE_ID",
      fileName: kw || sampleName, text: kw || sampleName });
  });
  // ①-d 入群欢迎触发：模拟新成员加入事件
  if (nodes.some(function (n) { return n.type === "trigger.newmember"; })) {
    cmds.push({ label: "入群欢迎 · 模拟新成员", value: "新成员：测试用户",
      isNewMember: true, memberNames: "测试用户", text: "新成员：测试用户" });
  }
  // ①-e 其他事件触发器：加群申请 / 频道帖子 / 编辑消息 / 成员退群
  nodes.forEach(function (n) {
    const p = n.params || {};
    if (n.type === "trigger.join_request") {
      const cf = String(p.chat_filter || "").trim();
      const sig = "event|join_request|" + cf;
      if (seenC[sig]) return; seenC[sig] = 1;
      cmds.push({ label: "加群申请 · 模拟申请" + (cf ? "（" + cf + "）" : ""),
        value: "加群申请：测试用户", isEvent: true, type: "join_request", chatId: cf });
    } else if (n.type === "trigger.channel_post") {
      const kw = String(p.keyword || "").trim();
      const sig = "event|channel_post|" + kw;
      if (seenC[sig]) return; seenC[sig] = 1;
      cmds.push({ label: "频道帖子 · 模拟发帖" + (kw ? "（" + kw + "）" : ""),
        value: kw || "频道新帖子内容", isEvent: true, type: "channel_post" });
    } else if (n.type === "trigger.edited_message") {
      const kw = String(p.keyword || "").trim();
      const sig = "event|edited_message|" + kw;
      if (seenC[sig]) return; seenC[sig] = 1;
      cmds.push({ label: "编辑消息 · 模拟编辑" + (kw ? "（" + kw + "）" : ""),
        value: kw || "编辑后的消息内容", isEvent: true, type: "edited_message" });
    } else if (n.type === "trigger.edited_channel_post") {
      const kw = String(p.keyword || "").trim();
      const sig = "event|edited_channel_post|" + kw;
      if (seenC[sig]) return; seenC[sig] = 1;
      cmds.push({ label: "编辑频道帖子 · 模拟编辑" + (kw ? "（" + kw + "）" : ""),
        value: kw || "编辑后的频道帖子内容", isEvent: true, type: "edited_channel_post" });
    } else if (n.type === "trigger.business_message" || n.type === "trigger.edited_business_message") {
      const rawType = n.type.replace("trigger.", "");
      const kw = String(p.keyword || "").trim();
      const sig = "event|" + rawType + "|" + kw;
      if (seenC[sig]) return; seenC[sig] = 1;
      cmds.push({ label: (rawType === "business_message" ? "商业消息 · 模拟客户消息" : "编辑商业消息 · 模拟编辑") +
        (kw ? "（" + kw + "）" : ""), value: kw || "客户商业消息",
        isEvent: true, type: rawType, extra: { type: rawType, business_connection_id: "biz-1" } });
    } else if (n.type === "trigger.deleted_business_messages") {
      const sig = "event|deleted_business_messages";
      if (seenC[sig]) return; seenC[sig] = 1;
      cmds.push({ label: "删除商业消息 · 模拟删除", value: "删除消息：1,2",
        isEvent: true, type: "deleted_business_messages",
        extra: { type: "deleted_business_messages", business_connection_id: "biz-1", message_ids: "1,2" } });
    } else if (n.type === "trigger.business_connection") {
      const ch = String(p.change || "").trim() || "已连接";
      const sig = "event|business_connection|" + ch;
      if (seenC[sig]) return; seenC[sig] = 1;
      cmds.push({ label: "商业连接 · 模拟" + ch, value: "商业连接：" + ch,
        isEvent: true, type: "business_connection",
        extra: { type: "business_connection", change: ch, business_connection_id: "biz-1",
          is_enabled: ch === "已断开" ? "" : "1", can_reply: "1" } });
    } else if (n.type === "trigger.chat_boost" || n.type === "trigger.removed_chat_boost") {
      const rawType = n.type.replace("trigger.", "");
      const sig = "event|" + rawType;
      if (seenC[sig]) return; seenC[sig] = 1;
      const isAdd = rawType === "chat_boost";
      cmds.push({ label: (isAdd ? "群组助力 · 模拟助力" : "助力移除 · 模拟移除"),
        value: isAdd ? "群组助力：收到新助力" : "群组助力：助力已移除",
        isEvent: true, type: rawType,
        extra: { type: rawType, boost_id: "boost-1", chat_id: "-1001234567890" } });
    } else if (n.type === "trigger.left_member") {
      const sig = "event|left_member";
      if (seenC[sig]) return; seenC[sig] = 1;
      cmds.push({ label: "成员退群 · 模拟退群", value: "成员退群：测试用户",
        isEvent: true, type: "left_member" });
    } else if (["trigger.chat_member", "trigger.my_chat_member", "trigger.chat_change",
                "trigger.pinned_message", "trigger.group_migrate", "trigger.video_chat",
                "trigger.forum_topic"].indexOf(n.type) >= 0) {
      const cf = String(p.chat_filter || "").trim().split(/[\s,，;；]+/)[0] || "";
      const rawType = n.type.replace("trigger.", "");
      const change = String(p.change || "").trim();
      const extra = { type: rawType };
      if (cf) extra.chat_id = cf;
      let value = "", label = "";
      if (rawType === "chat_member") {
        const ch = change || "加入群组";
        extra.change = ch;
        extra.member_names = "测试用户";
        value = "成员变动：测试用户 " + ch;
        label = "成员变动 · " + ch;
      } else if (rawType === "my_chat_member") {
        const ch = change || "机器人被加入";
        extra.change = ch;
        value = "机器人状态：" + ch;
        label = "机器人状态 · " + ch;
      } else if (rawType === "chat_change") {
        const ch = change || "群名称变更";
        extra.change = ch;
        if (ch === "群名称变更") {
          extra.new_title = "测试新群名";
          value = "群名称变更为：测试新群名";
        } else {
          value = ch;
        }
        label = "群资料变更 · " + ch;
      } else if (rawType === "pinned_message") {
        extra.pinned_text = "测试置顶消息";
        value = "置顶消息：测试置顶消息";
        label = "消息置顶 · 模拟置顶";
      } else if (rawType === "group_migrate") {
        extra.old_chat_id = cf || "-1000000000000";
        extra.new_chat_id = cf || "-1000000000001";
        value = "群组已升级为超级群，新 Chat ID：" + extra.new_chat_id;
        label = "群组升级 · 模拟升级";
      } else if (rawType === "video_chat") {
        const ch = change || "聊天开始";
        extra.change = ch;
        value = "视频聊天：" + ch;
        label = "视频聊天 · " + ch;
      } else if (rawType === "forum_topic") {
        const ch = change || "话题创建";
        extra.change = ch;
        extra.topic_name = "测试话题";
        value = "话题变动：" + ch;
        label = "话题变动 · " + ch;
      }
      const sig = "event|" + rawType + "|" + change + "|" + cf;
      if (seenC[sig]) return; seenC[sig] = 1;
      cmds.push({ label: label, value: value, isEvent: true, type: rawType,
        chatId: cf, extra: extra });
    } else if (["trigger.inline_query", "trigger.chosen_inline_result", "trigger.poll_answer",
                "trigger.message_reaction", "trigger.web_app_data", "trigger.users_shared",
                "trigger.chat_shared", "trigger.pre_checkout_query",
                "trigger.shipping_query", "trigger.message_reaction_count", "trigger.poll",
                "trigger.purchased_paid_media"].indexOf(n.type) >= 0) {
      const rawType = n.type.replace("trigger.", "");
      const extra = { type: rawType };
      let value = "", label = "";
      if (rawType === "inline_query") {
        const kw = String(p.keyword || "").trim();
        value = kw || "测试内联查询";
        extra.query = value;
        label = "内联查询 · 模拟查询";
      } else if (rawType === "chosen_inline_result") {
        extra.result_id = String(p.result_id || "").trim() || "inline-1";
        extra.query = "测试";
        value = "内联结果：测试";
        label = "内联结果选择 · " + extra.result_id;
      } else if (rawType === "poll_answer") {
        extra.poll_id = String(p.poll_id || "").trim().split(/[\s,，;；]+/)[0] || "poll-1";
        extra.option_ids = "0,1";
        value = "投票回答：选项 0,1";
        label = "投票回答 · 模拟投票";
      } else if (rawType === "message_reaction") {
        const cf = String(p.chat_filter || "").trim().split(/[\s,，;；]+/)[0] || "";
        if (cf) extra.chat_id = cf;
        const ch = String(p.change || "").trim() || "添加表情";
        const emoji = String(p.emoji || "").trim() || "👍";
        extra.change = ch;
        extra.emojis = emoji;
        value = "表情回应：" + emoji;
        label = "表情回应 · " + ch;
      } else if (rawType === "web_app_data") {
        const kw = String(p.keyword || "").trim();
        extra.web_app_data = kw || '{"action":"test"}';
        extra.button_text = "测试按钮";
        value = "WebApp 数据：" + extra.web_app_data;
        label = "WebApp 数据 · 模拟回传";
      } else if (rawType === "users_shared") {
        extra.request_id = "req-1";
        extra.user_ids = "1001,1002";
        value = "用户共享：1001,1002";
        label = "用户共享 · 模拟分享";
      } else if (rawType === "chat_shared") {
        extra.request_id = "req-2";
        extra.shared_chat_id = "-1001234567890";
        value = "群组共享：测试群";
        label = "群组共享 · 模拟分享";
      } else if (rawType === "pre_checkout_query") {
        extra.invoice_payload = "order-1";
        extra.currency = "USD";
        extra.total_amount = "100";
        value = "支付预结算：100 USD";
        label = "支付预结算 · 模拟支付";
      } else if (rawType === "shipping_query") {
        extra.invoice_payload = "order-1";
        extra.shipping_country = "CN";
        value = "配送查询：order-1";
        label = "配送查询 · 模拟地址提交";
      } else if (rawType === "message_reaction_count") {
        const cf = String(p.chat_filter || "").trim().split(/[\s,，;；]+/)[0] || "";
        if (cf) extra.chat_id = cf;
        const emoji = String(p.emoji || "").trim() || "👍";
        extra.emojis = emoji + "×3";
        value = "表情计数：" + extra.emojis;
        label = "表情计数 · 模拟回应";
      } else if (rawType === "poll") {
        extra.poll_id = String(p.poll_id || "").trim().split(/[\s,，;；]+/)[0] || "poll-1";
        extra.poll_question = "测试投票";
        value = "投票状态：测试投票（已结束）";
        label = "投票状态 · 模拟结束";
      } else if (rawType === "purchased_paid_media") {
        extra.paid_media_payload = "order-1";
        value = "购买付费媒体：order-1";
        label = "付费媒体购买 · 模拟购买";
      }
      const sig = "event|" + rawType + "|" + value + "|" + JSON.stringify(extra);
      if (seenC[sig]) return; seenC[sig] = 1;
      cmds.push({ label: label, value: value, isEvent: true, type: rawType,
        chatId: extra.chat_id || "", extra: extra });
    }
  });
  // ①-f 消息触发（配置了关键字时提供快速填入）
  nodes.forEach(function (n) {
    if (n.type !== "trigger.message") return;
    const p = n.params || {};
    const kw = String(p.keyword || "").trim();
    if (!kw || seenC["msg|" + kw]) return;
    seenC["msg|" + kw] = 1;
    cmds.push({ label: "消息触发 · " + kw, value: kw });
  });
  // ② 按钮菜单 / 消息回复中定义的按钮（优先显示这里的标签，如「状态查询」）
  nodes.forEach(function (n) {
    const p = n.params || {};
    ["buttons", "keyboard"].forEach(function (k) {
      const raw = p[k];
      if (!raw) return;
      String(raw).split(/[\n|]/).forEach(function (line) {
        line.split(",").forEach(function (cell) {
          const t = cell.trim(), i = t.indexOf(":");
          if (i < 1) return;
          const label = t.slice(0, i).trim(), cb = t.slice(i + 1).trim();
          if (!label || !cb) return;
          if (tgbButtonUrl(cb)) return;   // 跳转链接按钮不发回调，不列入回调测试选项
          addBtn(cb.charAt(0) === "/" ? "text" : "callback", cb, label);
        });
      });
    });
  });
  // ③ 按钮回调触发节点：拆分多个回调值，前缀模式额外补一个带示例参数的测试项
  nodes.forEach(function (n) {
    if (n.type !== "trigger.callback") return;
    const p = n.params || {};
    const mode = String(p.mode || "exact");
    if (mode === "regex") return;   // 正则不适合自动生成测试值，可在输入框手填
    String(p.callback || "").split(/[\r\n,，;；|]+/).forEach(function (raw) {
      const cb = raw.trim();
      if (!cb) return;
      if (cb.charAt(0) === "/") { addBtn("text", cb, n.label || "按钮回调"); return; }
      addBtn("callback", cb, n.label || "按钮回调");
      if (mode === "starts") addBtn("callback", cb + "123", (n.label || "按钮回调") + "（示例参数）");
    });
  });
  return { cmds: cmds, btns: btns };
}
function tgbRefreshTestOptions() {
  const cmdSel = $("tgbTestCmd"), btnSel = $("tgbTestBtn");
  if (!cmdSel || !btnSel) return;
  const opts = tgbTestOptions();
  const keepCmd = cmdSel.value, keepBtn = btnSel.value;
  cmdSel.innerHTML = '<option value="">选择触发入口…</option>' + opts.cmds.map(function (c, i) {
    return '<option value="' + i + '">' + tgbEsc(c.label) + "</option>";
  }).join("");
  btnSel.innerHTML = '<option value="">按钮功能…</option>' + opts.btns.map(function (b, i) {
    return '<option value="' + i + '">' + tgbEsc(b.label) + "</option>";
  }).join("");
  if (keepCmd !== "" && Number(keepCmd) < opts.cmds.length) cmdSel.value = keepCmd;
  if (keepBtn !== "" && Number(keepBtn) < opts.btns.length) btnSel.value = keepBtn;
  cmdSel.title = opts.cmds.length ? ("已配置 " + opts.cmds.length + " 个触发入口") : "当前画布暂无触发节点";
  btnSel.title = opts.btns.length ? ("已配置 " + opts.btns.length + " 个按钮功能") : "当前画布暂无按钮定义";
  if (typeof tgbSimRender === "function") tgbSimRender();
}
function tgbAddNode(type, x, y) {
  const spec = tgbNodeSpec(type);
  const p = {};
  (spec.fields || []).forEach(function (f) { if (f.value !== undefined) p[f.key] = f.value; });
  const n = { id: "n" + Math.random().toString(36).slice(2, 9), type: type,
    x: Math.round(x), y: Math.round(y), label: spec.name, params: p };
  tgbGraph().nodes.push(n);
  TGB.selectedId = n.id; TGB.selectedIds = [n.id]; TGB.selectedEdge = "";
  TGB.dirty = true;
  tgbRenderCanvas(); tgbRenderInspector(); tgbMarkDirty();
  return n;
}
function tgbNodeSummary(n) {
  const spec = tgbNodeSpec(n.type);
  const f = (spec.fields || [])[0];
  const v = f ? (n.params || {})[f.key] : "";
  if (n.type === "logic.break") {
    return '<span class="tgb-v">' + tgbEsc(v ? ("条件：" + String(v).slice(0, 90)) : "中途退出当前循环") + "</span>";
  }
  if (!v) return '<span style="opacity:.6">点击右侧配置参数</span>';
  return '<span class="tgb-k">' + tgbEsc(f.label) + "</span>" +
    '<span class="tgb-v">' + tgbEsc(String(v).slice(0, 90)) + "</span>";
}
const TGB_BRANCH_TYPES = {
  "logic.condition": 1, "logic.random": 1, "logic.timewindow": 1, "logic.combo": 1,
  "logic.loop": 1,
};
// 分支端口标签：循环卡片用「循环体 / 结束」，其余条件类卡片用「是 / 否」
const TGB_BRANCH_LABELS = {
  "logic.loop": { yes: "循环体", no: "结束" },
};
function tgbBranchLabels(type) {
  return TGB_BRANCH_LABELS[type] || { yes: "是", no: "否" };
}
function tgbNodeHtml(n) {
  const spec = tgbNodeSpec(n.type);
  const isCond = !!TGB_BRANCH_TYPES[n.type];
  const isLoop = n.type === "logic.loop";
  const brLab = tgbBranchLabels(n.type);
  const edges = tgbGraph().edges || [];
  const linkCls =
    (edges.some(function (e) { return e.to === n.id; }) ? " has-in" : "") +
    (edges.some(function (e) { return e.from === n.id && !(e.branch || ""); }) ? " has-out" : "") +
    (edges.some(function (e) { return e.from === n.id && e.branch === "yes"; }) ? " has-yes" : "") +
    (edges.some(function (e) { return e.from === n.id && e.branch === "no"; }) ? " has-no" : "");
  return '<div class="tgb-node' + (tgbIsNodeSelected(n.id) ? " sel" : "") + linkCls +
    (TGB.cSearchIds && TGB.cSearchIds.indexOf(n.id) >= 0 ? " srch-hit" : "") +
    '" data-id="' + tgbEsc(n.id) + '" title="单击选中 / 按住拖动；右键打开悬浮编辑窗口" style="left:' + n.x + "px;top:" + n.y +
    "px;--tgb-color:" + tgbEsc(spec.color) + '">' +
    '<span class="tgb-port in" data-port="in" title="输入：从输出圆点拖线到这里"></span>' +
    '<div class="tgb-n-head"><i class="bi ' + tgbEsc(spec.icon) + '"></i><b>' +
      tgbEsc(n.label || spec.name) + '</b><button class="tgb-n-x" data-del="' + tgbEsc(n.id) +
      '" title="删除节点">×</button></div>' +
    '<div class="tgb-n-body">' + tgbNodeSummary(n) + "</div>" +
    (isLoop ? "" : '<span class="tgb-port out" data-port="out" title="拖线连接到下一个节点"></span>') +
    (isCond ? '<span class="tgb-port-tag yes">' + tgbEsc(brLab.yes) + '</span>' +
      '<span class="tgb-port yes" data-port="yes" title="' + tgbEsc(brLab.yes) + '"></span>' +
      '<span class="tgb-port-tag no">' + tgbEsc(brLab.no) + '</span>' +
      '<span class="tgb-port no" data-port="no" title="' + tgbEsc(brLab.no) + '"></span>' : "") +
    "</div>";
}
function tgbSelectedIds() {
  const out = [];
  const push = function (id) {
    id = String(id || "");
    if (id && out.indexOf(id) < 0) out.push(id);
  };
  (TGB.selectedIds || []).forEach(push);
  if (TGB.selectedId) push(TGB.selectedId);
  return out;
}
function tgbIsNodeSelected(id) {
  return TGB.selectedId === id || (TGB.selectedIds || []).indexOf(id) >= 0;
}
function tgbPaintNodeSel() {
  const nbox = $("tgbNodes");
  if (!nbox) return;
  Array.prototype.forEach.call(nbox.querySelectorAll(".tgb-node"), function (el) {
    el.classList.toggle("sel", tgbIsNodeSelected(el.getAttribute("data-id")));
  });
}
function tgbSetSelection(ids, primary) {
  const uniq = [];
  (ids || []).forEach(function (id) {
    id = String(id || "");
    if (id && uniq.indexOf(id) < 0) uniq.push(id);
  });
  TGB.selectedIds = uniq;
  TGB.selectedId = (primary === undefined || primary === null)
    ? (uniq.length ? uniq[uniq.length - 1] : "")
    : String(primary || "");
  if (TGB.selectedId && uniq.indexOf(TGB.selectedId) < 0) uniq.push(TGB.selectedId);
  TGB.selectedEdge = "";
  tgbPaintNodeSel();
  tgbDrawWiresOnly();
  tgbRenderInspector();
}
function tgbSelectAllNodes() {
  const ids = (tgbGraph().nodes || []).map(function (n) { return n.id; });
  if (!ids.length) return;
  tgbSetSelection(ids, ids[ids.length - 1]);
}
function tgbMarqueeEl() {
  const stage = $("tgbStage");
  if (!stage) return null;
  let el = $("tgbMarquee");
  if (!el) {
    el = document.createElement("div");
    el.id = "tgbMarquee";
    el.className = "tgb-marquee";
    el.style.display = "none";
    stage.appendChild(el);
  }
  return el;
}
function tgbMarqueeUpdate(sx, sy, ex, ey) {
  const stage = $("tgbStage"), el = tgbMarqueeEl();
  if (!stage || !el) return null;
  const r = stage.getBoundingClientRect();
  const left = Math.min(sx, ex), top = Math.min(sy, ey);
  const right = Math.max(sx, ex), bottom = Math.max(sy, ey);
  el.style.display = "block";
  el.style.left = (left - r.left) + "px";
  el.style.top = (top - r.top) + "px";
  el.style.width = Math.max(0, right - left) + "px";
  el.style.height = Math.max(0, bottom - top) + "px";
  return { left: left, top: top, right: right, bottom: bottom };
}
function tgbMarqueeHide() {
  const el = $("tgbMarquee");
  if (el) el.style.display = "none";
}
const TGB_CLIP_KEY = "ide.tgbot.clipboard";
function tgbClipboardLoad() {
  try {
    const raw = localStorage.getItem(TGB_CLIP_KEY);
    if (raw) {
      const d = JSON.parse(raw);
      if (d && Array.isArray(d.nodes) && d.nodes.length) {
        TGB.clipboard = d;
        return d;
      }
    }
  } catch (_) {}
  if (TGB.clipboard && Array.isArray(TGB.clipboard.nodes) && TGB.clipboard.nodes.length) {
    return TGB.clipboard;
  }
  return null;
}
function tgbClipboardSave(data) {
  TGB.clipboard = data;
  try { localStorage.setItem(TGB_CLIP_KEY, JSON.stringify(data)); } catch (_) {}
}
function tgbCopySelection() {
  const ids = tgbSelectedIds();
  if (!ids.length) return false;
  const g = tgbGraph();
  const nodes = (g.nodes || []).filter(function (n) { return ids.indexOf(n.id) >= 0; });
  if (!nodes.length) return false;
  const idSet = {};
  nodes.forEach(function (n) { idSet[n.id] = 1; });
  const edges = (g.edges || []).filter(function (ed) {
    return idSet[ed.from] && idSet[ed.to];
  });
  tgbClipboardSave({
    nodes: JSON.parse(JSON.stringify(nodes)),
    edges: JSON.parse(JSON.stringify(edges)),
    at: Date.now(),
  });
  return true;
}
function tgbDeleteSelected() {
  const ids = tgbSelectedIds();
  if (!ids.length) return;
  const g = tgbGraph();
  g.nodes = (g.nodes || []).filter(function (n) { return ids.indexOf(n.id) < 0; });
  g.edges = (g.edges || []).filter(function (ed) {
    return ids.indexOf(ed.from) < 0 && ids.indexOf(ed.to) < 0;
  });
  TGB.selectedId = ""; TGB.selectedIds = []; TGB.selectedEdge = "";
  tgbMarkDirty(); tgbRenderCanvas(); tgbRenderInspector();
}
function tgbCutSelection() {
  if (!tgbCopySelection()) return false;
  const n = tgbSelectedIds().length;
  tgbDeleteSelected();
  toast("已剪切 " + n + " 个节点，可在任意画布 Ctrl+V 粘贴", "ok");
  return true;
}
function tgbPasteClipboard() {
  const data = tgbClipboardLoad();
  if (!data) { toast("剪贴板里没有可粘贴的节点", "err"); return false; }
  const g = tgbGraph();
  g.nodes = g.nodes || []; g.edges = g.edges || [];
  const used = {}, usedEdge = {};
  g.nodes.forEach(function (n) { used[n.id] = 1; });
  g.edges.forEach(function (ed) { usedEdge[ed.id] = 1; });
  const newId = function () {
    let id;
    do { id = "n" + Math.random().toString(36).slice(2, 9); } while (used[id]);
    used[id] = 1;
    return id;
  };
  const xs = data.nodes.map(function (n) { return Number(n.x || 0); });
  const ys = data.nodes.map(function (n) { return Number(n.y || 0); });
  const minX = Math.min.apply(null, xs), maxX = Math.max.apply(null, xs) + 208;
  const minY = Math.min.apply(null, ys), maxY = Math.max.apply(null, ys) + 72;
  let dx = 40, dy = 40;
  const stage = $("tgbStage");
  if (stage) {
    const r = stage.getBoundingClientRect();
    const cx = (r.width / 2 - TGB.panX) / TGB.scale;
    const cy = (r.height / 2 - TGB.panY) / TGB.scale;
    dx = Math.round(cx - (minX + maxX) / 2);
    dy = Math.round(cy - (minY + maxY) / 2);
  }
  const map = {}, newIds = [];
  data.nodes.forEach(function (src) {
    const clone = JSON.parse(JSON.stringify(src));
    const id = newId();
    map[src.id] = id;
    clone.id = id;
    clone.x = Math.round(Number(src.x || 0) + dx);
    clone.y = Math.round(Number(src.y || 0) + dy);
    g.nodes.push(clone);
    newIds.push(id);
  });
  (data.edges || []).forEach(function (src) {
    if (!map[src.from] || !map[src.to]) return;
    let eid;
    do { eid = "e" + Math.random().toString(36).slice(2, 9); } while (usedEdge[eid]);
    usedEdge[eid] = 1;
    const ne = JSON.parse(JSON.stringify(src));
    ne.id = eid;
    ne.from = map[src.from]; ne.to = map[src.to];
    g.edges.push(ne);
  });
  TGB.selectedIds = newIds.slice();
  TGB.selectedId = newIds.length ? newIds[newIds.length - 1] : "";
  TGB.selectedEdge = "";
  tgbMarkDirty();
  tgbRenderCanvas();
  tgbRenderInspector();
  toast("已粘贴 " + newIds.length + " 个节点", "ok");
  return true;
}
function tgbPortPos(nodeEl, n, port) {
  const el = nodeEl.querySelector(".tgb-port." + port);
  if (!el) return null;
  return { x: Number(n.x || 0) + el.offsetLeft + el.offsetWidth / 2,
           y: Number(n.y || 0) + el.offsetTop + el.offsetHeight / 2 };
}
function tgbWireD(a, b) {
  const dx = Math.max(45, Math.abs(b.x - a.x) * 0.55);
  return "M " + a.x + " " + a.y + " C " + (a.x + dx) + " " + a.y + ", " +
    (b.x - dx) + " " + b.y + ", " + b.x + " " + b.y;
}
function tgbApplyTransform() {
  const c = $("tgbCanvas");
  if (c) c.style.transform = "translate(" + TGB.panX + "px," + TGB.panY +
    "px) scale(" + TGB.scale + ")";
  // 无限点阵：stage 背景随平移/缩放同步（transform-origin 0 0，画布原点映射到 pan 偏移）
  const st = $("tgbStage");
  if (st) {
    const g = 20 * TGB.scale;
    st.style.backgroundSize = g + "px " + g + "px";
    st.style.backgroundPosition = TGB.panX + "px " + TGB.panY + "px";
  }
  const z = $("tgbZoom");
  if (z) z.textContent = Math.round(TGB.scale * 100) + "%";
}
function tgbDrawWiresOnly() {
  const nbox = $("tgbNodes"), svg = $("tgbWires");
  if (!nbox || !svg) return;
  const g = tgbGraph();
  const posMap = {};
  g.nodes.forEach(function (n) {
    const el = nbox.querySelector('.tgb-node[data-id="' + n.id + '"]');
    if (!el) return;
    posMap[n.id] = { in: tgbPortPos(el, n, "in"), out: tgbPortPos(el, n, "out"),
      yes: tgbPortPos(el, n, "yes"), no: tgbPortPos(el, n, "no") };
  });
  svg.innerHTML = g.edges.map(function (e) {
    const from = posMap[e.from], to = posMap[e.to];
    if (!from || !to || !to.in) return "";
    const p = from[e.branch || "out"] || from.out;
    if (!p) return "";
    const sel = TGB.selectedEdge === e.id;
    const hasData = !!String(e.data || "").trim();
    const cls = "tgb-wire" + (e.branch === "yes" ? " yes" : e.branch === "no" ? " no" : "") +
      (hasData ? " has-data" : "") + (sel ? " sel" : "");
    const d = tgbWireD(p, to.in);
    const mx = ((p.x + to.in.x) / 2).toFixed(1), my = ((p.y + to.in.y) / 2).toFixed(1);
    const by = (Number(my) - 15).toFixed(1);
    return '<g class="tgb-edge' + (sel ? " sel" : "") + '" data-edge="' + tgbEsc(e.id) + '">' +
      '<path class="' + cls + '" d="' + d + '"></path>' +
      '<path class="tgb-wire-hit" data-edge="' + tgbEsc(e.id) + '" d="' + d + '"></path>' +
      (hasData ? '<g class="tgb-wire-data" title="此连线带自定义数据，点击编辑">' +
        '<circle class="tgb-wire-data-bg" cx="' + mx + '" cy="' + by + '" r="9"></circle>' +
        '<text class="tgb-wire-data-tx" x="' + mx + '" y="' + (Number(by) + 3.8).toFixed(1) +
        '" text-anchor="middle">⇢</text></g>' : "") +
      '<g class="tgb-wire-del" data-del-edge="' + tgbEsc(e.id) + '" title="删除连线">' +
      '<circle class="tgb-del-bg" cx="' + mx + '" cy="' + my + '" r="9"></circle>' +
      '<path class="tgb-del-x" d="M ' + (Number(mx) - 3) + " " + (Number(my) - 3) +
        " L " + (Number(mx) + 3) + " " + (Number(my) + 3) + " M " + (Number(mx) + 3) + " " +
        (Number(my) - 3) + " L " + (Number(mx) - 3) + " " + (Number(my) + 3) + '"></path>' +
      "</g></g>";
  }).join("") + (TGB.tmpWire ? '<path class="tgb-tmp-wire" d="' + TGB.tmpWire + '"></path>' : "");
  tgbFlowApply();
}
function tgbRenderCanvas() {
  const nbox = $("tgbNodes");
  if (!nbox) return;
  nbox.innerHTML = tgbGraph().nodes.map(tgbNodeHtml).join("");
  tgbDrawWiresOnly();
  tgbApplyTransform();
  tgbRefreshTestOptions();
  tgbFlowApply();
}

/* ---------------- 测试执行路径高亮 + 连线传输特效 ---------------- */
function tgbFlowAddEdgeFx(svg, edgeId, status) {
  const grp = svg.querySelector('.tgb-edge[data-edge="' + edgeId + '"]');
  if (!grp || grp.querySelector(".tgb-wire-flow")) return;
  const wire = grp.querySelector(".tgb-wire");
  if (!wire) return;
  const d = wire.getAttribute("d");
  const ns = "http://www.w3.org/2000/svg";
  const err = status === "err";
  const line = document.createElementNS(ns, "path");
  line.setAttribute("class", "tgb-wire-flow" + (err ? " err" : ""));
  line.setAttribute("d", d);
  const dot = document.createElementNS(ns, "circle");
  dot.setAttribute("r", "4.5");
  dot.setAttribute("class", "tgb-flow-packet" + (err ? " err" : ""));
  const motion = document.createElementNS(ns, "animateMotion");
  motion.setAttribute("dur", "0.85s");
  motion.setAttribute("repeatCount", "indefinite");
  motion.setAttribute("path", d);
  dot.appendChild(motion);
  const del = grp.querySelector(".tgb-wire-del");
  if (del) { grp.insertBefore(line, del); grp.insertBefore(dot, del); }
  else { grp.appendChild(line); grp.appendChild(dot); }
}
function tgbFlowApply() {
  const nbox = $("tgbNodes"), svg = $("tgbWires");
  if (!nbox || !svg) return;
  const f = TGB.flow || (TGB.flow = { nodes: {}, edges: {}, timers: [] });
  Object.keys(f.nodes).forEach(function (id) {
    const el = nbox.querySelector('.tgb-node[data-id="' + id + '"]');
    if (el) el.classList.add(f.nodes[id] === "err" ? "tgb-flow-err" : "tgb-flow-ok");
  });
  Object.keys(f.edges).forEach(function (eid) { tgbFlowAddEdgeFx(svg, eid, f.edges[eid]); });
}
function tgbFlowPulseNode(nodeId, status) {
  const nbox = $("tgbNodes");
  if (!nodeId || !nbox) return;
  const el = nbox.querySelector('.tgb-node[data-id="' + nodeId + '"]');
  if (!el) return;
  const hitCls = status === "err" ? "tgb-flow-hit-err" : "tgb-flow-hit";
  el.classList.remove("tgb-flow-hit", "tgb-flow-hit-err");
  // 强制重排，保证同一节点连续被触发时弹跳动画能重放
  void el.offsetWidth;
  el.classList.add(hitCls);
  const tid = setTimeout(function () { el.classList.remove(hitCls); }, 720);
  if (TGB.flow) TGB.flow.timers.push(tid);
}
function tgbFlowClear() {
  const f = TGB.flow || (TGB.flow = { nodes: {}, edges: {}, timers: [] });
  (f.timers || []).forEach(clearTimeout);
  TGB.flow = { nodes: {}, edges: {}, timers: [] };
  const nbox = $("tgbNodes"), svg = $("tgbWires");
  if (nbox) nbox.querySelectorAll(".tgb-flow-ok, .tgb-flow-err, .tgb-flow-hit, .tgb-flow-hit-err")
    .forEach(function (el) { el.classList.remove("tgb-flow-ok", "tgb-flow-err", "tgb-flow-hit", "tgb-flow-hit-err"); });
  if (svg) svg.querySelectorAll(".tgb-wire-flow, .tgb-flow-packet")
    .forEach(function (el) { el.remove(); });
}
function tgbFlowPlay(steps) {
  tgbFlowClear();
  if (!steps || !steps.length) return;
  const edges = tgbGraph().edges || [];
  const executed = [];
  const stepMs = Math.max(220, Math.min(460, Math.round(2200 / Math.max(1, steps.length))));
  steps.forEach(function (s, i) {
    let edgeId = "";
    if (s.id) {
      for (let k = executed.length - 1; k >= 0 && !edgeId; k--) {
        const hit = edges.find(function (e) { return e.to === s.id && e.from === executed[k]; });
        if (hit) edgeId = hit.id;
      }
      executed.push(s.id);
    }
    const st = s.status === "err" ? "err" : "ok";
    const nodeId = s.id, delay = i * stepMs;
    TGB.flow.timers.push(setTimeout(function () {
      if (nodeId) TGB.flow.nodes[nodeId] = st;
      if (edgeId) TGB.flow.edges[edgeId] = st;
      const nbox = $("tgbNodes"), svg = $("tgbWires");
      if (nodeId && nbox) {
        const el = nbox.querySelector('.tgb-node[data-id="' + nodeId + '"]');
        if (el) el.classList.add(st === "err" ? "tgb-flow-err" : "tgb-flow-ok");
      }
      if (edgeId && svg) tgbFlowAddEdgeFx(svg, edgeId, st);
    }, delay));
    // 触发节点立即弹跳；后续节点等连线光点跑到输入端时再弹跳，形成「传连线→节点动」的接力
    if (nodeId) {
      TGB.flow.timers.push(setTimeout(function () {
        tgbFlowPulseNode(nodeId, st);
      }, delay + (edgeId ? 560 : 40)));
    }
  });
}
function tgbStagePoint(e) {
  const rect = $("tgbStage").getBoundingClientRect();
  return { x: (e.clientX - rect.left - TGB.panX) / TGB.scale,
           y: (e.clientY - rect.top - TGB.panY) / TGB.scale };
}
function tgbMarkDirty(mergeKey) {
  const snap = tgbGraphSnap();
  if (snap !== TGB.undoBase) {
    const now = Date.now();
    const merge = mergeKey && TGB.undoMergeKey === mergeKey && (now - TGB.undoMergeAt) < 800;
    if (!merge) {
      TGB.undoStack.push(TGB.undoBase);
      if (TGB.undoStack.length > TGB_UNDO_MAX) TGB.undoStack.shift();
    }
    TGB.redoStack = [];
    TGB.undoBase = snap;
    TGB.undoMergeKey = mergeKey || "";
    TGB.undoMergeAt = now;
  }
  TGB.dirty = true;
  const st = $("tgbStatus");
  if (st) { st.className = "tgb-status err"; st.textContent = "有未保存更改"; }
  tgbSyncUndoButtons();
}

/* ---------------- 属性面板 ---------------- */
/* 按钮值 → 跳转链接（与后端 _button_url 保持一致）：网址 / t.me 群频道 / @用户名 / tg:// / mailto: */
function tgbButtonUrl(v) {
  let s = String(v == null ? "" : v).trim();
  if (!s) return "";
  let low = s.toLowerCase();
  const pres = ["url:", "url=", "link:", "link=", "链接:", "链接=", "网址:", "网址="];
  for (let i = 0; i < pres.length; i++) {
    if (low.indexOf(pres[i]) === 0) { s = s.slice(pres[i].length).trim(); low = s.toLowerCase(); break; }
  }
  if (!s) return "";
  if (low.charAt(0) === "@") {
    const name = s.slice(1).trim();
    return /^[A-Za-z0-9_]{3,64}$/.test(name) ? "https://t.me/" + name : "";
  }
  if (/^(https?:\/\/|tg:\/\/|mailto:)/i.test(s)) return s.slice(0, 256);
  if (/^(t\.me\/|telegram\.me\/|telegram\.dog\/)/i.test(s)) return ("https://" + s).slice(0, 256);
  return "";
}
/* 按钮解析与实时预览：与后端 _parse_keyboard 保持一致（多按钮 + 多布局 + 跳转链接） */
function tgbParseKeyboard(raw, layout) {
  const rows = [];
  String(raw == null ? "" : raw).replace(/\|/g, "\n").replace(/;/g, "\n").replace(/；/g, "\n")
    .split(/\r?\n/).forEach(function (line) {
      line = line.trim();
      if (!line) return;
      const row = [];
      line.split(/[,，]/).forEach(function (item) {
        item = item.trim();
        if (!item) return;
        let label, cb;
        const ci = item.search(/[:：]/);
        if (ci >= 0) { label = item.slice(0, ci); cb = item.slice(ci + 1); }
        else { label = item; cb = item; }
        label = label.trim().slice(0, 60);
        if (!label) return;
        const url = tgbButtonUrl(cb);
        row.push({ label: label, cb: cb.trim().slice(0, 60), url: url });
      });
      if (row.length) rows.push(row);
    });
  if (!rows.length) return [];
  const lay = String(layout || "").trim();
  if (lay.indexOf("全部") === 0 || lay.toLowerCase() === "row" || lay.toLowerCase() === "single") {
    return [[].concat.apply([], rows)];
  }
  const m = /\d+/.exec(lay);
  const n = m ? parseInt(m[0], 10) : 0;
  if (n > 0 && lay.toLowerCase() !== "auto") {
    const flat = [].concat.apply([], rows), out = [];
    for (let i = 0; i < flat.length; i += n) out.push(flat.slice(i, i + n));
    return out;
  }
  return rows;
}
function tgbKbPreviewHtml(raw, layout) {
  const rows = tgbParseKeyboard(raw, layout);
  if (!rows.length) return '<div class="tgb-kb-prev-empty">暂无按钮（填写上方按钮后在此预览排列效果）</div>';
  return rows.map(function (row) {
    return '<div class="tgb-kb-prev-row">' + row.map(function (b) {
      const tip = b.url ? ("跳转链接：" + b.url) : ("回调：" + b.cb);
      return '<span class="tgb-kb-prev-btn' + (b.url ? " is-url" : "") + '" title="' + tgbEsc(tip) + '">' +
        tgbEsc(b.label) + (b.url ? '<span class="tgb-kb-prev-arr">↗</span>' : "") + "</span>";
    }).join("") + "</div>";
  }).join("");
}
function tgbKbPreviewRefresh() {
  const n = tgbGraph().nodes.find(function (x) { return x.id === TGB.selectedId; });
  document.querySelectorAll(".tgb-kb-prev").forEach(function (box) {
    const root = box.closest(".tgb-node-form") || $("tgbInspector");
    if (!root) return;
    const rawEl = root.querySelector('textarea[data-k="keyboard"], textarea[data-k="buttons"]');
    const layEl = root.querySelector('select[data-k="layout"]');
    const raw = rawEl ? rawEl.value : ((n && n.params && (n.params.keyboard || n.params.buttons)) || "");
    const lay = layEl ? layEl.value : ((n && n.params && n.params.layout) || "");
    box.innerHTML = tgbKbPreviewHtml(raw, lay);
  });
}

/* ---------- 可视化选择 / 设置按钮（把系统已设置的按钮全部列出供点选） ---------- */
function tgbKbRowsFromText(raw) {
  return tgbParseKeyboard(raw == null ? "" : raw, "auto").map(function (row) {
    return row.map(function (b) { return { label: b.label, cb: b.cb }; });
  });
}
function tgbKbRowsToText(rows) {
  return (rows || []).map(function (row) {
    return (row || []).map(function (b) {
      const l = String(b.label || "").trim();
      const c = String(b.cb || "").trim();
      return c && c !== l ? (l + ":" + c) : l;
    }).filter(Boolean).join(",");
  }).filter(Boolean).join("\n");
}
function tgbKbSystemButtons() {
  const groups = [], seen = Object.create(null);
  const push = function (g, it) {
    if (!it || !it.label) return;
    const sig = String(it.label) + "\u0001" + String(it.cb || "");
    if (seen[sig]) return;
    seen[sig] = 1;
    g.items.push(it);
  };
  const nodes = (tgbGraph().nodes || []);
  // 1) 底部菜单命令（菜单设置节点）
  const gMenu = { key: "menu", name: "底部菜单命令", ico: "bi-list-task", items: [] };
  tgbSimMenuCommands().forEach(function (c) {
    push(gMenu, { label: c.description || ("/" + c.command), cb: "/" + c.command, desc: "命令 /" + c.command });
  });
  if (gMenu.items.length) groups.push(gMenu);
  // 2) 命令触发节点
  const gCmd = { key: "command", name: "命令触发", ico: "bi-terminal", items: [] };
  nodes.forEach(function (n) {
    if (n.type !== "trigger.command") return;
    const c = String(((n.params || {}).command) || "").trim();
    if (c) push(gCmd, { label: c.replace(/^\//, "") || c, cb: c, desc: "发送 " + c });
  });
  if (gCmd.items.length) groups.push(gCmd);
  // 3) 按钮回调触发节点（多值拆分）
  const gCb = { key: "callback", name: "按钮回调", ico: "bi-hand-index-thumb", items: [] };
  nodes.forEach(function (n) {
    if (n.type !== "trigger.callback") return;
    String(((n.params || {}).callback) || "").replace(/\|/g, "\n").replace(/[;；]/g, "\n")
      .split(/[\r\n,，]/).forEach(function (v) {
        v = v.trim(); if (!v) return;
        const ci = v.search(/[:：]/);
        const label = ci >= 0 ? v.slice(0, ci).trim() : v;
        const cb = (ci >= 0 ? v.slice(ci + 1).trim() : v) || label;
        if (label) push(gCb, { label: label, cb: cb, desc: "回调 " + cb });
      });
  });
  if (gCb.items.length) groups.push(gCb);
  // 4) 流程中其它节点已设置的按钮
  const gNode = { key: "nodes", name: "流程中已设置的按钮", ico: "bi-grid", items: [] };
  nodes.forEach(function (n) {
    const p = n.params || {};
    const raw = p.keyboard || p.buttons || "";
    if (!raw) return;
    tgbParseKeyboard(raw, "auto").forEach(function (row) {
      row.forEach(function (b) {
        push(gNode, { label: b.label, cb: b.cb, desc: "来自「" + (n.label || tgbNodeSpec(n.type).name) + "」" });
      });
    });
  });
  if (gNode.items.length) groups.push(gNode);
  // 5) 常用预设
  groups.push({ key: "preset", name: "常用预设按钮", ico: "bi-stars", items: [
    { label: "帮助", cb: "/help", desc: "发送 /help" },
    { label: "主菜单", cb: "/menu", desc: "发送 /menu" },
    { label: "开始", cb: "/start", desc: "发送 /start" },
    { label: "返回", cb: "back", desc: "回调 back" },
    { label: "取消", cb: "cancel", desc: "回调 cancel" },
    { label: "确认", cb: "confirm", desc: "回调 confirm" },
    { label: "是", cb: "yes", desc: "回调 yes" },
    { label: "否", cb: "no", desc: "回调 no" },
  ]});
  return groups;
}
let tgbKbVizPos = null;
function tgbKbVizBox() {
  let el = $("tgbKbViz");
  if (el) return el;
  el = document.createElement("div");
  el.id = "tgbKbViz";
  el.className = "tgb-kb-viz";
  el.style.display = "none";
  (document.body || document.documentElement).appendChild(el);
  tgbKbVizBind(el);
  return el;
}
function tgbKbVizLayoutHtml(cur) {
  const opts = ["自动（按输入分行）", "每行 1 个（竖排）", "每行 2 个", "每行 3 个", "每行 4 个", "全部排成一行"];
  return opts.map(function (o) {
    return '<option value="' + tgbEsc(o) + '"' + (String(cur || opts[0]) === String(o) ? " selected" : "") +
      ">" + tgbEsc(o) + "</option>";
  }).join("");
}
function tgbKbVizLayoutPerRow(layout) {
  const lay = String(layout || "").trim();
  if (!lay || lay.indexOf("自动") === 0 || lay.toLowerCase() === "auto") return 0;
  if (lay.indexOf("全部") === 0 || lay.toLowerCase() === "row" || lay.toLowerCase() === "single") return Infinity;
  const m = /\d+/.exec(lay);
  return m ? parseInt(m[0], 10) : 0;
}
function tgbKbVizCloneRows(rows) {
  return (rows || []).map(function (r) {
    return (r || []).map(function (b) { return { label: b.label, cb: b.cb }; });
  });
}
function tgbKbVizFlatten(rows) {
  return [].concat.apply([], (rows || []).map(function (r) { return r || []; }));
}
function tgbKbVizSyncAutoRows() {
  const st = TGB.kbViz;
  if (!st || !st.autoRows) return;
  const flat = tgbKbVizFlatten(st.rows), out = [];
  let idx = 0;
  st.autoRows.forEach(function (r) {
    const take = Math.max(1, (r || []).length);
    const seg = flat.slice(idx, idx + take);
    idx += take;
    if (seg.length) out.push(seg);
  });
  while (idx < flat.length) out.push([flat[idx++]]);
  st.autoRows = out.length ? out : [[]];
}
/* 按当前布局把按钮实时重新分行排序（自动布局保留手动分行） */
function tgbKbVizReflow(render) {
  const st = TGB.kbViz; if (!st) return;
  const per = tgbKbVizLayoutPerRow(st.layout);
  if (per > 0) {
    const flat = tgbKbVizFlatten(st.rows), out = [];
    if (isFinite(per)) {
      for (let i = 0; i < flat.length; i += per) out.push(flat.slice(i, i + per));
    } else if (flat.length) {
      out.push(flat);
    }
    st.rows = out.length ? out : [[]];
    tgbKbVizSyncAutoRows();
  } else {
    st.autoRows = tgbKbVizCloneRows(st.rows);
  }
  tgbKbVizSyncAdded();
  if (render !== false) tgbKbVizRender();
}
function tgbKbVizLiveRefresh() {
  const st = TGB.kbViz, box = $("tgbKbVizLive");
  if (!st || !box) return;
  box.innerHTML = tgbKbPreviewHtml(tgbKbRowsToText(st.rows), st.layout);
}
function tgbKbVizRender() {
  const el = $("tgbKbViz"), st = TGB.kbViz;
  if (!el || !st) return;
  tgbKbVizConfirmClose();
  const per = tgbKbVizLayoutPerRow(st.layout);
  const maxLen = st.rows.reduce(function (a, r) { return Math.max(a, r.length); }, 0);
  const cols = (per > 0 && isFinite(per)) ? per : Math.max(2, maxLen);
  const layTip = per > 0
    ? (isFinite(per) ? "每行 " + per + " 个 · 拖动 ⋮⋮ 排序" : "全部一行 · 拖动 ⋮⋮ 排序")
    : "按输入分行 · 拖动 ⋮⋮ 排序";
  const sys = tgbKbSystemButtons();
  const kw = String(st.kw || "").trim().toLowerCase();
  const sysHtml = sys.map(function (g, gi) {
    const items = g.items.filter(function (it) {
      return !kw || String(it.label).toLowerCase().indexOf(kw) >= 0 ||
        String(it.cb).toLowerCase().indexOf(kw) >= 0 || String(it.desc || "").toLowerCase().indexOf(kw) >= 0;
    });
    if (!items.length) return "";
    return '<div class="tgb-kbv-grp"><div class="tgb-kbv-grp-hd"><i class="bi ' + tgbEsc(g.ico) +
      '"></i> ' + tgbEsc(g.name) + '<span>' + items.length + "</span></div>" +
      '<div class="tgb-kbv-chips">' + items.map(function (it) {
        const sig = String(it.label) + "\u0001" + String(it.cb || "");
        const added = st.added && st.added[sig];
        return '<button type="button" class="tgb-kbv-chip' + (added ? " is-added" : "") +
          '" data-kbv-sys="' + gi + ":" + g.items.indexOf(it) + '" title="' + tgbEsc(it.desc || (it.cb || "")) + '">' +
          '<span class="lbl">' + tgbEsc(it.label) + '</span><span class="val">' + tgbEsc(it.cb || "") + "</span>" +
          (added ? '<i class="bi bi-check2"></i>' : '<i class="bi bi-plus-lg"></i>') + "</button>";
      }).join("") + "</div></div>";
  }).join("") || '<div class="tgb-kbv-empty">没有匹配的按钮</div>';
  const cnt = st.rows.reduce(function (a, r) { return a + r.length; }, 0);
  const rowsHtml = st.rows.map(function (row, ri) {
    const items = row.map(function (b, ii) {
      return '<div class="tgb-kbv-item" data-r="' + ri + '" data-i="' + ii + '">' +
        '<span class="tgb-kbv-grip" title="拖动调整按钮顺序"><i class="bi bi-grip-vertical"></i></span>' +
        '<input data-f="label" data-r="' + ri + '" data-i="' + ii + '" value="' + tgbEsc(b.label) +
          '" placeholder="按钮标签">' +
        '<input data-f="cb" data-r="' + ri + '" data-i="' + ii + '" value="' + tgbEsc(b.cb) +
          '" placeholder="回调值 / 网址 / @群">' +
        '<button type="button" data-kbv-del="' + ri + ":" + ii + '" title="删除按钮"><i class="bi bi-x"></i></button></div>';
    }).join("");
    return '<div class="tgb-kbv-row" style="--kbv-cols:' + cols + '"><div class="tgb-kbv-row-hd"><span>第 ' + (ri + 1) + " 行</span>" +
      '<button type="button" data-kbv-row-up="' + ri + '" title="上移"><i class="bi bi-arrow-up"></i></button>' +
      '<button type="button" data-kbv-row-down="' + ri + '" title="下移"><i class="bi bi-arrow-down"></i></button>' +
      '<button type="button" data-kbv-row-del="' + ri + '" title="删除整行"><i class="bi bi-trash"></i></button></div>' +
      '<div class="tgb-kbv-row-items">' + items +
      '<button type="button" class="tgb-kbv-add-item" data-kbv-add-item="' + ri + '"><i class="bi bi-plus"></i> 添加按钮</button>' +
      "</div></div>";
  }).join("") || '<div class="tgb-kbv-empty">暂无按钮，点左侧系统按钮加入或「新增一行」</div>';
  el.innerHTML =
    '<div class="tgb-kbv-hd" id="tgbKbVizHd"><i class="bi bi-grid-3x3-gap"></i>' +
      '<div class="tgb-kbv-hd-tx"><b>可视化选择 / 设置按钮</b><span>点选系统已设置的按钮加入，或直接编辑标签与回调</span></div>' +
      '<input class="tgb-kbv-search" id="tgbKbVizSearch" value="' + tgbEsc(st.kw || "") + '" placeholder="搜索系统按钮…">' +
      '<button type="button" class="tgb-kbv-x" data-kbv-close title="关闭"><i class="bi bi-x-lg"></i></button></div>' +
    '<div class="tgb-kbv-main">' +
      '<div class="tgb-kbv-sys"><div class="tgb-kbv-colhd"><i class="bi bi-collection"></i> 系统已设置按钮' +
        '<button type="button" class="tgb-kbv-mini" data-kbv-sel-all="1">全选预设回调</button></div>' +
        '<div class="tgb-kbv-groups">' + sysHtml + "</div></div>" +
      '<div class="tgb-kbv-cur"><div class="tgb-kbv-colhd"><i class="bi bi-ui-checks-grid"></i> 当前按钮 <em>' + cnt +
        ' 个</em><button type="button" class="tgb-kbv-mini" data-kbv-add-row="1"><i class="bi bi-plus"></i> 新增一行</button>' +
        '<button type="button" class="tgb-kbv-mini" data-kbv-clear="1">清空</button></div>' +
        '<div class="tgb-kbv-rows">' + rowsHtml + "</div>" +
        '<div class="tgb-kbv-live"><span>实时效果</span><div class="tgb-kb-prev" id="tgbKbVizLive">' +
          tgbKbPreviewHtml(tgbKbRowsToText(st.rows), st.layout) + "</div></div>" +
        '<div class="tgb-kbv-foot"><label>按钮布局 <select data-kbv-layout="1">' + tgbKbVizLayoutHtml(st.layout) +
          '</select></label><span class="tgb-kbv-tip">' + tgbEsc(layTip) + '</span>' +
          '<button type="button" class="tgb-btn" data-kbv-cancel="1">取消</button>' +
          '<button type="button" class="tgb-btn primary" data-kbv-apply="1"><i class="bi bi-check-lg"></i> 应用</button></div></div>' +
    "</div>";
}
function tgbKbVizSyncAdded() {
  const st = TGB.kbViz; if (!st) return;
  const added = Object.create(null);
  st.rows.forEach(function (r) {
    r.forEach(function (b) {
      added[String(b.label || "") + "\u0001" + String(b.cb || "")] = 1;
    });
  });
  st.added = added;
}
function tgbKbVizOpen(root, btn) {
  const ta = root && root.querySelector('textarea[data-k="keyboard"], textarea[data-k="buttons"]');
  if (!ta) { toast("未找到按钮输入框", "err"); return; }
  const layEl = root.querySelector('select[data-k="layout"]');
  const rows = tgbKbRowsFromText(ta.value);
  if (!rows.length) rows.push([]);
  TGB.kbViz = { ta: ta, layoutEl: layEl, layout: layEl ? layEl.value : "", rows: rows,
    autoRows: tgbKbVizCloneRows(rows), kw: "" };
  const el = tgbKbVizBox();
  tgbKbVizReflow();
  el.style.display = "flex";
  if (tgbKbVizPos) {
    el.style.left = Math.max(0, Math.min(tgbKbVizPos.left, window.innerWidth - 120)) + "px";
    el.style.top = Math.max(0, Math.min(tgbKbVizPos.top, window.innerHeight - 40)) + "px";
  } else {
    const w = Math.min(980, window.innerWidth - 40), h = Math.min(640, window.innerHeight - 40);
    el.style.width = w + "px"; el.style.height = h + "px";
    el.style.left = Math.max(12, Math.round((window.innerWidth - w) / 2)) + "px";
    el.style.top = Math.max(12, Math.round((window.innerHeight - h) / 2)) + "px";
  }
}
/* 自定义删除二次确认悬浮框（覆盖在按钮选择器内，不用原生 confirm） */
function tgbKbVizConfirm(title, desc, onYes, yesText) {
  const el = $("tgbKbViz");
  if (!el) return;
  tgbKbVizConfirmClose();
  TGB.kbVizConfirm = onYes;
  const wrap = document.createElement("div");
  wrap.className = "tgb-kbv-cf-wrap";
  wrap.innerHTML =
    '<div class="tgb-kbv-cf" id="tgbKbVizConfirm">' +
      '<div class="tgb-kbv-cf-hd"><i class="bi bi-exclamation-triangle-fill"></i><b>' + tgbEsc(title) + "</b>" +
        '<button type="button" class="tgb-kbv-cf-x" data-kbv-cf-no title="关闭"><i class="bi bi-x-lg"></i></button></div>' +
      '<div class="tgb-kbv-cf-bd">' + tgbEsc(desc) + "</div>" +
      '<div class="tgb-kbv-cf-ft">' +
        '<button type="button" class="tgb-btn" data-kbv-cf-no>取消</button>' +
        '<button type="button" class="tgb-btn danger" data-kbv-cf-yes><i class="bi bi-trash"></i> ' +
          tgbEsc(yesText || "确认删除") + "</button></div>" +
    "</div>";
  el.appendChild(wrap);
  const yes = wrap.querySelector("[data-kbv-cf-yes]");
  if (yes) yes.focus();
}
function tgbKbVizConfirmClose() {
  const el = $("tgbKbViz"), wrap = el && el.querySelector(".tgb-kbv-cf-wrap");
  if (wrap) wrap.remove();
  TGB.kbVizConfirm = null;
}
function tgbKbVizClose() {
  const el = $("tgbKbViz");
  if (el) el.style.display = "none";
  TGB.kbVizConfirm = null;
  TGB.kbViz = null;
}
function tgbKbVizApply() {
  const st = TGB.kbViz;
  if (!st) { tgbKbVizClose(); return; }
  tgbKbVizReflow(false);
  const clean = st.rows.map(function (r) {
    return r.filter(function (b) { return String(b.label || "").trim(); });
  }).filter(function (r) { return r.length; });
  st.ta.value = tgbKbRowsToText(clean);
  st.ta.dispatchEvent(new Event("input", { bubbles: true }));
  st.ta.dispatchEvent(new Event("change", { bubbles: true }));
  if (st.layoutEl && st.layoutEl.value !== st.layout) {
    st.layoutEl.value = st.layout;
    st.layoutEl.dispatchEvent(new Event("change", { bubbles: true }));
  }
  tgbKbVizClose();
  toast("按钮已更新", "ok");
}
function tgbKbVizBind(el) {
  // 拖动标题栏
  let drag = null;
  el.addEventListener("mousedown", function (e) {
    if (!e.target.closest("input, textarea, select, .tgb-kbv-grip")) e.preventDefault();
    if (e.target.closest(".tgb-kbv-hd") && !e.target.closest("input, button")) {
      e.preventDefault();
      drag = { dx: e.clientX - el.offsetLeft, dy: e.clientY - el.offsetTop };
      const mv = function (ev) {
        if (!drag) return;
        el.style.left = Math.max(0, Math.min(ev.clientX - drag.dx, window.innerWidth - 80)) + "px";
        el.style.top = Math.max(0, Math.min(ev.clientY - drag.dy, window.innerHeight - 40)) + "px";
      };
      const up = function () {
        drag = null;
        tgbKbVizPos = { left: parseInt(el.style.left, 10) || 0, top: parseInt(el.style.top, 10) || 0 };
        window.removeEventListener("mousemove", mv); window.removeEventListener("mouseup", up);
      };
      window.addEventListener("mousemove", mv); window.addEventListener("mouseup", up);
      return;
    }
    const st = TGB.kbViz; if (!st) return;
    const t = e.target;
    // 二次确认浮层优先处理，避免点击穿透到下面的编辑控件
    const cfYes = t.closest("[data-kbv-cf-yes]");
    if (cfYes) {
      const fn = TGB.kbVizConfirm;
      tgbKbVizConfirmClose();
      if (fn) fn();
      return;
    }
    if (t.closest("[data-kbv-cf-no]") || t.classList.contains("tgb-kbv-cf-wrap")) {
      tgbKbVizConfirmClose();
      return;
    }
    if (TGB.kbVizConfirm) return;
    const grip = t.closest(".tgb-kbv-grip");
    if (grip) {
      const item = grip.closest(".tgb-kbv-item");
      if (item) {
        item.draggable = true;
        const clr = function () { item.draggable = false; window.removeEventListener("mouseup", clr); };
        window.addEventListener("mouseup", clr);
      }
      return;
    }
    if (t.closest('[data-kbv-close], [data-kbv-cancel]')) { tgbKbVizClose(); return; }
    if (t.closest('[data-kbv-apply]')) { tgbKbVizApply(); return; }
    const sys = t.closest("[data-kbv-sys]");
    if (sys) {
      const parts = sys.dataset.kbvSys.split(":");
      const g = tgbKbSystemButtons()[Number(parts[0])];
      const it = g && g.items[Number(parts[1])];
      if (it) {
        if (!st.rows.length) st.rows.push([]);
        st.rows[st.rows.length - 1].push({ label: it.label, cb: it.cb });
        tgbKbVizReflow();
      }
      return;
    }
    if (t.closest('[data-kbv-sel-all]')) {
      const g = tgbKbSystemButtons().find(function (x) { return x.key === "callback"; });
      if (g) {
        if (!st.rows.length) st.rows.push([]);
        g.items.forEach(function (it) { st.rows[st.rows.length - 1].push({ label: it.label, cb: it.cb }); });
        tgbKbVizReflow();
      }
      return;
    }
    if (t.closest('[data-kbv-add-row]')) { st.rows.push([{ label: "", cb: "" }]); tgbKbVizReflow(); return; }
    if (t.closest('[data-kbv-clear]')) {
      const total = st.rows.reduce(function (a, r) { return a + r.length; }, 0);
      if (!total) return;
      tgbKbVizConfirm("清空全部按钮", "确定清空当前全部 " + total + " 个按钮吗？清空后可重新点选或添加。", function () {
        if (TGB.kbViz !== st) return;
        st.rows = [[]]; st.autoRows = [[]]; tgbKbVizReflow();
      }, "确认清空");
      return;
    }
    const ai = t.closest("[data-kbv-add-item]");
    if (ai) { st.rows[Number(ai.dataset.kbvAddItem)].push({ label: "", cb: "" }); tgbKbVizReflow(); return; }
    const dl = t.closest("[data-kbv-del]");
    if (dl) {
      const p = dl.dataset.kbvDel.split(":");
      const ri = Number(p[0]), ii = Number(p[1]);
      const b = st.rows[ri] && st.rows[ri][ii];
      tgbKbVizConfirm("删除按钮", "确定删除按钮「" + ((b && b.label) || "未命名") + "」吗？", function () {
        if (TGB.kbViz !== st || !st.rows[ri]) return;
        st.rows[ri].splice(ii, 1);
        st.rows = st.rows.filter(function (r) { return r.length; });
        if (!st.rows.length) st.rows.push([]);
        tgbKbVizReflow();
      });
      return;
    }
    const rdl = t.closest("[data-kbv-row-del]");
    if (rdl) {
      const ri = Number(rdl.dataset.kbvRowDel);
      const names = (st.rows[ri] || []).map(function (b) { return b.label || "未命名"; }).join("、") || "空行";
      tgbKbVizConfirm("删除整行", "确定删除第 " + (ri + 1) + " 行（" + names + "）吗？", function () {
        if (TGB.kbViz !== st) return;
        st.rows.splice(ri, 1);
        if (!st.rows.length) st.rows.push([]);
        tgbKbVizReflow();
      });
      return;
    }
    const up = t.closest("[data-kbv-row-up]"), dn = t.closest("[data-kbv-row-down]");
    if (up || dn) {
      const ri = Number((up || dn).dataset.kbvRowUp || (up || dn).dataset.kbvRowDown);
      const ni = ri + (up ? -1 : 1);
      if (st.rows[ni]) { const tmp = st.rows[ri]; st.rows[ri] = st.rows[ni]; st.rows[ni] = tmp; tgbKbVizReflow(); }
      return;
    }
  });
  // 按钮卡片拖动实时排序
  let dragItem = null;
  const flatIndexOf = function (item) {
    return Array.prototype.indexOf.call(el.querySelectorAll(".tgb-kbv-item"), item);
  };
  const clearDragMarks = function () {
    el.querySelectorAll(".tgb-kbv-item.is-dragging, .tgb-kbv-item.is-over").forEach(function (x) {
      x.classList.remove("is-dragging", "is-over");
      x.draggable = false;
    });
    dragItem = null;
  };
  el.addEventListener("dragstart", function (e) {
    const it = e.target.closest(".tgb-kbv-item");
    if (!it || !TGB.kbViz || !it.draggable) { e.preventDefault(); return; }
    dragItem = it;
    it.classList.add("is-dragging");
    e.dataTransfer.effectAllowed = "move";
    try { e.dataTransfer.setData("text/plain", String(flatIndexOf(it))); } catch (_) {}
  });
  el.addEventListener("dragover", function (e) {
    if (!dragItem || !TGB.kbViz) return;
    const it = e.target.closest(".tgb-kbv-item");
    if (!it || it === dragItem) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
    el.querySelectorAll(".tgb-kbv-item.is-over").forEach(function (x) { x.classList.remove("is-over"); });
    it.classList.add("is-over");
  });
  el.addEventListener("drop", function (e) {
    const st = TGB.kbViz;
    if (!dragItem || !st) return;
    const it = e.target.closest(".tgb-kbv-item");
    if (it && it !== dragItem) {
      e.preventDefault();
      const from = flatIndexOf(dragItem), to = flatIndexOf(it);
      const flat = tgbKbVizFlatten(st.rows);
      if (flat[from]) {
        const moved = flat.splice(from, 1)[0];
        flat.splice(to, 0, moved);
        st.rows = [flat];
        tgbKbVizReflow();
      }
    }
    clearDragMarks();
  });
  el.addEventListener("dragend", clearDragMarks);
  el.addEventListener("input", function (e) {
    const st = TGB.kbViz; if (!st) return;
    if (e.target.id === "tgbKbVizSearch") {
      st.kw = e.target.value;
      const pos = e.target.selectionStart;
      tgbKbVizRender();
      const s = $("tgbKbVizSearch"); if (s) { s.focus(); try { s.setSelectionRange(pos, pos); } catch (_) {} }
      return;
    }
    const f = e.target.dataset.f;
    if (f) {
      const ri = Number(e.target.dataset.r), ii = Number(e.target.dataset.i);
      if (st.rows[ri] && st.rows[ri][ii]) {
        st.rows[ri][ii][f] = e.target.value;
        tgbKbVizSyncAdded();
        tgbKbVizLiveRefresh();
      }
    }
  });
  el.addEventListener("change", function (e) {
    const st = TGB.kbViz;
    if (!st || !e.target.dataset.kbvLayout) return;
    const wasAuto = tgbKbVizLayoutPerRow(st.layout) === 0;
    st.layout = e.target.value;
    if (wasAuto) st.autoRows = tgbKbVizCloneRows(st.rows);
    if (tgbKbVizLayoutPerRow(st.layout) === 0 && st.autoRows) st.rows = tgbKbVizCloneRows(st.autoRows);
    tgbKbVizReflow();
  });
  el.addEventListener("keydown", function (e) {
    if (TGB.kbVizConfirm) {
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); tgbKbVizConfirmClose(); return; }
      if (e.key === "Enter") {
        e.preventDefault(); e.stopPropagation();
        const fn = TGB.kbVizConfirm; tgbKbVizConfirmClose(); if (fn) fn();
        return;
      }
    }
    if (e.key === "Escape" && TGB.kbViz) { e.preventDefault(); e.stopPropagation(); tgbKbVizClose(); }
  });
}
/* ---------- 大悬浮框右侧「实时效果」预览 ---------- */
function tgbNfSampleVars() {
  const d = TGB.draft || {};
  return {
    first_name: "小明", last_name: "张", username: "xiaoming",
    bot_name: d.name || "SaveVideo", chat_id: "10001", user_id: "10001",
    text: "/start", command: "/start", args: "示例参数",
    callback: "help", cb_key: "del", cb_arg: "123", cb_p1: "123", cb_p2: "cat=5",
    cb_m1: "88", cb_m2: "apple", message_id: "42", date: "今天",
    media_type: "photo", file_name: "example.jpg", caption: "示例说明",
    member_names: "小明、小红", http_response: "{}"
  };
}
function tgbNfSampleVal(k) {
  if (k.indexOf("vars.") === 0) {
    const nm = k.slice(5);
    const hit = (TGB.customVars || []).filter(function (r) { return r && r.name === nm; })[0];
    if (hit) return String(hit.value == null ? "" : hit.value);
    return "示例值";
  }
  if (TGB.nfRealNow && Object.prototype.hasOwnProperty.call(TGB.nfRealNow, k)) return TGB.nfRealNow[k];
  const vars = tgbNfSampleVars();
  return Object.prototype.hasOwnProperty.call(vars, k) ? vars[k] : null;
}
/* 该变量当前显示的是否为真实值（否则为示例值） */
function tgbNfValIsReal(k) {
  if (String(k || "").indexOf("vars.") === 0) {
    const nm = String(k).slice(5);
    return !!(TGB.customVars || []).filter(function (r) { return r && r.name === nm; })[0];
  }
  return !!(TGB.nfRealNow && Object.prototype.hasOwnProperty.call(TGB.nfRealNow, k));
}
/* 从节点参数中收集用到的 {{变量}} 名 */
function tgbNfVarsInNode(n) {
  const out = [], seen = {};
  let txt = "";
  try { txt = JSON.stringify((n && n.params) || {}); } catch (e) { txt = ""; }
  const re = /\{\{\s*([\w.]+)\s*\}\}/g;
  let m;
  while ((m = re.exec(txt)) !== null) {
    const k = m[1];
    if (!seen[k]) { seen[k] = 1; out.push(k); }
  }
  return out;
}
function tgbNfRenderText(raw) {
  return String(raw == null ? "" : raw).replace(/\{\{\s*([\w.]+)\s*\}\}/g, function (m, k) {
    const v = tgbNfSampleVal(k);
    return v == null ? m : v;
  });
}
/* 真实 Telegram 会把 /命令、#话题标签、@用户名高亮为蓝色可点击文本 */
function tgbNfLinkify(s) {
  return String(s)
    .replace(/(^|[^A-Za-z0-9_:/.@#-])(\/[A-Za-z][A-Za-z0-9_-]{0,31}(?:@[A-Za-z0-9_]{3,32})?)(?![A-Za-z0-9_\/-])/g,
      function (m, pre, cmd) { return pre + '<span class="tgb-nfp-cmd">' + cmd + "</span>"; })
    .replace(/(^|[^A-Za-z0-9_:/.@#-])(#[A-Za-z0-9_]+)(?![A-Za-z0-9_])/g,
      function (m, pre, tag) { return pre + '<span class="tgb-nfp-tag">' + tag + "</span>"; })
    .replace(/(^|[^A-Za-z0-9_:/.@#-])(@[A-Za-z0-9_]{3,32})(?![A-Za-z0-9_])/g,
      function (m, pre, at) { return pre + '<span class="tgb-nfp-tag">' + at + "</span>"; });
}
function tgbNfFmtText(s) {
  return tgbNfLinkify(tgbEsc(s).replace(/\n/g, "<br>"));
}
/* 渲染消息文本：把点选中的 {{变量}} 对应示例值高亮，点击不同变量时实时效果即时切换 */
function tgbNfRenderMarkup(raw, markVar) {
  const src = String(raw == null ? "" : raw);
  const re = /\{\{\s*([\w.]+)\s*\}\}/g;
  let out = "", last = 0, m;
  while ((m = re.exec(src)) !== null) {
    out += tgbNfFmtText(src.slice(last, m.index));
    const v = tgbNfSampleVal(m[1]);
    const txt = v == null ? m[0] : v;
    out += (markVar && m[1] === markVar)
      ? '<span class="tgb-nfp-var-on" title="' + tgbEsc(m[0]) + '">' + tgbEsc(txt) + "</span>"
      : tgbEsc(txt);
    last = re.lastIndex;
  }
  return out + tgbNfFmtText(src.slice(last));
}
function tgbNfKbHtml(raw, layout, markVar) {
  const rows = tgbParseKeyboard(raw, layout);
  if (!rows.length) return "";
  return '<div class="tgb-sim-kb">' + rows.map(function (row) {
    return '<div class="tgb-sim-kb-row">' + row.map(function (b) {
      return '<span class="tgb-nfp-kb' + (b.url ? " is-url" : "") + '" title="' +
        tgbEsc(b.url ? ("跳转：" + b.url) : ("回调：" + b.cb)) + '">' +
        tgbNfRenderMarkup(b.label, markVar) + (b.url ? '<span class="tgb-sim-kb-arr">↗</span>' : "") + "</span>";
    }).join("") + "</div>";
  }).join("") + "</div>";
}
function tgbNfBubble(textHtml, kbHtml, extraCls) {
  const time = '<span class="tgb-sim-tm">15:20<i class="bi bi-check2"></i></span>';
  // 含代码块等块级元素时，时间独占一行右对齐（与真实 Telegram 一致）
  const blocky = /<(?:pre|div)\b/.test(textHtml || "");
  const tx = textHtml
    ? (blocky
        ? '<div class="tgb-sim-tx">' + textHtml + '</div><div class="tgb-sim-tm-alone">' + time + "</div>"
        : '<div class="tgb-sim-tx">' + textHtml + time + "</div>")
    : '<div class="tgb-sim-tm-alone">' + time + "</div>";
  return '<div class="tgb-sim-row bot tgb-nfp-row ' + (extraCls || "") + '">' +
    '<div class="tgb-sim-msg"><div class="tgb-sim-bub">' + tx +
      "</div>" + (kbHtml || "") + "</div></div>";
}
function tgbNfSummaryHtml(spec, n, markVar) {
  const p = n.params || {};
  const richList = TGB_RICH_FIELDS[n.type] || [];
  const fields = (spec.fields || []).map(function (f) {
    let raw = p[f.key] == null ? (f.value || "") : p[f.key];
    if (richList.indexOf(f.key) >= 0) {
      const pm = String(p.parse_mode || "").trim();
      raw = p[f.key + (TGB_FMT_SUFS[pm] || "")] || p[f.key] || (f.value || "");
    }
    const val = tgbNfRenderText(raw);
    const markup = String(raw == null ? "" : raw).replace(/\{\{\s*([\w.]+)\s*\}\}/g, function (m, k) {
      const v = tgbNfSampleVal(k);
      const txt = v == null ? m : v;
      return (markVar && k === markVar)
        ? '<span class="tgb-nfp-var-on" title="' + tgbEsc(m) + '">' + tgbEsc(txt) + "</span>"
        : tgbEsc(txt);
    });
    return '<div class="tgb-nfp-kv"><span class="k">' + tgbEsc(f.label) + "</span>" +
      '<span class="v' + (val ? "" : " empty") + '">' +
      (val ? (markup.length > 160 ? tgbEsc(val.slice(0, 160) + "…") : markup) : "（空）") + "</span></div>";
  }).join("");
  return '<div class="tgb-nfp-card"><div class="tgb-nfp-card-hd"><i class="bi ' + tgbEsc(spec.icon) +
    '" style="color:' + tgbEsc(spec.color) + '"></i> 节点参数预览</div>' +
    '<div class="tgb-nfp-kvs">' + (fields || '<div class="tgb-nfp-empty">无参数</div>') + "</div></div>";
}
/* ---------- 数据库查询：实时效果按所选渲染模式把消息模板渲染成 Telegram 气泡 ---------- */
/* 规范化 parse_mode（兼容大小写不一致的历史数据） */
function tgbNfModeNorm(mode) {
  const m = String(mode == null ? "" : mode).trim().toLowerCase();
  if (m === "html") return "HTML";
  if (m === "markdownv2") return "MarkdownV2";
  if (m === "markdown") return "Markdown";
  return "";
}
/* 按 parse_mode 取模板字段（与后端 _tpl_by_mode 一致：优先模式后缀键，空则回退 base 键） */
function tgbNfTplByMode(p, base) {
  const mode = tgbNfModeNorm(p.parse_mode);
  const hit = p[base + (TGB_FMT_SUFS[mode] || "")];
  return String((hit != null && hit !== "") ? hit : (p[base] == null ? "" : p[base]));
}
/* 数据库查询预览数据：有「运行测试」的真实结果用真实结果，否则按 SQL 列名造两行示例数据 */
function tgbNfDbqData(n, p) {
  const tr = TGB.nfTestResult;
  if (tr && !tr.error && tr.nodeId === n.id && tr.res && Array.isArray(tr.res.rows)) {
    return { cols: (tr.res.columns || []).map(String), rows: tr.res.rows || [], real: true };
  }
  const cols = tgbSqlSelectCols(String(p.sql == null ? "" : p.sql));
  const list = cols.length ? cols : ["content", "cnt"];
  const numRe = /(^|_)(cnt|count|num|total|votes?|score|amount|price|qty)(_|$)/i;
  const rows = [1, 2].map(function (idx) {
    return list.map(function (c) { return numRe.test(c) ? String(4 - idx) : ("示例" + idx); });
  });
  return { cols: list, rows: rows, real: false };
}
/* 展开数据库查询模板：{{#rows}} 逐行块（块内 {{i}} / {{row.列名}}）与 {{count}} {{columns}} {{header}} {{list}}，规则与后端 expand_db_rows_tpl 一致 */
function tgbNfDbqExpand(tpl, cols, rows, mode) {
  const html = tgbNfModeNorm(mode) === "HTML";
  const list = (cols || []).map(String);
  const header = list.join(" | ");
  const vals = function (row) {
    if (Array.isArray(row)) return row;
    if (row && typeof row === "object") return list.map(function (c) { return row[c]; });
    return [row];
  };
  const plain = function (row) {
    return vals(row).map(function (v) { return v == null ? "" : String(v); }).join(" | ").slice(0, 300);
  };
  const cell = function (row, key) {
    const vs = vals(row);
    let v = "";
    const idx = list.indexOf(key);
    if (idx >= 0 && idx < vs.length) v = vs[idx];
    else if (/^\d+$/.test(key) && Number(key) < vs.length) v = vs[Number(key)];
    v = v == null ? "" : String(v);
    return html ? v.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;") : v;
  };
  const out = String(tpl == null ? "" : tpl).replace(/\{\{#\s*rows\s*\}\}([\s\S]*?)\{\{\/\s*rows\s*\}\}/g, function (_, body) {
    if (!rows.length) return "";
    return rows.map(function (row, idx) {
      return body
        .replace(/\{\{\s*row\.([^}]+?)\s*\}\}/g, function (_, k) { return cell(row, k.trim()); })
        .replace(/\{\{\s*i\s*\}\}/g, String(idx + 1));
    }).join("\n");
  });
  const all = { count: String(rows.length), columns: header, header: header, list: rows.map(plain).join("\n") };
  return out.replace(/\{\{\s*([\w.]+)\s*\}\}/g, function (m, k) {
    if (Object.prototype.hasOwnProperty.call(all, k)) return all[k];
    if (k === "i" || k.indexOf("row.") === 0) return ""; // 块外无行上下文，真实发送时为空
    return m;
  });
}
/* 数据库查询实时效果：纯文本 / HTML / Markdown / MarkdownV2 四种渲染都走 tgbNfFmtRich，与真实发送效果一致 */
function tgbNfDbqPreviewHtml(n, p, active) {
  const mode = tgbNfModeNorm(p.parse_mode);
  const tpl = tgbNfTplByMode(p, "template");
  const data = tgbNfDbqData(n, p);
  let html, tip;
  if (!tpl.trim()) {
    // 模板留空 = 后端默认版式：🗄 + 查询返回 N 行 / 表头 / 每行一条（纯文本）
    const lines = ["查询返回 " + data.rows.length + " 行"];
    const header = data.cols.join(" | ");
    if (header) lines.push(header);
    data.rows.forEach(function (row) {
      const vs = Array.isArray(row) ? row : (row && typeof row === "object" ? data.cols.map(function (c) { return row[c]; }) : [row]);
      lines.push(vs.map(function (v) { return v == null ? "" : String(v); }).join(" | ").slice(0, 300));
    });
    html = tgbNfFmtRich("🗄 " + lines.join("\n"), "", active, true);
    tip = "未填写消息模板 · 按默认版式发送（纯文本）";
  } else {
    let raw = tgbNfDbqExpand(tpl, data.cols, data.rows, mode);
    if (!String(raw).trim()) raw = "查询没有返回数据";
    html = tgbNfFmtRich(raw, mode, active);
    tip = (data.real ? "按「运行测试」的真实查询结果渲染" : "示例数据预览 · 点「运行测试」用真实结果渲染") +
      " · 渲染模式：" + (mode || "纯文本");
  }
  return '<div class="tgb-nfp-dbq">' +
    tgbNfBubble(html || '<span class="tgb-nfp-ph">（消息内容为空）</span>', "") +
    '<div class="tgb-nfp-dbq-tip"><i class="bi bi-info-circle"></i> ' + tgbEsc(tip) + "</div></div>";
}
/* ---------- 保存类节点：展示内置写入 tgbot_saved 的 INSERT SQL 与绑定参数（与后端 add_saved 落库字段一致） ---------- */
const TGB_SAVED_COLS = ["id", "bot_id", "bot_name", "kind", "tag", "chat_id",
  "first_name", "username", "content", "extra", "target", "created_at"];
function tgbNfCopySql(text) {
  const txt = String(text == null ? "" : text);
  if (!txt) return;
  const done = function () { toast("已复制 SQL 语句", "ok"); };
  const fail = function () { toast("复制失败，请手动选中复制", "err"); };
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(txt).then(done).catch(function () {
        if (tgbPhCopyFallback(txt)) done(); else fail();
      });
    } else if (tgbPhCopyFallback(txt)) done(); else fail();
  } catch (e) { fail(); }
}
/* 与后端 _parse_kv 一致：JSON 对象或每行 键=值 */
function tgbNfParseKv(raw) {
  const s = String(raw == null ? "" : raw).trim();
  const out = {};
  if (!s) return out;
  if (s.charAt(0) === "{") {
    try {
      const o = JSON.parse(s);
      if (o && typeof o === "object" && !Array.isArray(o)) {
        Object.keys(o).forEach(function (k) {
          const kk = String(k).trim();
          if (kk) out[kk] = o[k] == null ? "" : String(o[k]);
        });
      }
    } catch (e) { /* 非法 JSON：后端按空映射处理 */ }
    return out;
  }
  s.split("\n").forEach(function (line) {
    line = line.trim();
    if (!line || line.charAt(0) === "#") return;
    const i = line.indexOf("=");
    if (i <= 0) return;
    const k = line.slice(0, i).trim();
    if (k) out[k] = line.slice(i + 1).trim();
  });
  return out;
}
/* 后端 add_saved 实际执行的参数化 INSERT（列顺序一致） */
function tgbNfSavedSqlText() {
  return "INSERT INTO tgbot_saved\n  (id, bot_id, bot_name, kind, tag, chat_id,\n   first_name, username, content, extra, target, created_at)\nVALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)";
}
function tgbNfSqlHighlight(sql, table) {
  let h = tgbEsc(sql)
    .replace(/\b(INSERT INTO|VALUES)\b/g, '<span class="tgb-sq-act">$1</span>')
    .replace(/\?/g, '<span class="tgb-sq-ph">?</span>');
  const et = tgbEsc(String(table || ""));
  if (et) {
    const idx = h.indexOf(et);
    if (idx >= 0) {
      h = h.slice(0, idx) + '<span class="tgb-sq-tbl">' + et + "</span>" + h.slice(idx + et.length);
    }
  }
  return h;
}
/* 高亮当前点选的 {{变量}}：在渲染值里首次出现该变量示例值的位置加标记 */
function tgbNfVarHi(rendered, raw, active) {
  const h = tgbEsc(String(rendered == null ? "" : rendered));
  if (!active) return h;
  const rawStr = String(raw == null ? "" : raw);
  const re = /\{\{\s*([\w.]+)\s*\}\}/g;
  let hit = false, m;
  while ((m = re.exec(rawStr)) !== null) { if (m[1] === active) { hit = true; break; } }
  if (!hit) return h;
  const sv = tgbNfSampleVal(active);
  const svEsc = tgbEsc(sv == null ? "" : String(sv));
  if (!svEsc) return h;
  const idx = h.indexOf(svEsc);
  if (idx < 0) return h;
  return h.slice(0, idx) + '<span class="tgb-nfp-var-on" title="' + tgbEsc("{{" + active + "}}") + '">' +
    svEsc + "</span>" + h.slice(idx + svEsc.length);
}
/* 自定义表列名自动匹配（与后端 _auto_field_value 规则对齐的预览实现） */
const TGB_NF_COL_ALIAS = {
  content: "text", message: "text", msg: "text", body: "text", message_text: "text",
  user_text: "text", user_message: "text", msg_content: "text", message_body: "text",
  reply: "text", description: "text",
  user_id: "chat_id", sender_id: "chat_id", from_id: "chat_id", cid: "chat_id",
  chat: "chat_id", peer_id: "chat_id", tg_id: "chat_id", group_id: "chat_id",
  user_name: "first_name", nickname: "first_name", nick: "first_name", sender: "first_name",
  from_name: "first_name", from_user: "first_name", full_name: "first_name",
  real_name: "first_name", display_name: "first_name",
  uname: "username", tg_username: "username", account: "username",
  cmd: "command", callback_data: "callback", arguments: "args", new_members: "member_names",
  media_kind: "media_type", media_id: "file_id", filename: "file_name", media_url: "file_id",
  url: "file_id", response: "http_response", resp: "http_response",
  api_response: "http_response", bot: "bot_name", botname: "bot_name",
  msg_id: "message_id", update_id: "message_id"
};
const TGB_NF_COL_ALIAS_ZH = {
  "内容": "text", "消息": "text", "消息内容": "text", "正文": "text", "文本": "text",
  "留言": "text", "回复内容": "text", "描述": "text",
  "聊天id": "chat_id", "会话id": "chat_id", "群id": "chat_id", "用户id": "chat_id",
  "发送者id": "chat_id", "会话": "chat_id", "聊天号": "chat_id", "聊天编号": "chat_id",
  "昵称": "first_name", "姓名": "first_name", "名字": "first_name", "用户昵称": "first_name",
  "发送人": "first_name", "用户姓名": "first_name",
  "用户名": "username", "tg用户名": "username", "账号": "username", "用户账号": "username",
  "命令": "command", "指令": "command", "参数": "args", "回调": "callback",
  "回调数据": "callback", "按钮值": "callback", "媒体类型": "media_type",
  "文件类型": "media_type", "文件": "file_name", "文件名": "file_name", "文件id": "file_id",
  "说明": "caption", "标题": "caption", "标签": "tag", "备注": "tag", "分类": "tag",
  "机器人": "bot_name", "机器人名称": "bot_name", "bot名称": "bot_name", "消息id": "message_id",
  "时间": "__time__", "创建时间": "__time__", "记录时间": "__time__", "添加时间": "__time__",
  "更新时间": "__time__", "时间戳": "__time__", "日期": "__date__", "创建日期": "__date__",
  "统计日期": "__date__"
};
const TGB_NF_TIME_COLS = { created_at: 1, created_time: 1, create_time: 1, created: 1, time: 1,
  timestamp: 1, ts: 1, add_time: 1, insert_time: 1, updated_at: 1, update_time: 1, update_at: 1,
  modify_time: 1, modified_at: 1, ctime: 1, mtime: 1, createdon: 1, insert_at: 1, save_time: 1 };
const TGB_NF_DATE_COLS = { date: 1, created_date: 1, day: 1, stat_date: 1, dt: 1,
  created_day: 1, insert_date: 1 };
function tgbNfMatchColValue(col, mapCtx) {
  const nm = String((col && col.name) || "").trim();
  const key = nm.toLowerCase().replace(/[^a-z0-9_]/g, "_");
  const raw = nm.replace(/[\s\-_]+/g, "").toLowerCase();
  const dtype = String((col && col.type) || "").toLowerCase();
  const df = String((col && col.default) || "");
  if (df && df !== "None") return null;
  if (col && col.pk && /int|serial/.test(dtype)) return null;
  const has = function (k) { return Object.prototype.hasOwnProperty.call(mapCtx, k); };
  if (has(key) && key !== "vars" && key !== "update") {
    return String(mapCtx[key] == null ? "" : mapCtx[key]);
  }
  const src = TGB_NF_COL_ALIAS[key] || TGB_NF_COL_ALIAS_ZH[raw] || "";
  const stamp = function () { return String(Math.floor(Date.now() / 1000)); };
  if (src === "__time__" || src === "__date__") {
    if (src === "__date__" || TGB_NF_DATE_COLS[key]) return tgbNfTimeFmt(Date.now() / 1000, "%Y-%m-%d");
    if (/int|serial|real|num/.test(dtype)) return stamp();
    return tgbNfTimeFmt(Date.now() / 1000, "%Y-%m-%d %H:%M:%S");
  }
  if (src && has(src) && String(mapCtx[src] == null ? "" : mapCtx[src]) !== "") {
    return String(mapCtx[src]);
  }
  if (TGB_NF_TIME_COLS[key]) {
    if (/int|serial|real|num/.test(dtype)) return stamp();
    return tgbNfTimeFmt(Date.now() / 1000, "%Y-%m-%d %H:%M:%S");
  }
  if (TGB_NF_DATE_COLS[key]) return tgbNfTimeFmt(Date.now() / 1000, "%Y-%m-%d");
  return null;
}
/* 保存节点写入内容（tag / content / 附加字段 / 目标表），内置表与自定义表预览共用 */
function tgbNfSavedSpec(n, p) {
  const t = n.type;
  const ctx = function (k) {
    const v = tgbNfSampleVal(k);
    return v == null ? "" : String(v);
  };
  let kind = "custom", tagRaw = "", contentRaw = "", extraRaw = "", extraKv = {}, metaOn = false, table = "";
  if (t === "action.save_message") {
    kind = "user_message";
    table = String(p.table == null ? "" : p.table).trim() || "tgbot_saved";
    tagRaw = String(p.tag == null ? "" : p.tag);
    contentRaw = String(p.content == null ? "" : p.content);
    if (String(p.include_meta == null ? "1" : p.include_meta) !== "0") {
      metaOn = true;
      ["command", "args", "callback", "media_type", "file_id", "file_name", "caption", "member_names"]
        .forEach(function (k) { const v = ctx(k); if (v) extraKv[k] = v; });
    }
  } else if (t === "action.save_custom") {
    kind = "custom";
    table = String(p.table == null ? "" : p.table).trim() || "tgbot_saved";
    tagRaw = String(p.tag == null ? "" : p.tag);
    contentRaw = String(p.content == null ? "" : p.content);
    extraRaw = String(p.extra == null ? "" : p.extra);
    extraKv = tgbNfParseKv(tgbNfRenderText(extraRaw));
  } else {
    kind = "database";
    table = tgbNfRenderText(String(p.table == null ? "" : p.table)).trim() || "tgbot_saved";
    tagRaw = String(p.tag == null ? "" : p.tag);
    contentRaw = tgbNfTplByMode(p, "template");
    extraRaw = String(p.override != null ? p.override : (p.columns || ""));
    extraKv = tgbNfParseKv(tgbNfRenderText(extraRaw));
  }
  const tag = tgbNfRenderText(tagRaw) ||
    (t === "action.save_message" ? "用户消息" : t === "action.save_db" ? "数据库写入" : "自定义信息");
  let content = tgbNfRenderText(contentRaw);
  if (t === "action.save_message" && !content) content = ctx("text");
  if (t === "action.save_db" && !content) content = ctx("text") || ctx("caption");
  const extraVal = Object.keys(extraKv).length ? JSON.stringify(extraKv) : "";
  return { t: t, table: table, kind: kind, tagRaw: tagRaw, tag: tag, contentRaw: contentRaw,
           content: content, extraRaw: extraRaw, extraKv: extraKv, extraVal: extraVal, metaOn: metaOn };
}
/* 收集保存节点各列的实际写入值：tgbot_saved 固定 12 列；自定义表按真实列结构自动匹配（表不存在返回 null） */
function tgbNfSavedBind(n, p) {
  const sp = tgbNfSavedSpec(n, p);
  const d = TGB.draft || {};
  const ctx = function (k) {
    const v = tgbNfSampleVal(k);
    return v == null ? "" : String(v);
  };
  const now = Math.floor(Date.now() / 1000);
  if (sp.table === "tgbot_saved") {
    let extraVal = sp.extraVal, extraNote = "";
    if (sp.t === "action.save_message") {
      extraNote = sp.metaOn
        ? "随消息附带（command / args / callback / media_type / file_id / file_name / caption / member_names 中的非空项）"
        : "已关闭「附带消息元信息」，留空";
    } else if (sp.t === "action.save_custom") {
      if (sp.extraRaw.trim()) extraNote = "来自「附加字段」，解析后以 JSON 存入 extra";
    } else {
      const fields = ["chat_id", "first_name", "username", "content", "tag", "bot_id", "created_at"]
        .concat(Object.keys(sp.extraKv));
      extraVal = JSON.stringify({ table: sp.table, fields: fields, auto: true });
      extraNote = "记录目标表名与命中的字段";
    }
    return [
      { col: "id", val: "自动生成 12 位随机 ID", auto: true },
      { col: "bot_id", val: String(d.id || "当前 Bot ID"), auto: true },
      { col: "bot_name", val: String(d.name || ctx("bot_name")) },
      { col: "kind", val: sp.kind, auto: true },
      { col: "tag", val: sp.tag, raw: sp.tagRaw },
      { col: "chat_id", val: ctx("chat_id") },
      { col: "first_name", val: ctx("first_name") },
      { col: "username", val: ctx("username") },
      { col: "content", val: sp.content, raw: sp.contentRaw },
      { col: "extra", val: extraVal, raw: sp.extraRaw, note: extraNote },
      { col: "target", val: sp.t === "action.save_db" ? ("builtin/" + sp.table) : "", auto: true },
      { col: "created_at", val: String(now), note: "运行时的 Unix 时间戳" }
    ];
  }
  const info = tgbBotTableInfo(sp.table);
  if (!info) return null;
  const varsMap = {};
  (TGB.customVars || []).forEach(function (r) {
    if (r && r.name) varsMap[r.name] = String(r.value == null ? "" : r.value);
  });
  const mapCtx = {
    text: sp.content, content: sp.content, tag: sp.tag, kind: sp.kind,
    chat_id: ctx("chat_id"), first_name: ctx("first_name"), username: ctx("username"),
    command: ctx("command"), args: ctx("args"), callback: ctx("callback"),
    media_type: ctx("media_type"), file_id: ctx("file_id"), file_name: ctx("file_name"),
    caption: ctx("caption"), member_names: ctx("member_names"), message_id: ctx("message_id"),
    bot_id: String(d.id || ""), bot_name: String(d.name || ctx("bot_name")),
    vars: varsMap
  };
  Object.keys(sp.extraKv || {}).forEach(function (k) {
    const kk = String(k || "").trim();
    if (kk) mapCtx[kk] = String(sp.extraKv[k] == null ? "" : sp.extraKv[k]);
  });
  return (info.columns || []).filter(function (c) {
    // 自增整型主键（如 id INTEGER PRIMARY KEY AUTOINCREMENT）：插入时自动生成，不参与字段映射
    const dtype = String(c.type || "").toLowerCase();
    return !(c.pk && /int|serial/.test(dtype));
  }).map(function (c) {
    const nm = String(c.name || "");
    let v = tgbNfMatchColValue(c, mapCtx);
    if (nm === "extra" && sp.extraVal) v = sp.extraVal;
    if (Object.prototype.hasOwnProperty.call(sp.extraKv, nm)) {
      v = String(sp.extraKv[nm] == null ? "" : sp.extraKv[nm]);
    }
    if (v == null || v === "") {
      return { col: nm, val: "", skip: true, raw: "", note: "未匹配到值：入库时使用该列默认值 / NULL" };
    }
    let raw = "";
    if (v === sp.content) raw = sp.contentRaw;
    else if (v === sp.tag) raw = sp.tagRaw;
    else if (v === sp.extraVal) raw = sp.extraRaw;
    return { col: nm, val: v, raw: raw };
  });
}
/* 「写入 SQL」卡片：节点表单（compact）+ 实时效果共用；按目标表区分内置 tgbot_saved 与自定义固定字段表 */
function tgbNfSavedCardHtml(n, p, opts) {
  opts = opts || {};
  const active = opts.active || "";
  const compact = !!opts.compact;
  // 外部数据库目标：运行时按目标表列动态匹配，给出说明而非固定内置表 SQL
  if (n.type === "action.save_db" && String(p.conn || "").trim()) {
    const conns = (TGB.meta && TGB.meta.db_conns) || [];
    const connId = String(p.conn).trim();
    const c = conns.filter(function (x) { return String(x.id) === connId; })[0];
    const table = tgbNfRenderText(String(p.table == null ? "" : p.table)).trim() || "tgbot_saved";
    const sql = "INSERT INTO " + ((c ? c.name : connId) + "." + table) + "\n  (<自动匹配的列>)\nVALUES (?, ?, …)";
    return '<div class="tgb-sq-wrap">' +
      '<div class="tgb-sq-hd"><span class="tgb-sq-title">' +
      '<i class="bi bi-database-up"></i> 外部数据库写入 SQL（运行时生成）</span></div>' +
      '<pre class="tgb-sq-code">' + tgbNfSqlHighlight(sql) + "</pre>" +
      '<div class="tgb-sq-tip"><i class="bi bi-info-circle"></i> 目标连接「' + tgbEsc(c ? c.name : connId) +
      (c && c.kind ? " · " + tgbEsc(c.kind) : "") +
      '」：运行时按目标表实际列名自动匹配字段并参数化 INSERT；可在表单点「查看自动匹配字段」预览列映射，「额外 / 覆盖字段」优先生效。</div></div>';
  }
  const sp = tgbNfSavedSpec(n, p);
  const isCustom = sp.table !== "tgbot_saved";
  const rows = tgbNfSavedBind(n, p);
  const missing = isCustom && !rows;
  let sql = "";
  if (!isCustom) {
    sql = tgbNfSavedSqlText();
  } else if (missing) {
    sql = "INSERT INTO " + sp.table + "\n  (<表的字段>)\nVALUES (?, …)";
  } else {
    const useCols = rows.filter(function (r) { return !r.skip; });
    const colNames = useCols.map(function (r) { return r.col; });
    if (colNames.length) {
      sql = "INSERT INTO " + sp.table + "\n  (" + colNames.join(", ") + ")\nVALUES (" +
        colNames.map(function () { return "?"; }).join(", ") + ")";
    } else {
      sql = "INSERT INTO " + sp.table + "\n  -- 暂无可自动匹配的字段：请让字段名与变量同名（content / tag / chat_id / created_at 等）";
    }
  }
  const matched = rows ? rows.filter(function (r) { return !r.skip; }).length : 0;
  const binds = !rows ? "" : rows.map(function (r) {
    const rawVal = String(r.val == null ? "" : r.val);
    const vh = r.skip ? "<i>未匹配 · 用默认值</i>"
      : (rawVal === "" ? "<i>（空）</i>" : tgbNfVarHi(rawVal, r.raw, active));
    return '<div class="tgb-sq-bind' + (r.skip ? " is-skip" : "") + '"><span class="k">' + tgbEsc(r.col) + "</span>" +
      '<span class="v' + (r.auto ? " is-auto" : "") + '"' + (r.note ? ' title="' + tgbEsc(r.note) + '"' : "") +
      ">" + vh + "</span></div>";
  }).join("");
  const showBinds = !compact || !!TGB.saveSqlOpen;
  const title = isCustom ? ("自定义数据表 SQL · " + tgbEsc(sp.table)) : "内置写入 SQL · tgbot_saved";
  const bindLbl = isCustom
    ? (matched + " / " + (rows ? rows.length : 0) + " 列自动匹配（按字段名）")
    : (rows ? rows.length + " 列" : "");
  let body = "";
  if (missing) {
    body = '<div class="tgb-sq-tip"><i class="bi bi-exclamation-triangle"></i> 数据表「' + tgbEsc(sp.table) +
      '」不存在：请先在底部「数据库管理」或下方按钮新建该表，或在「目标数据表」中改选已有表。</div>';
  } else {
    body = (showBinds
      ? (compact ? "" : '<div class="tgb-sq-bind-hd">' +
          (isCustom ? "字段映射（" + bindLbl + "）"
            : "绑定参数（" + bindLbl + " · 示例/真实值，运行时按真实消息与变量替换）") + "</div>") +
        '<div class="tgb-sq-binds">' + binds + "</div>"
      : '<div class="tgb-sq-bind-hd">' + (isCustom ? "字段映射：" : "绑定参数：") + bindLbl +
        "（点右上角「参数」展开）</div>") +
      '<div class="tgb-sq-tip"><i class="bi bi-info-circle"></i> ' +
      (isCustom
        ? "参数化写入本 Bot 独立库的自定义表 " + tgbEsc(sp.table) +
          "：按列名自动匹配（如 <code>content</code> / <code>tag</code> / <code>uid</code> / <code>created_at</code>）；匹配不到的列使用默认值 / NULL；写入记录可在「数据库管理」查看。"
        : "参数化执行（? 占位，不拼接字符串），写入内置表 tgbot_saved；保存内容 = <code>content</code> 列，附加字段解析后存入 <code>extra</code> 列。") +
      "</div>";
  }
  return '<div class="tgb-sq-wrap">' +
    '<div class="tgb-sq-hd"><span class="tgb-sq-title"><i class="bi ' +
      (isCustom ? "bi-table" : "bi-database-fill-down") + '"></i> ' + title + "</span>" +
    '<button type="button" class="tgb-sq-copy" title="复制 SQL 语句"><i class="bi bi-clipboard"></i> 复制</button>' +
    (compact && !missing && rows
      ? '<button type="button" class="tgb-sq-more" title="展开 / 收起字段映射">' +
        (showBinds ? "收起参数" : "参数 " + rows.length + " 列") + "</button>"
      : "") +
    "</div>" +
    '<pre class="tgb-sq-code" data-sql="' + tgbEsc(sql) + '">' + tgbNfSqlHighlight(sql, isCustom ? sp.table : "tgbot_saved") + "</pre>" +
    body + "</div>";
}
/* 保存类节点实时效果：展示内置写入 SQL 与绑定参数 */
function tgbNfSavePreviewHtml(n, p, active) {
  return '<div class="tgb-nfp-save">' + tgbNfSavedCardHtml(n, p, { active: active }) + "</div>";
}
/* 刷新节点表单里的「内置写入 SQL」只读区块（侧栏属性面板与悬浮框共用） */
function tgbSaveSqlRefresh() {
  const boxes = document.querySelectorAll("[data-save-sql]");
  if (!boxes.length) return;
  const n = tgbGraph().nodes.find(function (x) { return x.id === TGB.selectedId; });
  const ok = n && (n.type === "action.save_message" || n.type === "action.save_custom" || n.type === "action.save_db");
  const html = ok ? tgbNfSavedCardHtml(n, n.params || {}, { compact: true, active: TGB.nfActiveVar || "" }) : "";
  for (let i = 0; i < boxes.length; i++) boxes[i].innerHTML = html;
}
/* 按 Telegram 的 strftime 子集格式化时间戳（%Y %m %d %H %M %S 等） */
function tgbNfTimeFmt(unix, fmt) {
  const n = Number(unix);
  if (!isFinite(n) || n <= 0) return fmt || "";
  const d = new Date(n * 1000);
  const pad = function (x, w) { return String(x).padStart(w || 2, "0"); };
  const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const days = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  const map = {
    "%Y": d.getFullYear(), "%y": pad(d.getFullYear() % 100),
    "%m": pad(d.getMonth() + 1), "%d": pad(d.getDate()),
    "%H": pad(d.getHours()), "%M": pad(d.getMinutes()), "%S": pad(d.getSeconds()),
    "%I": pad(d.getHours() % 12 || 12), "%p": d.getHours() < 12 ? "AM" : "PM",
    "%b": months[d.getMonth()], "%a": days[d.getDay()],
    "%j": pad(Math.floor((d - new Date(d.getFullYear(), 0, 0)) / 864e5), 3),
    "%s": n, "%%": "%"
  };
  return String(fmt || "%H:%M").replace(/%[YymdHMSIpbajs%]/g, function (m) {
    return map[m] !== undefined ? String(map[m]) : m;
  });
}
/* 按 parse_mode 在实时效果里渲染贴近真实 Telegram 客户端的富文本（白名单，安全转义）；支持纯文本 / HTML / Markdown / MarkdownV2
   keepVars=true 时跳过高亮/替换 {{变量}}（用于渲染测试结果等已渲染文本，原样显示字面量） */
function tgbNfFmtRich(raw, mode, active, keepVars) {
  const src = String(raw == null ? "" : raw);
  const M = (mode || "").trim();
  const vars = [];
  // 1) 保护 {{变量}}，高亮当前点选变量
  let s = keepVars ? src : src.replace(/\{\{\s*([\w.]+)\s*\}\}/g, function (m, k) {
    const v = tgbNfSampleVal(k);
    const txt = v == null ? m : String(v);
    const html = (active && k === active)
      ? '<span class="tgb-nfp-var-on" title="' + tgbEsc(m) + '">' + tgbEsc(txt) + "</span>"
      : tgbEsc(txt);
    vars.push(html);
    return "\u0000" + (vars.length - 1) + "\u0000";
  });
  // 2) 先抽出代码块与行内代码：代码内部按 Telegram 规则不解析其它格式
  const blocks = [], inlines = [];
  if (M === "Markdown" || M === "MarkdownV2") {
    s = s.replace(/```([^\n`]*)\r?\n?([\s\S]*?)```/g, function (m, lang, body) {
      lang = String(lang || "").trim();
      const code = tgbEsc(String(body).replace(/^\r?\n|\r?\n$/g, "")).replace(/\r?\n/g, "<br>");
      blocks.push('<pre class="tgb-nfp-pre">' +
        (lang ? '<span class="tgb-nfp-pre-lang">' + tgbEsc(lang) + "</span>" : "") +
        "<code>" + code + "</code></pre>");
      return "\u0003" + (blocks.length - 1) + "\u0004";
    });
    s = s.replace(/`([^`\r\n]+)`/g, function (m, body) {
      inlines.push('<code class="tgb-nfp-code">' + tgbEsc(body) + "</code>");
      return "\u0005" + (inlines.length - 1) + "\u0006";
    });
  } else if (M === "HTML") {
    s = s.replace(/<pre(?:\s[^>]*)?>([\s\S]*?)<\/pre>/gi, function (m, body) {
      // <pre> 或 <pre><code class="language-python">…</code></pre>，语言以角标显示
      let lang = "";
      const cm = /^\s*<code(?:\s+class=["']language-([\w+#.-]+)["'])?\s*>([\s\S]*?)<\/code>\s*$/i.exec(body);
      if (cm) { lang = cm[1] || ""; body = cm[2]; }
      const code = tgbEsc(String(body).replace(/^\r?\n|\r?\n$/g, "")).replace(/\r?\n/g, "<br>");
      blocks.push('<pre class="tgb-nfp-pre">' +
        (lang ? '<span class="tgb-nfp-pre-lang">' + tgbEsc(lang) + "</span>" : "") +
        "<code>" + code + "</code></pre>");
      return "\u0003" + (blocks.length - 1) + "\u0004";
    });
  }
  // HTML 模式：先保护合法字符实体（&amp; &lt; 等，来自变量自动转义或模板原文），避免被 tgbEsc 二次转义
  const ents = [];
  if (M === "HTML") {
    s = s.replace(/&(?:amp|lt|gt|quot|#\d+|#x[0-9a-fA-F]+);/g, function (m) {
      ents.push(m); return "\u000E" + (ents.length - 1) + "\u000F";
    });
  }
  s = tgbEsc(s).replace(/\r?\n/g, "<br>");
  // 3) 保护转义后的 HTML 标签片段，避免命令高亮误伤 </b> 中的 /b
  const tags = [];
  s = s.replace(/&lt;[\s\S]*?&gt;/g, function (m) { tags.push(m); return "\u0001" + (tags.length - 1) + "\u0002"; });
  s = tgbNfLinkify(s);
  // 高亮标签本身也保护起来，避免标签内的下划线等被格式正则误伤
  s = s.replace(/<span class="tgb-nfp-(?:cmd|tag)">[^<]*<\/span>/g, function (m) {
    tags.push(m); return "\u0001" + (tags.length - 1) + "\u0002";
  });
  const restore = function (text) {
    return text.replace(/\u0001(\d+)\u0002/g, function (_, i) { return tags[Number(i)] || ""; });
  };
  if (M === "HTML") {
    s = s.replace(/\u0001(\d+)\u0002/g, function (_, i) {
      const t = tags[Number(i)] || "";
      // 基础格式别名：strong→b、em→i、ins→u、strike/del→s
      const mm = /^&lt;(\/?)(b|strong|i|em|u|ins|s|strike|del|code)&gt;$/i.exec(t);
      if (mm) {
        const tag = mm[2].toLowerCase();
        const map = { strong: "b", em: "i", ins: "u", strike: "s", del: "s", code: 'code class="tgb-nfp-code"' };
        return "<" + (mm[1] || "") + (map[tag] || tag) + ">";
      }
      // 剧透：<tg-spoiler> 与 <span class="tg-spoiler">
      if (/^&lt;(\/?)tg-spoiler&gt;$/i.test(t)) {
        return /^&lt;\//.test(t) ? "</span>" : '<span class="tgb-nfp-spoiler" title="剧透内容，点击显示">';
      }
      if (/^&lt;span\s+class=&quot;tg-spoiler&quot;&gt;$/i.test(t)) return '<span class="tgb-nfp-spoiler" title="剧透内容，点击显示">';
      if (/^&lt;\/span&gt;$/i.test(t)) return "</span>";
      // 自定义表情：<tg-emoji emoji-id="...">
      const em = /^&lt;tg-emoji\s+emoji-id=&quot;(\d+)&quot;&gt;$/i.exec(t);
      if (em) return '<span class="tgb-nfp-emoji" title="自定义表情 · ID ' + tgbEsc(em[1]) + '">';
      if (/^&lt;\/tg-emoji&gt;$/i.test(t)) return "</span>";
      // 引用块 / 可展开引用
      if (/^&lt;blockquote(\s+expandable)?&gt;$/i.test(t)) {
        return /expandable/i.test(t)
          ? '<span class="tgb-nfp-quote is-expandable" title="可展开引用">' +
            '<span class="tgb-nfp-quote-fold">展开</span>'
          : '<span class="tgb-nfp-quote">';
      }
      if (/^&lt;\/blockquote&gt;$/i.test(t)) return "</span>";
      // 链接 / 用户提及 <a href="tg://user?id=...">
      const a = /^&lt;a\s+href=&quot;([^&]+)&quot;&gt;$/i.exec(t);
      if (a) {
        if (/^tg:\/\/user\?id=\d+/i.test(a[1])) return '<a class="tgb-nfp-mention" href="' + tgbEsc(a[1]) + '" target="_blank" rel="noopener" title="用户提及">';
        if (/^(https?:\/\/|t\.me\/|@)/i.test(a[1])) return '<a href="' + tgbEsc(a[1]) + '" target="_blank" rel="noopener">';
      }
      if (/^&lt;\/a&gt;$/i.test(t)) return "</a>";
      return t;
    });
    s = s.replace(/\u000E(\d+)\u000F/g, function (_, i) { return ents[Number(i)] || ""; });
  } else if (M === "Markdown" || M === "MarkdownV2") {
    s = restore(s);
    // 已生成的 HTML 片段（含 target="_blank" 等属性）先保护，避免被后续格式正则误伤
    const keep = function (html) { tags.push(html); return "\u0001" + (tags.length - 1) + "\u0002"; };
    const escs = [];
    if (M === "MarkdownV2") {
      // 转义的特殊字符先占位保护，避免 \| 被当成剧透、\* 被当成粗体
      s = s.replace(/\\([_~`\[\]()>#+\-=|{}!.])/g, function (_, c) {
        escs.push(c); return "\u0007" + (escs.length - 1) + "\u0008";
      });
    } else s = s.replace(/\\([*_`\[\]])/g, "$1");
    const expQuotes = [];
    if (M === "MarkdownV2") {
      // 可展开引用：**>行1\n>末行||（以 **> 开头、末行 || 结尾）
      s = s.replace(/\*\*&gt;([\s\S]*?)\|\|/g, function (m, body) {
        const lines = body.split("<br>").map(function (l) { return l.replace(/^&gt;\s?/, ""); });
        expQuotes.push('<span class="tgb-nfp-quote is-expandable" title="可展开引用">' +
          '<span class="tgb-nfp-quote-fold">展开</span>' + lines.join("<br>") + "</span>");
        return "\u0009" + (expQuotes.length - 1) + "\u000A";
      });
      // 自定义表情 ![👍](tg://emoji?id=数字) 与日期时间 ![文本](tg://time?unix=&format=)
      s = s.replace(/!\[([^\]\n]*)\]\((tg:\/\/emoji\?id=(\d+))\)/gi, function (_, label, url, id) {
        return keep('<span class="tgb-nfp-emoji" title="自定义表情 · ID ' + tgbEsc(id) + '">' +
          tgbEsc(label || "👍") + "</span>");
      });
      s = s.replace(/!\[([^\]\n]*)\]\((tg:\/\/time\?[^)\s]+)\)/gi, function (_, label, url) {
        const clean = url.replace(/&amp;/g, "&");
        const um = /[?&]unix=(\d+)/i.exec(clean);
        const fm = /[?&]format=([^&]+)/i.exec(clean);
        let fmt = fm ? fm[1] : "%H:%M";
        try { fmt = decodeURIComponent(fmt); } catch (_) {}
        const shown = um ? tgbNfTimeFmt(um[1], fmt) : (label || fmt);
        return keep('<span class="tgb-nfp-time" data-unix="' + tgbEsc(um ? um[1] : "") +
          '" data-fmt="' + tgbEsc(fmt) + '" title="日期时间 · 点击查看本地时间 · ' + tgbEsc(clean) +
          '">' + tgbEsc(shown) + "</span>");
      });
    }
    // 链接 / 用户提及 [文本](url) / [文本](tg://user?id=数字)
    s = s.replace(/\[([^\]\n]+)\]\(([^)\s]+)\)/g, function (_, label, url) {
      const u = tgbEsc(url.replace(/&amp;/g, "&"));
      if (/^tg:\/\/user\?id=\d+/i.test(url)) {
        return keep('<a class="tgb-nfp-mention" href="' + u + '" target="_blank" rel="noopener" title="用户提及">') +
          label + keep("</a>");
      }
      if (/^(https?:\/\/|t\.me\/|@)/i.test(url)) {
        return keep('<a href="' + u + '" target="_blank" rel="noopener">') + label + keep("</a>");
      }
      return label;
    });
    // 剧透隐藏 ||文本||（MarkdownV2）
    if (M === "MarkdownV2") {
      s = s.replace(/\|\|((?:(?!\|\|)[\s\S])+?)\|\|/g,
        '<span class="tgb-nfp-spoiler" title="剧透内容，点击显示">$1</span>');
      s = s.replace(/__([^_\n]+)__/g, "<u>$1</u>");
    }
    // 粗体 *文本*（单星号）、斜体 _文本_、删除线 ~文本~
    s = s.replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>");
    s = s.replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g,
      function (_, pre, t) { return pre + "<b>" + t + "</b>"; });
    s = s.replace(/(^|[^_])_([^_\n]+)_(?!_)/g,
      function (_, pre, t) { return pre + "<i>" + t + "</i>"; });
    s = s.replace(/~([^~\n]+)~/g, "<s>$1</s>");
    // > 引用：真实 Telegram 为左侧蓝色竖线 + 蓝色文字，不显示 > 符号；连续引用行合并为一块
    const lines = s.split("<br>"), outLines = [];
    let quote = null;
    const flushQuote = function () {
      if (quote) { outLines.push('<span class="tgb-nfp-quote">' + quote.join("<br>") + "</span>"); quote = null; }
    };
    lines.forEach(function (line) {
      const mm = /^&gt;\s?/.exec(line);
      if (mm) { if (!quote) quote = []; quote.push(line.slice(mm[0].length)); }
      else { flushQuote(); outLines.push(line); }
    });
    flushQuote();
    s = outLines.join("<br>");
    // 还原被转义的字面量字符（此时不再解析格式）
    s = s.replace(/\u0007(\d+)\u0008/g, function (_, i) { return escs[Number(i)] || ""; });
    s = s.replace(/\u0009(\d+)\u000A/g, function (_, i) { return expQuotes[Number(i)] || ""; });
    s = restore(s);
  } else {
    s = restore(s);
  }
  // 4) 还原代码与变量占位
  s = s.replace(/\u0005(\d+)\u0006/g, function (_, i) { return inlines[Number(i)] || ""; });
  s = s.replace(/\u0003(\d+)\u0004/g, function (_, i) { return blocks[Number(i)] || ""; });
  return s.replace(/\u0000(\d+)\u0000/g, function (_, i) { return vars[Number(i)] || ""; });
}
function tgbNfVarBarHtml(active) {
  if (active) {
    const v = tgbNfSampleVal(active);
    const real = tgbNfValIsReal(active);
    return '<div class="tgb-nfp-varbar is-on"><i class="bi bi-braces"></i> ' +
      '<b>{{' + tgbEsc(active) + "}}</b> → <span>" + tgbEsc(v == null ? "示例值" : v) +
      '</span>' + (real ? "" : '<em class="tgb-nfp-varbar-smp" title="暂无真实数据，当前显示示例值">示例</em>') +
      '<em>点变量切换</em></div>';
  }
  return '<div class="tgb-nfp-varbar"><i class="bi bi-braces"></i> 点击 {{变量}} 切换 · 实时效果同步</div>';
}
/* ---------------- 抽奖卡片：前端预览 / 模拟窗口重抽（与后端算法一致） ---------------- */
const TGB_LOTTERY_JOIN_TIPS = {
  "点击按钮参与": "活动公告附带「我要参与」内联按钮，群成员点击按钮即报名（推荐）。",
  "发送关键词参与": "<b>群抽奖</b>：全员发送指定关键词即自动报名，支持「包含 / 精确 / 开头 / 正则」匹配。",
  "按钮+关键词": "点击参与按钮<b>或</b>发送参与关键词都可报名，覆盖更多参与习惯。",
  "群消息计数参与": "自动统计群成员在本群的消息条数，<b>发言满指定条数</b>即自动获得抽奖资格。",
  "按名单参与": "使用卡片已保存的预设名单作为初始报名名单（旧版配置兼容），开奖时从中抽取。"
};
const TGB_LOTTERY_TRIGGER_TIPS = {
  "满足人数开奖": "报名人数达到「开奖参与人数」时<b>自动开奖</b>并公布结果。",
  "指定时间开奖": "到达「开奖时间」后<b>自动开奖</b>，支持相对时间（+30分钟 / 2小时）与绝对时间（2026-12-31 20:00）。",
  "时间或人数先到": "人数达标或到点<b>任一条件先满足即开奖</b>，适合人气与时长双控。",
  "手动开奖": "由管理员点击活动公告上的「立即开奖」按钮开奖（可限制仅管理员可点）。"
};
/* 抽奖卡片推荐默认值：切换参与方式 / 开奖条件时自动补齐对应字段的推荐值 */
const TGB_LOT_REC = {
  join_mode: {
    "点击按钮参与": { join_btn: "🎉 我要参与" },
    "发送关键词参与": { keyword: "我要抽奖", keyword_match: "包含" },
    "按钮+关键词": { keyword: "我要抽奖", keyword_match: "包含", join_btn: "🎉 我要参与" },
    "群消息计数参与": { min_messages: "10" },
    "按名单参与": {}
  },
  draw_trigger: {
    "满足人数开奖": { target_count: "10", draw_btn: "🏁 立即开奖" },
    "指定时间开奖": { draw_time: "+30分钟", draw_btn: "🏁 立即开奖" },
    "时间或人数先到": { target_count: "10", draw_time: "+30分钟", draw_btn: "🏁 立即开奖" },
    "手动开奖": { draw_btn: "🏁 立即开奖" }
  }
};
const TGB_LOTTERY_TIPS = {
  "随机抽取": "从参与者名单中<b>不重复</b>随机抽取指定人数，每人最多中一次（最适合群内抽奖）。",
  "可重复抽取": "每个中奖名额都独立随机抽取，<b>同一人可能多次中奖</b>，适合「幸运号码轮抽」等场景。",
  "权重抽取": "按权重高低决定中奖概率，写的权重越大越容易中签（<b>不放回</b>）。参与者写 <code>名字:权重</code>，如 <code>张三:5</code>、<code>李四:1</code>；未写权重默认 1，权重 0 不会中奖。",
  "顺序轮流": "按名单顺序依次中奖，并自动记住进度，<b>下次触发接着往下轮</b>（适合值班 / 排队 / 轮流点名）。真实运行时进度保存在本 Bot 独立数据中。",
  "全员中奖": "所有参与者全部中奖，可配合「打乱中奖顺序」随机排位（适合分组 / 排座）。",
  "随机数字": "在「数字范围」内随机抽取不重复的号码，中奖名单填不填都可以（适合群内抢楼层 / 猜数字）。"
};
function tgbLotteryParse(raw, weighted) {
  const items = [];
  String(raw || "").replace(/\r/g, "").split(/[\n,，、;；|]+/).forEach(function (seg) {
    let s = seg.trim();
    if (!s) return;
    let w = 1;
    if (weighted) {
      const m = /^(.+?)\s*[:：=]\s*([0-9]+(?:\.[0-9]+)?)\s*$/.exec(s);
      if (m) { s = m[1].trim(); w = Math.max(0, parseFloat(m[2]) || 0); }
    }
    if (s) items.push({ name: s.slice(0, 120), w: w });
  });
  return items;
}
function tgbLotteryDraw(p, cursor) {
  p = p || {};
  const mode = TGB_LOTTERY_TIPS[p.mode] ? p.mode : "随机抽取";
  const count = Math.max(1, Math.min(parseInt(p.count, 10) || 1, 100));
  const shuffle = p.shuffle === "是";
  let lo = 1, hi = 100;
  const mr = /^\s*(-?\d+)\s*[-~—至]\s*(-?\d+)\s*$/.exec(String(p.range || "1-100").trim());
  if (mr) { lo = parseInt(mr[1], 10); hi = parseInt(mr[2], 10); if (lo > hi) { const t = lo; lo = hi; hi = t; } }
  if (hi - lo > 100000) hi = lo + 100000;
  // 预览 / 模拟时对未解析的 {{变量}} 用示例名单占位，便于直观看到效果
  const raw = String(p.participants || "").replace(/\{\{[^}]+\}\}/g, "张三\n李四\n王五\n赵六");
  const entries = tgbLotteryParse(raw, mode === "权重抽取");
  const names = entries.map(function (x) { return x.name; });
  let winners = [], total = names.length, nextCursor = cursor || 0;
  const rnd = function (n) { return Math.floor(Math.random() * n); };
  const fisher = function (a, k) {
    for (let i = 0; i < Math.min(k, a.length); i++) {
      const j = i + rnd(a.length - i), t = a[i]; a[i] = a[j]; a[j] = t;
    }
    return a.slice(0, Math.min(k, a.length));
  };
  if (mode === "随机数字") {
    const span = Math.max(0, hi - lo + 1);
    const pool = [];
    for (let i = 0; i < span; i++) pool.push(lo + i);
    winners = fisher(pool, count).map(String);
    total = span;
  } else if (names.length) {
    total = names.length;
    if (mode === "可重复抽取") {
      for (let i = 0; i < count; i++) winners.push(names[rnd(total)]);
    } else if (mode === "权重抽取") {
      const pool = entries.filter(function (x) { return x.w > 0; }).slice();
      while (pool.length && winners.length < count) {
        const tw = pool.reduce(function (a, b) { return a + b.w; }, 0);
        let r = Math.random() * tw, pick = pool.length - 1, acc = 0;
        for (let i = 0; i < pool.length; i++) { acc += pool[i].w; if (r < acc) { pick = i; break; } }
        winners.push(pool[pick].name); pool.splice(pick, 1);
      }
    } else if (mode === "顺序轮流") {
      const start = ((cursor || 0) % total + total) % total;
      const n = Math.min(count, total);
      for (let i = 0; i < n; i++) winners.push(names[(start + i) % total]);
      nextCursor = (start + n) % total;
    } else if (mode === "全员中奖") {
      winners = names.slice();
    } else {
      winners = fisher(names.slice(), count);
    }
    if (shuffle) {
      for (let i = winners.length - 1; i > 0; i--) {
        const j = rnd(i + 1), t = winners[i]; winners[i] = winners[j]; winners[j] = t;
      }
    }
  }
  return { mode: mode, title: p.title || "🎉 抽奖结果", winners: winners, total: total,
           lo: lo, hi: hi, count: count, entries: names, nextCursor: nextCursor,
           shuffle: shuffle, ok: winners.length > 0 };
}
function tgbNfLotteryCampaignHtml(p, active, cls) {
  const title = tgbNfRenderMarkup(p.title || "🎉 抽奖活动", active);
  const desc = tgbNfRenderMarkup(p.desc || "", active);
  const jm = p.join_mode || "点击按钮参与";
  const dt = p.draw_trigger || "满足人数开奖";
  let joinTxt = "点击下方「" + (p.join_btn || "🎉 我要参与") + "」报名";
  if (jm === "发送关键词参与") joinTxt = "发送「" + (p.keyword || "我要抽奖") + "」报名";
  else if (jm === "按钮+关键词") joinTxt = "点「" + (p.join_btn || "🎉 我要参与") + "」或发送「" + (p.keyword || "我要抽奖") + "」报名";
  else if (jm === "群消息计数参与") joinTxt = "群内发言满 " + (p.min_messages || 10) + " 条自动获得资格";
  else if (jm === "按名单参与") joinTxt = "按预设名单参与";
  let drawTxt = "满 " + (p.target_count || 10) + " 人自动开奖";
  if (dt === "指定时间开奖") drawTxt = (p.draw_time || "+30分钟") + " 自动开奖";
  else if (dt === "时间或人数先到") drawTxt = "满 " + (p.target_count || 10) + " 人或 " + (p.draw_time || "+30分钟") + " 先到即开奖";
  else if (dt === "手动开奖") drawTxt = "管理员点「" + (p.draw_btn || "🏁 立即开奖") + "」开奖";
  const adminOnly = String(p.admin_only_draw || "是") === "是";
  const rows = [];
  if (jm === "点击按钮参与" || jm === "按钮+关键词") rows.push([p.join_btn || "🎉 我要参与"]);
  if (!adminOnly) rows.push([p.draw_btn || "🏁 立即开奖", "📋 查看进度"]);
  const kb = rows.length
    ? '<div class="tgb-nfp-lot-kb">' + rows.map(function (r) {
        return '<div class="tgb-nfp-lot-kb-row">' + r.map(function (b) {
          return '<span class="tgb-nfp-lot-kb-btn">' + tgbEsc(b) + "</span>";
        }).join("") + "</div>";
      }).join("") + "</div>"
    : "";
  const adminNote = adminOnly
    ? '<div class="tgb-nfp-lot-adminnote"><i class="bi bi-shield-lock"></i> 「' +
      tgbEsc(p.draw_btn || "🏁 立即开奖") + '」「📋 查看进度」仅管理员可见（单独私聊管理卡），普通用户公告不显示</div>'
    : "";
  return '<div class="tgb-nfp-card tgb-nfp-lot tgb-nfp-lot-camp">' +
    '<div class="tgb-nfp-card-hd"><i class="bi bi-gift" style="color:' + cls +
    '"></i> ' + title + ' <span class="tgb-nfp-lot-badge">发起抽奖</span></div>' +
    (desc ? '<div class="tgb-nfp-lot-desc">' + desc + "</div>" : "") +
    '<div class="tgb-nfp-lot-meta">📌 ' + tgbEsc(joinTxt) + "</div>" +
    '<div class="tgb-nfp-lot-meta">⏰ ' + tgbEsc(drawTxt) + "</div>" +
    '<div class="tgb-nfp-lot-meta">🎁 抽取 ' + tgbEsc(p.count || "1") + " 位中奖者（从报名名单中抽取）</div>" +
    '<div class="tgb-nfp-lot-label">👥 当前报名：0 人</div>' + kb + adminNote +
    '<div class="tgb-nfp-lot-vars">报名与开奖由本卡片自动接管 · 模拟窗口可直接点按钮测试</div></div>';
}
/* 「抽奖设置」卡片：实时效果展示 TG 里出现的交互式设置主菜单 */
function tgbNfLotterySetupHtml(p, active, cls) {
  const title = tgbNfRenderMarkup(p.title || "🎉 群抽奖活动", active);
  const jm = p.join_mode || "点击按钮参与";
  const dt = p.draw_trigger || "满足人数开奖";
  let joinTxt = "点击下方「" + (p.join_btn || "🎉 我要参与") + "」报名";
  if (jm === "发送关键词参与") joinTxt = "发送「" + (p.keyword || "我要抽奖") + "」报名";
  else if (jm === "按钮+关键词") joinTxt = "点按钮或发送「" + (p.keyword || "我要抽奖") + "」报名";
  else if (jm === "群消息计数参与") joinTxt = "群内发言满 " + (p.min_messages || 10) + " 条自动获得资格";
  else if (jm === "按名单参与") joinTxt = "按预设名单参与";
  let drawTxt = "满 " + (p.target_count || 10) + " 人自动开奖";
  if (dt === "指定时间开奖") drawTxt = (p.draw_time || "+30分钟") + " 自动开奖";
  else if (dt === "时间或人数先到") drawTxt = "满 " + (p.target_count || 10) + " 人或 " + (p.draw_time || "+30分钟") + " 先到即开奖";
  else if (dt === "手动开奖") drawTxt = "管理员手动开奖";
  const adminSetup = String(p.admin_only_setup || "是") === "是";
  const kbRows = [
    ["👥 参与方式：" + jm, "⏰ 开奖条件：" + dt],
    ["🎁 中奖名额：" + (p.count || "1"), "⚙️ 更多设置"],
    ["✅ 立即发起抽奖", "❌ 取消"],
  ];
  const kb = '<div class="tgb-nfp-lot-kb">' + kbRows.map(function (r) {
    return '<div class="tgb-nfp-lot-kb-row">' + r.map(function (b) {
      return '<span class="tgb-nfp-lot-kb-btn">' + tgbEsc(b) + "</span>";
    }).join("") + "</div>";
  }).join("") + "</div>";
  return '<div class="tgb-nfp-card tgb-nfp-lot tgb-nfp-lot-setup">' +
    '<div class="tgb-nfp-card-hd"><i class="bi bi-sliders2" style="color:' + cls +
    '"></i> ⚙️ 抽奖设置 <span class="tgb-nfp-lot-badge">TG 内交互</span></div>' +
    '<div class="tgb-nfp-lot-meta">📌 ' + tgbEsc(joinTxt) + "</div>" +
    '<div class="tgb-nfp-lot-meta">⏰ ' + tgbEsc(drawTxt) + "</div>" +
    '<div class="tgb-nfp-lot-meta">🎁 抽取 ' + tgbEsc(p.count || "1") + ' 位中奖者</div>' +
    '<div class="tgb-nfp-lot-meta">🔐 仅管理员开奖：' + (String(p.admin_only_draw || "是") === "是" ? "是" : "否") + "</div>" +
    kb +
    '<div class="tgb-nfp-lot-adminnote"><i class="bi bi-info-circle"></i> 用户在 Telegram 里点按钮 / 发消息自定义条件，点「✅ 立即发起抽奖」即创建活动' +
    (adminSetup ? " · 仅管理员可设置" : "") + "</div></div>";
}
function tgbNfPreviewHtml(n) {
  const spec = tgbNodeSpec(n.type);
  const p = n.params || {};
  const d = TGB.draft || {};
  const t = n.type;
  const cls = spec.color || "#3390ec";
  const active = TGB.nfActiveVar || "";
  let body = "";
  if (t === "action.reply" || t === "action.keyboard" || t === "action.edit_message") {
    const rawKey = t === "action.keyboard" ? (p.buttons || "") : (p.keyboard || "");
    const text = t === "action.reply"
      ? tgbNfFmtRich(tgbNfActiveText(p), tgbNfModeNorm(p.parse_mode), active)
      : tgbNfRenderMarkup(p.text || "", active);
    const kb = tgbNfKbHtml(rawKey, p.layout, active);
    body = tgbNfBubble(text || '<span class="tgb-nfp-ph">（消息内容为空）</span>', kb);
    if (t === "action.edit_message") {
      body = '<div class="tgb-nfp-note"><i class="bi bi-pencil-square"></i> 编辑已有消息（不新发）</div>' + body;
    }
  } else if (t === "action.db_query") {
    body = tgbNfDbqPreviewHtml(n, p, active);
  } else if (t === "action.save_message" || t === "action.save_custom" || t === "action.save_db") {
    body = tgbNfSavePreviewHtml(n, p, active);
  } else if (t === "action.setmenu") {
    const lines = String(p.commands || "").replace(/\r/g, "").split("\n").map(function (x) { return x.trim(); }).filter(Boolean);
    body = '<div class="tgb-nfp-card"><div class="tgb-nfp-card-hd"><i class="bi bi-list-task" style="color:' + cls +
      '"></i> Telegram 底部菜单 · ' + tgbEsc(p.scope || "所有聊天") + "</div>" +
      '<div class="tgb-nfp-menu">' + (lines.length ? lines.map(function (l) {
        const it = tgbParseMenuLine(l);
        const tags = [];
        if (it && it.scope && it.scope !== "所有聊天") tags.push(it.scope);
        if (it && it.admin_only) tags.push("管理员");
        const desc = (it ? it.description : "") + (tags.length ? (it && it.description ? " · " : "") + tags.join(" · ") : "");
        return '<div class="tgb-nfp-menu-row"><b>' + tgbEsc(it ? "/" + it.command : l) + "</b><span>" +
          tgbEsc(desc) + "</span></div>";
      }).join("") : '<div class="tgb-nfp-empty">未配置命令</div>') + "</div></div>";
  } else if (t === "action.photo" || t === "action.video" || t === "action.audio" || t === "action.document") {
    const map = { "action.photo": ["bi-card-image", "图片"], "action.video": ["bi-camera-video", "视频"],
      "action.audio": ["bi-music-note-beamed", "音频"], "action.document": ["bi-file-earmark-arrow-up", "文件"] };
    const info = map[t];
    const media = '<div class="tgb-nfp-media"><i class="bi ' + info[0] + '"></i><span>' + info[1] + "消息预览</span></div>";
    const cap = tgbNfRenderMarkup(p.caption || "", active);
    body = tgbNfBubble(media + (cap ? '<div class="tgb-nfp-cap">' + cap + "</div>" : ""), "");
  } else if (t === "action.poll") {
    const q = tgbNfRenderMarkup(p.question || "", active);
    const opts = String(p.options || "").replace(/\r/g, "").split("\n").map(function (x) { return x.trim(); }).filter(Boolean);
    body = '<div class="tgb-nfp-card"><div class="tgb-nfp-card-hd"><i class="bi bi-bar-chart" style="color:' + cls +
      '"></i> 投票预览</div><div class="tgb-nfp-poll-q">' + (q || "（问题为空）") + "</div>" +
      '<div class="tgb-nfp-poll-opts">' + (opts.length ? opts.map(function (o) {
        return '<div class="tgb-nfp-poll-opt"><i class="bi bi-circle"></i>' + tgbNfRenderMarkup(o, active) + "</div>";
      }).join("") : '<div class="tgb-nfp-empty">未配置选项</div>') + "</div></div>";
  } else if (t === "action.lottery_setup") {
    body = tgbNfLotterySetupHtml(p, active, cls);
  } else if (t === "action.lottery") {
    if (p.flow === "发起抽奖") {
      body = tgbNfLotteryCampaignHtml(p, active, cls);
    } else {
    const r = tgbLotteryDraw(p, 0);
    const isNum = r.mode === "随机数字";
    const sv = String(p.save_as || "lottery").trim() || "lottery";
    const wins = r.winners.length
      ? r.winners.map(function (w) {
          return '<span class="tgb-nfp-lot-win">' + tgbNfRenderMarkup(w, active) + "</span>";
        }).join("")
      : '<span class="tgb-nfp-ph">' + (isNum ? "（数字范围无效）" : "（参与者名单为空）") + "</span>";
    body = '<div class="tgb-nfp-card tgb-nfp-lot"><div class="tgb-nfp-card-hd"><i class="bi bi-gift" style="color:' + cls +
      '"></i> ' + tgbNfRenderMarkup(r.title, active) + " · " + tgbEsc(r.mode) + "</div>" +
      '<div class="tgb-nfp-lot-meta">' + (isNum
        ? "范围 " + r.lo + "-" + r.hi + " · 抽取 " + r.winners.length + " 个"
        : "参与 " + r.total + " 人 · 抽取 " + r.winners.length + " 位" +
          (r.mode === "权重抽取" ? "（按权重）" : "")) + "</div>" +
      '<div class="tgb-nfp-lot-label">' + (isNum ? "🔢 中奖号码" : "🏆 中奖名单") + "</div>" +
      '<div class="tgb-nfp-lot-wins">' + wins + "</div>" +
      '<div class="tgb-nfp-lot-vars">结果存入 <code>{{vars.' + tgbEsc(sv) +
      '}}</code> · <code>{{vars.' + tgbEsc(sv) + '.winner}}</code></div></div>';
    }
  } else if (t === "action.location") {
    body = '<div class="tgb-nfp-card"><div class="tgb-nfp-card-hd"><i class="bi bi-geo-alt" style="color:' + cls +
      '"></i> 位置预览</div><div class="tgb-nfp-loc"><i class="bi bi-geo-alt-fill"></i><div>' +
      "<b>" + tgbNfRenderMarkup(p.title || "地图位置", active) + "</b>" +
      "<span>" + tgbNfRenderMarkup(p.latitude || "0", active) + ", " + tgbNfRenderMarkup(p.longitude || "0", active) + "</span></div></div></div>";
  } else if (t === "action.contact") {
    body = '<div class="tgb-nfp-card"><div class="tgb-nfp-card-hd"><i class="bi bi-person-lines-fill" style="color:' + cls +
      '"></i> 联系人预览</div><div class="tgb-nfp-contact"><i class="bi bi-person-circle"></i><div>' +
      "<b>" + tgbNfRenderMarkup(p.first_name || "联系人", active) + "</b><span>" +
      tgbNfRenderMarkup(p.phone_number || "", active) + "</span></div></div></div>";
  } else if (t === "action.group_settings") {
    const act = p.action || "修改群名称";
    const icon = (act === "全员禁言" || act === "解除全员禁言") ? "bi-volume-mute" :
      act === "生成邀请链接" ? "bi-link-45deg" :
      act === "管理员列表" ? "bi-people" :
      act === "查看当前权限" ? "bi-shield-lock" :
      act === "同步群设置" ? "bi-arrow-repeat" :
      act === "修改群简介" ? "bi-card-text" :
      act === "设置管理员头衔" ? "bi-patch-check" : "bi-gear";
    const val = tgbNfRenderMarkup(p.value || "", active);
    let detail = "";
    if (act === "修改群名称" || act === "修改群简介" || act === "设置管理员头衔") {
      detail = '<div class="tgb-nfp-cap">' + (val || '<span class="tgb-nfp-ph">（在「名称 / 简介 / 头衔」中填写内容）</span>') + "</div>";
    } else if (act === "生成邀请链接") {
      detail = '<div class="tgb-nfp-cap">🔗 https://t.me/+<b>示例邀请链接</b>（真实运行时生成）</div>';
    } else if (act === "管理员列表") {
      detail = '<div class="tgb-nfp-cap">👑 群主 · 管理员 …（真实运行时读取）</div>';
    } else if (act === "允许正常发言") {
      detail = '<div class="tgb-nfp-cap">🔊 恢复全体成员正常发言权限</div>';
    } else if (act === "仅允许文字") {
      detail = '<div class="tgb-nfp-cap">✏️ 普通成员仅可发送文字消息（禁止媒体 / 链接 / 投票）</div>';
    } else if (act === "查看当前权限") {
      detail = '<div class="tgb-nfp-cap">🔐 读取当前默认发言权限（全员禁言 / 仅允许文字 / 正常发言）</div>';
    } else if (act === "同步群设置") {
      detail = '<div class="tgb-nfp-cap">🔄 重新读取群资料与权限并刷新后台群缓存</div>';
    } else {
      detail = '<div class="tgb-nfp-cap">' + (act === "全员禁言" ? "🔇 全员将无法发送消息" : "🔊 恢复全员发言权限") + "</div>";
    }
    const target = p.user_id ? '<div class="tgb-nfp-cap" style="opacity:.75">目标用户：' + tgbEsc(p.user_id) + "</div>" : "";
    body = '<div class="tgb-nfp-card"><div class="tgb-nfp-card-hd"><i class="bi ' + icon +
      '" style="color:' + cls + '"></i> 群设置 · ' + tgbEsc(act) + "</div>" +
      (p.chat_id ? '<div class="tgb-nfp-cap" style="opacity:.75">群 ID：' + tgbEsc(p.chat_id) + "</div>" : "") +
      detail + target + "</div>";
  } else if (t === "action.group_members") {
    const roleLbl = p.role || "全部";
    const memDetail = (p.q ? "搜索：" + tgbEsc(p.q) + " · " : "") +
      "身份：" + tgbEsc(roleLbl) + " · 最多 " + tgbEsc(p.limit || "50") + " 位";
    body = '<div class="tgb-nfp-card"><div class="tgb-nfp-card-hd"><i class="bi bi-people" style="color:' +
      cls + '"></i> 群成员列表</div>' +
      (p.chat_id ? '<div class="tgb-nfp-cap" style="opacity:.75">群 ID：' + tgbEsc(p.chat_id) + "</div>" : "") +
      '<div class="tgb-nfp-cap">' + memDetail + "</div>" +
      '<div class="tgb-nfp-cap">👑 群主 · 管理员 · 机器人 · 普通用户（真实运行时读取）</div></div>';
  } else if (t === "action.chataction") {
    body = '<div class="tgb-nfp-typing"><i class="bi bi-three-dots"></i> 对方正在输入 · ' +
      tgbEsc(p.action || "typing") + "</div>";
  } else if (t === "action.create_table") {
    const ctTbl = tgbNfRenderMarkup(p.table || "", active);
    const ctCols = tgbCtParseColumns(p.columns).filter(function (c) { return c.name; });
    const ctAuto = String(p.auto_id == null ? "是" : p.auto_id) !== "否";
    body = '<div class="tgb-nfp-card"><div class="tgb-nfp-card-hd"><i class="bi bi-table" style="color:' + cls +
      '"></i> 创建数据表 · ' + (ctTbl || '<span class="tgb-nfp-ph">（未填写表名）</span>') + "</div>" +
      '<div class="tgb-nfp-kvs">' +
      (ctAuto ? '<div class="tgb-nfp-kv"><span class="k">主键</span><span class="v">自动添加自增 <code>id</code></span></div>' : "") +
      (ctCols.length ? ctCols.map(function (c) {
        const flags = [c.type || "TEXT"];
        if (c.pk) flags.push("主键");
        if (c.notnull) flags.push("非空");
        return '<div class="tgb-nfp-kv"><span class="k">' + tgbEsc(c.name) + '</span><span class="v">' +
          tgbEsc(flags.join(" · ")) + "</span></div>";
      }).join("") : '<div class="tgb-nfp-empty">未配置字段定义</div>') +
      "</div></div>";
  } else {
    body = tgbNfSummaryHtml(spec, n, active);
  }
  const test = (TGB.nfTestResult && TGB.nfTestResult.nodeId === n.id) ? tgbNfTestResultHtml(TGB.nfTestResult) : "";
  return tgbNfVarBarHtml(active) +
    '<div class="tgb-nfp-chat-hd"><div class="tgb-nfp-av">' + tgbSimAvatarHtml(d) + "</div>" +
    '<div class="tgb-nfp-chat-nm"><b>' + tgbEsc(d.name || "Telegram Bot") + "</b><span>bot · 在线</span></div></div>" +
    '<div class="tgb-nfp-stage">' + body + "</div>" + test;
}
/* 运行测试结果（真实执行 SQL / 模板渲染），挂在实时效果面板底部 */
function tgbNfTestResultHtml(tr) {
  if (tr.error) {
    return '<div class="tgb-nfp-test"><div class="tgb-nfp-test-hd is-err">' +
      '<i class="bi bi-x-octagon-fill"></i> 运行测试失败</div>' +
      '<div class="tgb-nfp-test-err">' + tgbEsc(tr.error) + "</div></div>";
  }
  const r = tr.res || {};
  const cols = r.columns || [];
  const rows = r.rows || [];
  let tbl = "";
  if (cols.length && rows.length) {
    tbl = '<div class="tgb-nfp-test-tblwrap"><table class="tgb-nfp-test-tbl"><thead><tr>' +
      cols.map(function (c) { return "<th>" + tgbEsc(c) + "</th>"; }).join("") + "</tr></thead><tbody>" +
      rows.map(function (row) {
        return "<tr>" + (row || []).map(function (c) { return "<td>" + tgbEsc(c) + "</td>"; }).join("") + "</tr>";
      }).join("") + "</tbody></table></div>";
  } else if (!rows.length) {
    tbl = '<div class="tgb-nfp-test-empty">查询没有返回数据</div>';
  }
  let rend = "";
  if (r.rendered) {
    const pm = tgbNfModeNorm(r.parse_mode);
    // 按所选渲染模式（纯文本 / HTML / Markdown / MarkdownV2）渲染成真实发送效果，源码折叠保留备查
    const rich = tgbNfFmtRich(r.rendered, pm, "", true);
    rend = '<div class="tgb-nfp-test-lbl">模板渲染结果（' + tgbEsc(pm || "纯文本") + "，将按此内容发送）</div>" +
      '<div class="tgb-nfp-test-bub">' + tgbNfBubble(rich, "") + "</div>" +
      '<details class="tgb-nfp-test-src"><summary>查看渲染源码</summary>' +
      '<pre class="tgb-nfp-test-rend">' + tgbEsc(r.rendered) + "</pre></details>";
  }
  return '<div class="tgb-nfp-test"><div class="tgb-nfp-test-hd">' +
    '<i class="bi bi-check-circle-fill"></i> 运行测试成功' +
    '<span class="tgb-nfp-test-meta">' + tgbEsc(String(r.row_count != null ? r.row_count : rows.length)) +
    " 行 · " + tgbEsc(String(r.elapsed_ms || 0)) + " ms</span></div>" + tbl + rend + "</div>";
}
const TGB_NF_REAL_TTL = 15000;
/* 为实时效果准备内置变量真实值：命中缓存直接用，缺失/过期则异步向服务端取（最近消息、Bot 配置、卡片真实数据） */
function tgbNfRealPrepare(n) {
  TGB.nfRealNow = {};
  const botId = TGB.currentId || (TGB.draft && TGB.draft.id) || "";
  if (!botId) return;
  if (!TGB.nfReal) TGB.nfReal = {};
  if (!TGB.nfRealPending) TGB.nfRealPending = {};
  const now = Date.now();
  const common = (TGB.meta && TGB.meta.variables) || [];
  tgbNfVarsInNode(n).forEach(function (k) {
    if (k.indexOf("vars.") === 0) return;  // 自定义变量本地直接取真实值
    // 数据库查询模板的查询结果变量由 SQL 行数据渲染，不向服务端取通用变量值
    if (n.type === "action.db_query" && /^(count|columns|header|list|i|row\.|rows)(\.|$)/.test(k)) return;
    const type = common.indexOf(k) >= 0 ? "" : ((n && n.type) || "");
    const key = botId + "|" + type + "|" + k;
    const c = TGB.nfReal[key];
    if (c && (now - (c.at || 0)) < TGB_NF_REAL_TTL) {
      if (c.available && c.value !== "") TGB.nfRealNow[k] = c.value;
      return;
    }
    if (TGB.nfRealPending[key]) return;
    TGB.nfRealPending[key] = 1;
    const url = "/api/tgbot/var_preview?bot_id=" + encodeURIComponent(botId) +
      "&type=" + encodeURIComponent(type) + "&field=&var=" + encodeURIComponent(k);
    tgbApi(url).then(function (d) {
      delete TGB.nfRealPending[key];
      TGB.nfReal[key] = {
        available: !!(d && d.ok && d.available),
        value: String((d && d.value) || ""),
        hint: String((d && d.hint) || ""),
        at: Date.now(),
      };
      tgbSaveSqlRefresh();
      if (TGB.floatOpen && TGB.floatNodeId === n.id) tgbNfPreviewRefresh();
    }).catch(function () {
      delete TGB.nfRealPending[key];
    });
  });
}
function tgbNfRealClear() {
  TGB.nfReal = {};
  TGB.nfRealPending = {};
  TGB.nfRealNow = {};
  TGB.nfTestResult = null;
}
/* 运行测试：把当前节点参数真实执行一遍（目前支持数据库查询），结果显示在实时效果面板底部 */
function tgbNfTestRun() {
  const n = tgbGraph().nodes.find(function (x) { return x.id === (TGB.floatNodeId || TGB.selectedId); });
  if (!n) return;
  if (n.type !== "action.db_query") { toast("运行测试目前支持数据库查询节点", "err"); return; }
  const bid = (TGB.draft && TGB.draft.id) || (($("tgbBotSelect") || {}).value || "");
  if (!bid) { toast("请先保存 Bot 后再运行测试", "err"); return; }
  const btn = $("tgbNfTestRun");
  if (btn) {
    btn.disabled = true;
    btn.innerHTML = '<i class="bi bi-hourglass-split"></i> 运行中…';
  }
  tgbApi("/api/tgbot/bots/" + encodeURIComponent(bid) + "/node_test",
    { type: n.type, node_id: n.id, params: n.params || {} }, "POST").then(function (res) {
    const b2 = $("tgbNfTestRun");
    if (b2) {
      b2.disabled = false;
      b2.innerHTML = '<i class="bi bi-play-circle"></i> 运行测试';
    }
    if (!TGB.floatOpen) return;
    if (!res || !res.ok) {
      TGB.nfTestResult = { nodeId: n.id, error: (res && res.error) || "运行失败" };
    } else {
      TGB.nfTestResult = { nodeId: n.id, res: res };
    }
    tgbNfPreviewRefresh();
    // 结果在面板底部，滚动到可见
    const box = $("tgbNfPreview");
    if (box) box.scrollTop = box.scrollHeight;
  });
}
function tgbNfPreviewRefresh() {
  tgbSaveSqlRefresh();
  const el = $("tgbNfPreview");
  if (!el || !TGB.floatOpen) return;
  if (el.dataset.bound !== "1") {
    el.dataset.bound = "1";
    // 用 mousedown + preventDefault：避免编辑框失焦触发 change 重绘预览、把点击目标节点替换掉
    el.addEventListener("mousedown", function (e) {
      const sqlCp = e.target.closest(".tgb-sq-copy");
      if (sqlCp) {
        e.preventDefault();
        const wrap0 = sqlCp.closest(".tgb-sq-wrap");
        const pre0 = wrap0 && wrap0.querySelector(".tgb-sq-code");
        if (pre0) tgbNfCopySql(pre0.dataset.sql || pre0.textContent || "");
        return;
      }
      const sp = e.target.closest(".tgb-nfp-spoiler");
      if (sp) { e.preventDefault(); sp.classList.toggle("is-open"); return; }
      const fold = e.target.closest(".tgb-nfp-quote-fold");
      if (fold) {
        e.preventDefault();
        const q = fold.closest(".tgb-nfp-quote");
        if (q) {
          const open = q.classList.toggle("is-open");
          fold.textContent = open ? "收起" : "展开";
        }
        return;
      }
      const tm = e.target.closest(".tgb-nfp-time");
      if (tm) {
        e.preventDefault();
        if (tm.dataset.alt === "1") {
          tm.textContent = tm.dataset.main || tm.textContent;
          tm.dataset.alt = "0";
        } else {
          tm.dataset.main = tm.textContent;
          const u = Number(tm.dataset.unix);
          tm.textContent = u > 0 ? new Date(u * 1000).toLocaleString() : (tm.dataset.fmt || tm.textContent);
          tm.dataset.alt = "1";
        }
      }
    });
  }
  const n = tgbGraph().nodes.find(function (x) { return x.id === TGB.selectedId; });
  if (!n) { el.innerHTML = '<div class="tgb-nfp-empty">请先选中一个节点</div>'; return; }
  tgbNfRealPrepare(n);
  el.innerHTML = tgbNfPreviewHtml(n);
}
function tgbNfActiveVarSet(name) {
  const v = name || "";
  if (TGB.nfActiveVar === v) return;
  TGB.nfActiveVar = v;
  tgbNfPreviewRefresh();
}
function tgbFid(id, scope) { return id + "__" + (scope || "side"); }

/* ---------------- 发送消息：多格式标签编辑区（参考 Markdown 编辑器） ---------------- */
const TGB_FMT_MODES = [
  { v: "", k: "text", label: "纯文本", ico: "bi-fonts",
    ph: "支持 {{变量}}；纯文本不解析任何格式标记",
    tip: "纯文本：消息原样发送，不解析 Markdown / HTML 标记，最省心。" },
  { v: "HTML", k: "text_html", label: "HTML", ico: "bi-code-slash",
    ph: "<b>加粗</b> <i>斜体</i> <a href=\"https://example.com\">链接</a>",
    tip: "HTML 核心标签：<b>/<strong> 粗体 · <i>/<em> 斜体 · <u>/<ins> 下划线 · <s>/<strike>/<del> 删除线 · <tg-spoiler>/<span class=\"tg-spoiler\"> 剧透 · <code> 行内代码 · <pre>/<pre><code class=\"language-python\"> 代码块 · <a href=\"\"> 链接 · <a href=\"tg://user?id=\"> 提及 · <tg-emoji> 表情 · <blockquote> 引用 · <blockquote expandable> 可展开引用；正文 < > & 按需转义。" },
  { v: "Markdown", k: "text_md", label: "Markdown", ico: "bi-markdown",
    ph: "*加粗* _斜体_ [链接](https://example.com)",
    tip: "Markdown（旧版）：*加粗* _斜体_ `行内代码` ```代码块``` [文字](链接) > 引用；特殊字符需转义。" },
  { v: "MarkdownV2", k: "text_md2", label: "MarkdownV2", ico: "bi-markdown-fill",
    ph: "*加粗* _斜体_ __下划线__ ||剧透|| [链接](https://example.com)",
    tip: "MarkdownV2 核心格式：*粗体* _斜体_ __下划线__ ~删除线~ ||剧透|| `行内代码` ```python\\n代码\\n``` [文本](url) [文本](tg://user?id=数字) ![👍](tg://emoji?id=数字) ![文本](tg://time?unix=时间戳&format=%H:%M) >引用 **>首行\\n>末行|| 可展开引用；_ * [ ] ( ) ~ ` > # + - = | { } . ! 前需加 \\ 转义。" },
];
const TGB_FMT_TOOLS = {
  "": [
    { act: "var", ico: "bi-braces", label: "变量", title: "插入 {{模板变量}}" },
    { act: "nl", ico: "bi-text-indent-left", label: "换行", title: "插入换行" },
  ],
  HTML: [
    { pre: "<b>", suf: "</b>", ph: "加粗", ico: "bi-type-bold", label: "加粗", title: "粗体 <b> 或 <strong>" },
    { pre: "<i>", suf: "</i>", ph: "斜体", ico: "bi-type-italic", label: "斜体", title: "斜体 <i> 或 <em>" },
    { pre: "<u>", suf: "</u>", ph: "下划线", ico: "bi-type-underline", label: "下划线", title: "下划线 <u> 或 <ins>" },
    { pre: "<s>", suf: "</s>", ph: "删除线", ico: "bi-type-strikethrough", label: "删除线", title: "删除线 <s> 或 <strike> / <del>" },
    { pre: '<span class="tg-spoiler">', suf: "</span>", ph: "剧透内容", ico: "bi-eye-slash", label: "剧透", title: "剧透 <span class=\"tg-spoiler\"> 或 <tg-spoiler>" },
    { pre: '<a href="https://example.com">', suf: "</a>", ph: "链接文字", ico: "bi-link-45deg", label: "链接", title: "链接 <a href=\"url\">文本</a>" },
    { pre: '<a href="tg://user?id=123456789">', suf: "</a>", ph: "用户", ico: "bi-person-at", label: "提及用户", title: "用户提及 <a href=\"tg://user?id=123456789\">文本</a>" },
    { pre: '<tg-emoji emoji-id="5368324170671202286">', suf: "</tg-emoji>", ph: "👍", ico: "bi-emoji-smile", label: "表情", title: "自定义表情 <tg-emoji emoji-id=\"...\">👍</tg-emoji>" },
    { pre: "<code>", suf: "</code>", ph: "代码", ico: "bi-code", label: "行内代码", title: "行内代码 <code>" },
    { pre: "<pre>", suf: "</pre>", ph: "代码块", ico: "bi-code-square", label: "代码块", title: "代码块 <pre>" },
    { pre: '<pre><code class="language-python">\n', suf: "\n</code></pre>", ph: "print('hello')", ico: "bi-filetype-py", label: "语言代码块", title: "带语言代码块 <pre><code class=\"language-python\">" },
    { pre: "<blockquote>", suf: "</blockquote>", ph: "引用内容", ico: "bi-blockquote-left", label: "引用", title: "引用块 <blockquote>" },
    { pre: "<blockquote expandable>", suf: "</blockquote>", ph: "可展开的引用内容", ico: "bi-chevron-expand", label: "可展开引用", title: "可展开引用 <blockquote expandable>" },
    { act: "var", ico: "bi-braces", label: "变量", title: "插入 {{模板变量}}" },
  ],
  Markdown: [
    { pre: "*", suf: "*", ph: "加粗", ico: "bi-type-bold", label: "加粗", title: "加粗 *文字*" },
    { pre: "_", suf: "_", ph: "斜体", ico: "bi-type-italic", label: "斜体", title: "斜体 _文字_" },
    { pre: "~", suf: "~", ph: "删除线", ico: "bi-type-strikethrough", label: "删除线", title: "删除线 ~文字~" },
    { pre: "[", suf: "](https://example.com)", ph: "链接文字", ico: "bi-link-45deg", label: "链接", title: "链接 [文字](网址)" },
    { pre: "`", suf: "`", ph: "代码", ico: "bi-code", label: "行内代码", title: "行内代码 `代码`" },
    { pre: "```\n", suf: "\n```", ph: "代码块", ico: "bi-code-square", label: "代码块", title: "代码块 ```" },
    { pre: "> ", suf: "", ph: "引用", ico: "bi-blockquote-left", label: "引用", title: "引用 > " },
    { act: "var", ico: "bi-braces", label: "变量", title: "插入 {{模板变量}}" },
  ],
  MarkdownV2: [
    { pre: "*", suf: "*", ph: "粗体", ico: "bi-type-bold", label: "粗体", title: "粗体 *文本*（单星号）" },
    { pre: "_", suf: "_", ph: "斜体", ico: "bi-type-italic", label: "斜体", title: "斜体 _文本_（单下划线）" },
    { pre: "__", suf: "__", ph: "下划线", ico: "bi-type-underline", label: "下划线", title: "下划线 __文本__（双下划线）" },
    { pre: "~", suf: "~", ph: "删除线", ico: "bi-type-strikethrough", label: "删除线", title: "删除线 ~文本~" },
    { pre: "||", suf: "||", ph: "剧透内容", ico: "bi-eye-slash", label: "剧透", title: "剧透隐藏 ||文本||" },
    { pre: "`", suf: "`", ph: "代码", ico: "bi-code", label: "行内代码", title: "行内代码 `代码`（不可嵌套）" },
    { pre: "```python\n", suf: "\n```", ph: "print('hello')", ico: "bi-filetype-py", label: "代码块", title: "代码块 ```语言\\n代码\\n```" },
    { pre: "[", suf: "](https://example.com)", ph: "链接文字", ico: "bi-link-45deg", label: "链接", title: "链接 [文本](url)" },
    { pre: "[", suf: "](tg://user?id=123456789)", ph: "用户", ico: "bi-person-at", label: "提及用户", title: "用户提及 [文本](tg://user?id=数字)" },
    { act: "insert", ins: "![👍](tg://emoji?id=5368324170671202286)", ico: "bi-emoji-smile", label: "表情", title: "自定义表情 ![👍](tg://emoji?id=数字)" },
    { act: "insert", ins: "![15:20](tg://time?unix=1735533600&format=%H:%M)", ico: "bi-clock", label: "时间", title: "日期时间 ![文本](tg://time?unix=时间戳&format=格式)" },
    { pre: "> ", suf: "", ph: "引用", ico: "bi-blockquote-left", label: "引用", title: "引用块 >行1\\n>行2" },
    { pre: "**>", suf: "\n>末行||", ph: "行1", ico: "bi-chevron-expand", label: "可展开引用", title: "可展开引用 **>行1\\n>末行||" },
    { act: "escape", ico: "bi-shield-lock", label: "转义", title: "把选中文本按 MarkdownV2 规则转义（保留 {{变量}}）" },
    { act: "var", ico: "bi-braces", label: "变量", title: "插入 {{模板变量}}" },
  ],
};
function tgbMsgMode(mode) {
  return TGB_FMT_MODES.find(function (m) { return m.v === (mode || ""); }) || TGB_FMT_MODES[0];
}
/* 模板消息字段复用四格式编辑模块：节点类型 → 使用该编辑器的字段 key 列表
   （内容按格式分键保存：<base>、<base>_html、<base>_md、<base>_md2；格式存 parse_mode） */
const TGB_RICH_FIELDS = {
  "action.chat_info": ["template"],
  "action.group_settings": ["admins_template"],
  "action.group_members": ["template"],
  "action.chat_picker": ["template"],
  "action.save_db": ["template"],
  "action.query_messages": ["template"],
  "action.query_logs": ["template"],
  "action.db_query": ["template"],
  "action.media_nav": ["template"],
  "action.video_manage": ["template"],
  "action.channel_manage": ["template"],
  "action.invite_link": ["template"],
  "action.media_stats": ["template"],
  "action.data_stats": ["template"],
  "action.user_manage": ["tpl_home", "tpl_list"],
  "action.poll": ["template"],
  "action.quiz": ["template"],
  "action.stop_poll": ["template"],
  "action.lottery": ["template"],
};
const TGB_FMT_SUFS = { "": "", "HTML": "_html", "Markdown": "_md", "MarkdownV2": "_md2" };
/* ---------- 格式互转：以「安全 HTML」为中间表示，在纯文本/HTML/Markdown/MarkdownV2 间转换 ---------- */
function tgbMsgProtectVars(s) {
  const vars = [];
  const out = String(s == null ? "" : s).replace(/\{\{\s*[\w.]+\s*\}\}/g, function (m) {
    vars.push(m); return "\u0000" + (vars.length - 1) + "\u0000";
  });
  return { s: out, vars: vars };
}
function tgbMsgRestoreVars(s, vars) {
  return String(s).replace(/\u0000(\d+)\u0000/g, function (_, i) { return vars[Number(i)] || ""; });
}
function tgbMsgEscHtml(s) {
  return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
function tgbMsgUnescHtml(s) {
  return String(s).replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'").replace(/&amp;/g, "&");
}
/* HTML → 中间表示（仅保留 Telegram 白名单标签，别名规范化，换行统一为 \n） */
function tgbMsgDecodeHtml(s) {
  const str = String(s == null ? "" : s).replace(/\r?\n/g, "\n");
  let out = "", i = 0;
  while (i < str.length) {
    if (str[i] === "<") {
      const j = str.indexOf(">", i);
      if (j > i) {
        const tag = str.slice(i, j + 1);
        if (/^<br\s*\/?>$/i.test(tag)) { out += "\n"; i = j + 1; continue; }
        // <span class="tg-spoiler"> → <tg-spoiler>；</span> → </tg-spoiler>
        if (/^<span\s+class=["']tg-spoiler["']\s*>$/i.test(tag)) { out += "<tg-spoiler>"; i = j + 1; continue; }
        if (/^<\/span>$/i.test(tag)) { out += "</tg-spoiler>"; i = j + 1; continue; }
        const m = /^<(\/?)(b|strong|i|em|u|ins|s|strike|del|code|pre|blockquote|tg-spoiler|tg-emoji|a)(\s[^>]*)?>$/i.exec(tag);
        if (m) {
          const map = { strong: "b", em: "i", ins: "u", strike: "s", del: "s" };
          const name = map[m[2].toLowerCase()] || m[2].toLowerCase();
          const attrs = m[3] || "";
          if (name === "a" && !m[1]) {
            const hm = /\s*href=["']([^"']*)["']/i.exec(attrs);
            out += '<a href="' + (hm ? tgbMsgEscHtml(hm[1]) : "") + '">';
          } else if (name === "code" && !m[1]) {
            const cm = /\s*class=["']language-([\w+#.-]+)["']/i.exec(attrs);
            out += cm ? '<code class="language-' + tgbMsgEscHtml(cm[1]) + '">' : "<code>";
          } else if (name === "blockquote" && !m[1]) {
            out += /\bexpandable\b/i.test(attrs) ? "<blockquote expandable>" : "<blockquote>";
          } else if (name === "tg-emoji" && !m[1]) {
            const em = /\s*emoji-id=["'](\d+)["']/i.exec(attrs);
            out += em ? '<tg-emoji emoji-id="' + em[1] + '">' : "<tg-emoji>";
          } else if (attrs.trim()) {
            out += "&lt;"; i++; continue; // 未知属性，按纯文本转义
          } else out += "<" + (m[1] || "") + name + ">";
          i = j + 1; continue;
        }
      }
      out += "&lt;"; i++; continue;
    }
    if (str[i] === "&") {
      const ent = /^&(amp|lt|gt|quot|#39);/.exec(str.slice(i));
      if (ent) { out += str.slice(i, i + ent[0].length); i += ent[0].length; continue; }
      out += "&amp;"; i++; continue;
    }
    out += str[i]; i++;
  }
  return out;
}
/* Markdown / MarkdownV2 → 中间表示 */
function tgbMsgDecodeMd(s, v2) {
  const str = String(s == null ? "" : s).replace(/\r?\n/g, "\n");
  const codes = [], escs = [], expQuotes = [], emojis = [];
  let out = str.replace(/```([^\n`]*)\n?([\s\S]*?)```/g, function (_, lang, body) {
    lang = String(lang || "").trim();
    const inner = tgbMsgEscHtml(body.replace(/^\n|\n$/g, ""));
    codes.push(lang ? '<pre><code class="language-' + tgbMsgEscHtml(lang) + '">' + inner + "</code></pre>"
                    : "<pre>" + inner + "</pre>");
    return "\u0001" + (codes.length - 1) + "\u0002";
  });
  out = out.replace(/`([^`\n]+)`/g, function (_, body) {
    codes.push("<code>" + tgbMsgEscHtml(body) + "</code>");
    return "\u0001" + (codes.length - 1) + "\u0002";
  });
  // 保护被反斜杠转义的字面量字符，避免把 \| 当成剧透、\* 当成粗体
  if (v2) out = out.replace(/\\([_~`\[\]()>#+\-=|{}!.])/g, function (_, c) {
    escs.push(c); return "\u0007" + (escs.length - 1) + "\u0008";
  });
  else out = out.replace(/\\([*_`\[\]])/g, "$1");
  if (v2) {
    // 可展开引用：**>行1\n>末行||
    out = out.replace(/\*\*>([\s\S]*?)\|\|/g, function (_, body) {
      const lines = body.split("\n").map(function (l) {
        return tgbMsgEscHtml(l.replace(/^>\s?/, ""));
      });
      expQuotes.push("<blockquote expandable>" + lines.join("\n") + "</blockquote>");
      return "\u0009" + (expQuotes.length - 1) + "\u000A";
    });
    // 自定义表情 ![👍](tg://emoji?id=数字)
    out = out.replace(/!\[([^\]\n]*)\]\(tg:\/\/emoji\?id=(\d+)\)/gi, function (_, label, id) {
      emojis.push('<tg-emoji emoji-id="' + id + '">' + tgbMsgEscHtml(label || "👍") + "</tg-emoji>");
      return "\u000B" + (emojis.length - 1) + "\u000C";
    });
    // 日期时间 ![文本](tg://time?...)：HTML 模式无对应实体，降级为可读本地时间文字
    out = out.replace(/!\[([^\]\n]*)\]\((tg:\/\/time\?[^)\s]+)\)/gi, function (_, label, url) {
      const um = /[?&]unix=(\d+)/i.exec(url), fm = /[?&]format=([^&]+)/i.exec(url);
      let fmt = fm ? fm[1] : "%H:%M";
      try { fmt = decodeURIComponent(fmt); } catch (_) {}
      return tgbMsgEscHtml(um ? tgbNfTimeFmt(um[1], fmt) : (label || fmt));
    });
  }
  out = tgbMsgEscHtml(out);
  out = out.replace(/\u0001(\d+)\u0002/g, function (_, i) { return codes[Number(i)] || ""; });
  out = out.replace(/\[([^\]\n]+)\]\(([^)\s]+)\)/g, function (_, label, url) {
    const u = tgbMsgUnescHtml(url);
    if (/^(https?:\/\/|t\.me\/|@|tg:\/\/user\?id=\d+)/i.test(u)) {
      return '<a href="' + tgbMsgEscHtml(u) + '">' + label + "</a>";
    }
    return label;
  });
  if (v2) out = out.replace(/\|\|((?:(?!\|\|)[\s\S])+?)\|\|/g, "<tg-spoiler>$1</tg-spoiler>");
  if (v2) out = out.replace(/__([^_\n]+)__/g, "<u>$1</u>");
  out = out.replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>");
  out = out.replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, function (_, p, t) { return p + "<b>" + t + "</b>"; });
  out = out.replace(/(^|[^_])_([^_\n]+)_(?!_)/g, function (_, p, t) { return p + "<i>" + t + "</i>"; });
  out = out.replace(/~([^~\n]+)~/g, "<s>$1</s>");
  out = out.split("\n").map(function (line) {
    const mm = /^&gt;\s?/.exec(line);
    return mm ? "<blockquote>" + line.slice(mm[0].length) + "</blockquote>" : line;
  }).join("\n");
  return out.replace(/\u0007(\d+)\u0008/g, function (_, i) { return tgbMsgEscHtml(escs[Number(i)] || ""); })
    .replace(/\u0009(\d+)\u000A/g, function (_, i) { return expQuotes[Number(i)] || ""; })
    .replace(/\u000B(\d+)\u000C/g, function (_, i) { return emojis[Number(i)] || ""; });
}
/* 中间表示 → 目标格式 */
function tgbMsgEncode(canon, toMode) {
  if (toMode === "HTML") return canon; // 中间表示即 Telegram 白名单 HTML
  const plain = toMode === "", mdv2 = toMode === "MarkdownV2";
  const esc = mdv2
    ? function (t) { return String(t).replace(/(\{\{[\w.]+\}\})|([_~`\[\]()>#+\-=|{}!.])/g,
        function (m, tok, ch) { return tok ? tok : "\\" + ch; }); }
    : function (t) { return String(t).replace(/(\{\{[\w.]+\}\})|([*_`\[\]])/g,
        function (m, tok, ch) { return tok ? tok : "\\" + ch; }); };
  const txt = function (t) { t = tgbMsgUnescHtml(t); return plain ? t : esc(t); };
  const escHref = function (u) { return mdv2 ? String(u).replace(/\)/g, "\\)") : String(u); };
  const needNl = function () { return !plain && out && out[out.length - 1] !== "\n"; };
  const re = /<a\s+href="([^"]*)">([\s\S]*?)<\/a>|<blockquote(\s+expandable)?>([\s\S]*?)<\/blockquote>|<tg-spoiler>([\s\S]*?)<\/tg-spoiler>|<tg-emoji\s+emoji-id="(\d+)">([\s\S]*?)<\/tg-emoji>|<pre>(?:<code class="language-([\w+#.-]+)">)?([\s\S]*?)(?:<\/code>)?<\/pre>|<\/?(?:b|i|u|s|code)>/gi;
  let out = "", last = 0, m;
  while ((m = re.exec(canon)) !== null) {
    out += txt(canon.slice(last, m.index));
    if (m[1] !== undefined) {
      const label = txt(m[2]), href = escHref(tgbMsgUnescHtml(m[1]));
      out += plain ? label : ("[" + label + "](" + href + ")");
    } else if (m[3] !== undefined) {
      const inner = txt(m[4]);
      if (plain) out += inner;
      else if (/\bexpandable\b/i.test(m[3])) {
        const ls = inner.split("\n").map(function (l, i) { return (i === 0 ? "**>" : ">") + l; });
        out += (needNl() ? "\n" : "") + ls.join("\n") + "||\n";
      } else out += (needNl() ? "\n" : "") + inner.split("\n").map(function (l) { return "> " + l; }).join("\n") + "\n";
    } else if (m[5] !== undefined) {
      out += (mdv2 && !plain) ? ("||" + txt(m[5]) + "||") : txt(m[5]);
    } else if (m[6] !== undefined) {
      const label = txt(m[7]);
      out += (mdv2 && !plain) ? ("![" + label + "](tg://emoji?id=" + m[6] + ")") : label;
    } else if (m[8] !== undefined) {
      // 代码块内部按 Telegram 规则原样保留，不做格式转义
      const body = tgbMsgUnescHtml(m[9].replace(/<br\s*\/?>/gi, "\n"));
      out += plain ? body : ((needNl() ? "\n" : "") + "```" + (m[8] || "") + "\n" + body + "\n```\n");
    } else if (!plain) {
      const tag = m[0].toLowerCase();
      if (tag === "<b>" || tag === "</b>") out += "*";
      else if (tag === "<i>" || tag === "</i>") out += "_";
      else if (tag === "<s>" || tag === "</s>") out += "~";
      else if (tag === "<code>" || tag === "</code>") out += "`";
      else if ((tag === "<u>" || tag === "</u>") && mdv2) out += "__";
    }
    last = re.lastIndex;
  }
  return out + txt(canon.slice(last));
}
function tgbMsgConvertFormat(src, fromMode, toMode) {
  fromMode = (fromMode || "").trim(); toMode = (toMode || "").trim();
  if (fromMode === toMode) return src;
  const A = tgbMsgProtectVars(src);
  let canon;
  if (fromMode === "HTML") canon = tgbMsgDecodeHtml(A.s);
  else if (fromMode === "Markdown" || fromMode === "MarkdownV2") canon = tgbMsgDecodeMd(A.s, fromMode === "MarkdownV2");
  else canon = tgbMsgEscHtml(A.s);
  return tgbMsgRestoreVars(tgbMsgEncode(canon, toMode), A.vars);
}
function tgbNfActiveText(p) {
  const m = tgbMsgMode(p.parse_mode);
  return Object.prototype.hasOwnProperty.call(p, m.k) ? p[m.k] : (p.text || "");
}
function tgbMsgEditorToolsHtml(mode) {
  return (TGB_FMT_TOOLS[mode] || TGB_FMT_TOOLS[""]).map(function (t) {
    const attrs = t.act ? ('data-act="' + t.act + '"' + (t.ins ? ' data-ins="' + tgbEsc(t.ins) + '"' : "")) :
      'data-pre="' + tgbEsc(t.pre) + '" data-suf="' + tgbEsc(t.suf) + '" data-ph="' + tgbEsc(t.ph) + '"';
    return '<button type="button" class="tgb-me-tool" ' + attrs +
      ' title="' + tgbEsc(t.title) + '"><i class="bi ' + t.ico + '"></i>' +
      (t.label ? "<span>" + tgbEsc(t.label) + "</span>" : "") + "</button>";
  }).join("");
}
function tgbMsgEditorHtml(n, base, opts) {
  base = base || "text";
  opts = opts || {};
  const p = n.params || {};
  const mode = (p.parse_mode || "").trim();
  const m = tgbMsgMode(mode);
  const tabs = TGB_FMT_MODES.map(function (x) {
    return '<button type="button" class="tgb-me-tab' + (x.v === mode ? " active" : "") +
      '" data-fmt="' + tgbEsc(x.v) + '"><i class="bi ' + x.ico + '"></i>' +
      tgbEsc(x.label) + "</button>";
  }).join("");
  const hasBase = Object.prototype.hasOwnProperty.call(p, base);
  const panes = TGB_FMT_MODES.map(function (x) {
    const k = base + TGB_FMT_SUFS[x.v];
    let val = Object.prototype.hasOwnProperty.call(p, k) ? p[k]
      : ((x.v === mode && x.v) ? (p[base] || "") : "");
    // 节点参数尚未保存过该字段时，用 schema 默认模板预填（如 chat_picker 的默认版式）
    if (x.v === "" && !hasBase && opts.def) val = opts.def;
    const ph = (x.v === "" && opts.ph) ? opts.ph : x.ph;
    return '<div class="tgb-me-pane' + (x.v === mode ? " active" : "") +
      '" data-fmt="' + tgbEsc(x.v) + '"><textarea data-k="' + tgbEsc(k) +
      '" rows="' + (opts.rows || 5) + '" placeholder="' + tgbEsc(ph) + '">' + tgbEsc(val) + "</textarea></div>";
  }).join("");
  const label = opts.label || "消息内容";
  return '<div class="tgb-field tgb-msg-ed" data-me-base="' + tgbEsc(base) + '"><label>' + tgbEsc(label) +
    '<span class="tgb-me-lbl-tip">切换格式自动转换内容 · 上方标签与工具栏快捷编辑</span></label>' +
    '<div class="tgb-me-tabs">' + tabs + "</div>" +
    '<div class="tgb-me-tools">' + tgbMsgEditorToolsHtml(mode) + "</div>" +
    '<div class="tgb-me-panes">' + panes + "</div>" +
    '<div class="tgb-me-tip"><i class="bi bi-info-circle"></i> ' + tgbEsc(m.tip) + "</div>" +
    '<input type="hidden" class="tgb-me-mode" data-k="parse_mode" value="' + tgbEsc(mode) + '"></div>';
}
/* ---------- 万能代码卡片：CodeMirror 代码编辑器（Python 语法高亮） ----------
   原始 textarea 保留为表单值载体（data-k 收集 / 双向同步都走它），
   CodeMirror 只做显示与编辑，变化时回写 textarea 并派发 input 事件。 */
function tgbCodeEditorInit(scope) {
  if (!scope || !window.CodeMirror) return;
  scope.querySelectorAll("textarea.tgb-code-ta").forEach(function (ta) {
    if (ta._tgbCm) return;
    const host = document.createElement("div");
    host.className = "tgb-code-cm";
    ta.parentNode.insertBefore(host, ta.nextSibling);
    ta.style.display = "none";
    const cm = CodeMirror(host, {
      value: ta.value || "",
      mode: "python",
      theme: (typeof ideCmTheme === "function") ? ideCmTheme() : "material-darker",
      lineNumbers: true,
      lineWrapping: true,
      matchBrackets: true,
      autoCloseBrackets: true,
      indentUnit: 4,
      tabSize: 4,
      indentWithTabs: false,
      extraKeys: {
        Tab: function (c) {
          if (c.somethingSelected()) c.indentSelection("add");
          else c.replaceSelection("    ", "end");
        },
        "Shift-Tab": function (c) { c.indentSelection("subtract"); }
      }
    });
    ta._tgbCm = cm;
    cm.on("change", function () {
      const v = cm.getValue();
      if (ta.value !== v) {
        ta.value = v;
        ta.dispatchEvent(new Event("input", { bubbles: true }));
      }
    });
    ta.addEventListener("input", function () {
      if (cm.getValue() !== ta.value) cm.setValue(ta.value);
    });
    if (typeof ensureMode === "function") {
      ensureMode("py").then(function (m) {
        if (m && ta._tgbCm === cm) cm.setOption("mode", m);
      }).catch(function () {});
    }
    cm.setSize("100%", null);
    setTimeout(function () { try { cm.refresh(); } catch (_) {} }, 0);
  });
}
function tgbCodeEditorSync(scope) {
  if (!scope) return;
  scope.querySelectorAll("textarea.tgb-code-ta").forEach(function (ta) {
    const cm = ta._tgbCm;
    if (cm && cm.getValue() !== ta.value) cm.setValue(ta.value);
  });
}
function tgbMsgEditorApplyMode(root) {
  if (!root) return;
  const hid = root.querySelector("input.tgb-me-mode");
  const mode = (hid ? hid.value : "").trim();
  root.querySelectorAll(".tgb-me-tab").forEach(function (b) {
    b.classList.toggle("active", b.dataset.fmt === mode);
  });
  root.querySelectorAll(".tgb-me-pane").forEach(function (d) {
    d.classList.toggle("active", d.dataset.fmt === mode);
  });
  const tools = root.querySelector(".tgb-me-tools");
  if (tools) tools.innerHTML = tgbMsgEditorToolsHtml(mode);
  const tip = root.querySelector(".tgb-me-tip");
  if (tip) tip.innerHTML = '<i class="bi bi-info-circle"></i> ' + tgbEsc(tgbMsgMode(mode).tip);
}
function tgbMsgEditorSetMode(ed, mode) {
  if (!ed) return;
  const hid = ed.querySelector("input.tgb-me-mode");
  if (!hid) return;
  const old = (hid.value || "").trim();
  // 切换标签时把当前格式内容自动转换成目标格式，写入目标输入框
  const fromPane = ed.querySelector(".tgb-me-pane.active");
  const fromTa = fromPane && fromPane.querySelector("textarea");
  const toTa = ed.querySelector('.tgb-me-pane[data-fmt="' + mode + '"] textarea');
  if (fromTa && toTa && old !== mode) {
    const converted = tgbMsgConvertFormat(fromTa.value, old, mode);
    if (toTa.value !== converted) {
      toTa.value = converted;
      toTa.dispatchEvent(new Event("input", { bubbles: true }));
      toTa.dispatchEvent(new Event("change", { bubbles: true }));
    }
  }
  hid.value = mode;
  hid.dispatchEvent(new Event("input", { bubbles: true }));
  hid.dispatchEvent(new Event("change", { bubbles: true }));
  tgbMsgEditorApplyMode(ed);
  // 同一表单（右栏 / 悬浮框）与对侧表单里共享 parse_mode 的编辑器同步切换
  const formRoot = ed.closest("#tgbNodeFloat,#tgbInspector") || ed.parentElement;
  const syncOthers = function (scope, skip) {
    if (!scope) return;
    scope.querySelectorAll(".tgb-msg-ed").forEach(function (other) {
      if (other === skip) { tgbMsgEditorApplyMode(other); return; }
      const oh = other.querySelector("input.tgb-me-mode");
      if (oh && oh.value !== mode) {
        oh.value = mode;
        oh.dispatchEvent(new Event("input", { bubbles: true }));
        oh.dispatchEvent(new Event("change", { bubbles: true }));
      }
      tgbMsgEditorApplyMode(other);
    });
  };
  syncOthers(formRoot, ed);
  const peer = tgbFloatPeer(formRoot);
  syncOthers(peer, null);
}
function tgbMsgEditorTool(root, btn) {
  if (!root) return;
  const pane = root.querySelector(".tgb-me-pane.active");
  const ta = pane && pane.querySelector("textarea");
  if (!ta) return;
  const act = btn.dataset.act;
  if (act === "var") {
    const st = ta.selectionStart, en = ta.selectionEnd;
    ta.value = ta.value.slice(0, st) + "{{" + ta.value.slice(en);
    try { ta.setSelectionRange(st + 2, st + 2); } catch (_) {}
    ta.focus();
    ta.dispatchEvent(new Event("input", { bubbles: true }));
    tgbVarHintCheck(ta);
    return;
  }
  if (act === "nl") {
    const st = ta.selectionStart, en = ta.selectionEnd;
    ta.value = ta.value.slice(0, st) + "\n" + ta.value.slice(en);
    try { ta.setSelectionRange(st + 1, st + 1); } catch (_) {}
    ta.focus();
    ta.dispatchEvent(new Event("input", { bubbles: true }));
    ta.dispatchEvent(new Event("change", { bubbles: true }));
    return;
  }
  if (act === "insert") {
    const st = ta.selectionStart, en = ta.selectionEnd;
    const ins = btn.dataset.ins || "";
    ta.value = ta.value.slice(0, st) + ins + ta.value.slice(en);
    try { ta.setSelectionRange(st + ins.length, st + ins.length); } catch (_) {}
    ta.focus();
    ta.dispatchEvent(new Event("input", { bubbles: true }));
    ta.dispatchEvent(new Event("change", { bubbles: true }));
    return;
  }
  if (act === "escape") {
    const st = ta.selectionStart, en = ta.selectionEnd;
    const src = ta.value.slice(st, en) || ta.value;
    // 逐段转义，保留 {{变量}} 原样不转义
    const out = String(src).replace(/(\{\{[\w.]+\}\})|([_~`\[\]()>#+\-=|{}!.])/g,
      function (m, tok, ch) { return tok ? tok : ("\\" + ch); });
    ta.value = st === en ? out : (ta.value.slice(0, st) + out + ta.value.slice(en));
    ta.focus();
    ta.dispatchEvent(new Event("input", { bubbles: true }));
    ta.dispatchEvent(new Event("change", { bubbles: true }));
    return;
  }
  const pre = btn.dataset.pre || "", suf = btn.dataset.suf || "", ph = btn.dataset.ph || "文字";
  const st = ta.selectionStart, en = ta.selectionEnd;
  const sel = ta.value.slice(st, en) || ph;
  ta.value = ta.value.slice(0, st) + pre + sel + suf + ta.value.slice(en);
  const a = st + pre.length, b = a + sel.length;
  ta.focus();
  try { ta.setSelectionRange(a, b); } catch (_) {}
  ta.dispatchEvent(new Event("input", { bubbles: true }));
  ta.dispatchEvent(new Event("change", { bubbles: true }));
}

/* ---------- 按钮回调触发器：详细配置引导与实时匹配测试 ---------- */
const TGB_CB_MODES = [
  { key: "exact", name: "精确匹配", ico: "bi-bullseye",
    desc: "回调数据与填写值完全一致才触发（区分大小写）；留空则匹配任意按钮。",
    eg: "填 help,status,about → 按钮「帮助:/help」点击后 callback=help 命中。",
    vars: "{{callback}}" },
  { key: "starts", name: "前缀 · 动态参数", ico: "bi-input-cursor-text",
    desc: "以填写的前缀开头即触发，适合「动作:参数」按钮，动态值自动提取到 {{cb_arg}}。",
    eg: "前缀填 del: → 按钮「删除:del:123」得 {{cb_key}}=del、{{cb_arg}}=123、{{cb_p1}}=123。",
    vars: "{{cb_key}} {{cb_arg}} {{cb_p1}}~{{cb_p3}}" },
  { key: "contains", name: "包含匹配", ico: "bi-search",
    desc: "回调数据包含填写的关键字即触发（不区分大小写），适合一类按钮共用。",
    eg: "填 vip → 可同时命中 vip_buy、buy_vip、VIP_2026。",
    vars: "{{callback}}" },
  { key: "regex", name: "正则匹配", ico: "bi-braces-asterisk",
    desc: "按 Python 正则搜索回调数据（不区分大小写），捕获组写入 {{cb_m1}}~{{cb_m3}}。",
    eg: "填 ^page:(\\d+):(\\w+)$ → 按钮「第2页:page:2:cat」得 {{cb_m1}}=2、{{cb_m2}}=cat。",
    vars: "{{cb_m1}} {{cb_m2}} {{cb_m3}}" },
];
const TGB_CB_TPLS = [
  { name: "多个固定按钮", callback: "help,status,about", mode: "exact", sample: "help",
    tip: "一个触发器响应帮助 / 状态 / 关于三个按钮" },
  { name: "前缀动态参数", callback: "del:", mode: "starts", sample: "del:123",
    tip: "删除:del:123 → {{cb_arg}}=123" },
  { name: "正则捕获", callback: "^item:(\\d+):(.+)$", mode: "regex", sample: "item:8:苹果",
    tip: "查看:item:8:苹果 → {{cb_m1}}=8、{{cb_m2}}=苹果" },
  { name: "匹配全部按钮", callback: "", mode: "exact", sample: "help",
    tip: "回调数据留空，任意内联按钮都触发" },
];
const TGB_CB_VARS = [
  ["{{callback}}", "用户点击按钮的完整回调数据，如 del:123"],
  ["{{cb_key}}", "第一段关键字（按 : # 空格 拆分），如 del"],
  ["{{cb_arg}}", "去掉前缀后的全部动态参数，如 123 或 2:cat"],
  ["{{cb_p1}} ~ {{cb_p3}}", "按分隔符拆出的第 1~3 个参数片段"],
  ["{{cb_m1}} ~ {{cb_m3}}", "「正则」模式下的第 1~3 个捕获组"],
];
function tgbCbValues(raw) {
  return String(raw == null ? "" : raw).split(/[\r\n,，;；|]+/).map(function (s) { return s.trim(); }).filter(Boolean);
}
function tgbCbDynVars(cb) {
  const out = { cb_key: "", cb_arg: "", cb_p1: "", cb_p2: "", cb_p3: "" };
  const s = String(cb || "").trim();
  if (!s) return out;
  const parts = s.split(/[:|#\s]+/).filter(Boolean);
  if (parts.length) {
    out.cb_key = parts[0];
    out.cb_arg = s.slice(parts[0].length).replace(/^[:|# \t]+/, "");
    for (let i = 1; i <= 3; i++) out["cb_p" + i] = parts[i] || "";
  }
  return out;
}
function tgbCbTestMatch(raw, mode, sample) {
  const pats = tgbCbValues(raw), got = String(sample == null ? "" : sample);
  let hit = !pats.length, cap = {}, err = "";
  for (let i = 0; i < pats.length && pats.length; i++) {
    const pat = pats[i];
    if (mode === "starts") {
      if (got.startsWith(pat)) { hit = true; break; }
    } else if (mode === "contains") {
      if (got.toLowerCase().indexOf(pat.toLowerCase()) >= 0) { hit = true; break; }
    } else if (mode === "regex") {
      try {
        const m = new RegExp(pat, "i").exec(got);
        if (m) {
          hit = true;
          cap = { cb_m1: m[1] || "", cb_m2: m[2] || "", cb_m3: m[3] || "" };
          break;
        }
      } catch (e) { err = "正则语法有误：" + (e && e.message || String(e)); break; }
    } else if (got === pat) { hit = true; break; }
  }
  return { hit: hit, err: err, vars: Object.assign({ callback: got }, tgbCbDynVars(got), cap) };
}
function tgbCbGuideHtml() {
  const modeCards = TGB_CB_MODES.map(function (m) {
    return '<button type="button" class="tgb-cb-mode" data-cb-mode="' + m.key + '">' +
      '<div class="tgb-cb-mode-t"><i class="bi ' + m.ico + '"></i><b>' + tgbEsc(m.name) + "</b>" +
      '<code>' + tgbEsc(m.key) + "</code></div>" +
      '<div class="tgb-cb-mode-d">' + tgbEsc(m.desc) + "</div>" +
      '<div class="tgb-cb-mode-e">例：' + tgbEsc(m.eg) + "</div>" +
      '<div class="tgb-cb-mode-v">可用变量：<code>' + tgbEsc(m.vars) + "</code></div></button>";
  }).join("");
  const tplBtns = TGB_CB_TPLS.map(function (t, i) {
    return '<button type="button" class="tgb-cb-tpl" data-cb-tpl="' + i + '" title="' + tgbEsc(t.tip) + '">' +
      '<b>' + tgbEsc(t.name) + "</b><span>" + tgbEsc(t.tip) + "</span></button>";
  }).join("");
  const varRows = TGB_CB_VARS.map(function (v) {
    return "<tr><td><code>" + tgbEsc(v[0]) + "</code></td><td>" + tgbEsc(v[1]) + "</td></tr>";
  }).join("");
  return '<div class="tgb-cb-guide"><div class="tgb-cb-sec"><div class="tgb-cb-sec-h">' +
      '<i class="bi bi-list-check"></i> 当前配置解析（随输入实时更新）</div>' +
      '<div class="tgb-cb-summary"><span class="tgb-cb-sum-lb">已填回调值</span>' +
      '<div class="tgb-cb-chips" data-cb-parsed></div></div>' +
      '<div class="tgb-cb-summary"><span class="tgb-cb-sum-lb">当前匹配方式</span>' +
      '<div class="tgb-cb-sum-tx" data-cb-modesum></div></div></div>' +
    '<div class="tgb-cb-sec"><div class="tgb-cb-sec-h"><i class="bi bi-sliders"></i> ' +
      '常用配置模板（点击一键填入，可再修改）</div><div class="tgb-cb-tpls">' + tplBtns + "</div></div>" +
    '<div class="tgb-cb-sec"><div class="tgb-cb-sec-h"><i class="bi bi-diagram-2"></i> ' +
      '匹配方式详解（点击卡片可直接切换）</div><div class="tgb-cb-modes">' + modeCards + "</div></div>" +
    '<div class="tgb-cb-sec"><div class="tgb-cb-sec-h"><i class="bi bi-lightning-charge"></i> ' +
      '实时匹配测试（模拟用户点击某个按钮）</div>' +
      '<div class="tgb-cb-testrow"><input type="text" data-cb-test placeholder="输入模拟 callback_data，如 del:123 或 item:8:苹果">' +
      '<button type="button" class="tgb-btn" data-cb-test-clear title="恢复推荐示例"><i class="bi bi-arrow-counterclockwise"></i></button></div>' +
      '<div class="tgb-cb-testout" data-cb-testout></div></div>' +
    '<div class="tgb-cb-sec"><div class="tgb-cb-sec-h"><i class="bi bi-code-square"></i> ' +
      '回调数据写法</div><div class="tgb-cb-notes">' +
      '<div>• 多个回调值可用 <code>换行</code>、<code>逗号 ,</code>、<code>竖线 |</code>、<code>分号 ;</code> 分隔，任一命中即触发。</div>' +
      '<div>• 留空表示匹配 <b>所有</b> 内联按钮；按钮在「发送消息」节点写 <code>显示文字:回调数据</code>，如 <code>帮助:/help</code>、<code>删除:del:123</code>。</div>' +
      '<div>• 建议回调值用不带 <code>/</code> 的短标识（如 <code>help</code>）：以 <code>/</code> 开头（如 <code>/help</code>）时真实点击会同时命中「命令触发」，可能走两条流程。</div>' +
      '<div>• 在「发送消息」按钮输入框点「可视化选择」，可直接列出本节点配置的所有回调值点选添加。</div>' +
      "</div></div>" +
    '<div class="tgb-cb-sec"><div class="tgb-cb-sec-h"><i class="bi bi-braces"></i> ' +
      '动态参数变量速查（供后续节点 <code>{{变量}}</code> 使用）</div>' +
      '<table class="tgb-cb-vartb"><tbody>' + varRows + "</tbody></table></div>" +
    '<div class="tgb-cb-sec"><div class="tgb-cb-sec-h"><i class="bi bi-info-circle"></i> 注意事项</div>' +
      '<div class="tgb-cb-notes">' +
      "<div>• <code>精确 / 前缀</code> 区分大小写；<code>包含 / 正则</code> 忽略大小写。</div>" +
      "<div>• 「前缀 · 动态参数」只需把前缀（如 <code>del:</code>）填进回调数据，不用写具体参数值。</div>" +
      "<div>• 「正则」模式用 Python 正则语法，如 <code>^page:(\\d+)$</code>，小括号捕获组依次为 <code>{{cb_m1}}</code>、<code>{{cb_m2}}</code>、<code>{{cb_m3}}</code>。</div>" +
      "<div>• 用户点击按钮后系统会自动应答 Telegram（不转圈），无需额外处理。</div>" +
      "</div></div></div>";
}
function tgbCbSuggestedSample(raw, mode) {
  const pats = tgbCbValues(raw), p = pats[0] || "";
  if (!p) return "help";
  if (mode === "starts") return p + (/[:|#]$/.test(p) ? "123" : ":123");
  if (mode === "regex") {
    if (p.indexOf("item") >= 0) return "item:8:苹果";
    if (p.indexOf("page") >= 0) return "page:2:cat";
    return p.replace(/[^\w:]/g, "").slice(0, 20) || "help";
  }
  return p;
}
function tgbCbGuideRefresh(guide) {
  if (!guide || !guide.classList.contains("tgb-cb-guide")) return;
  const form = guide.closest(".tgb-node-form");
  if (!form) return;
  const cbEl = form.querySelector('textarea[data-k="callback"]');
  const modeEl = form.querySelector('select[data-k="mode"]');
  const raw = cbEl ? cbEl.value : "";
  const mode = modeEl ? modeEl.value : "exact";
  const vals = tgbCbValues(raw);
  const m = TGB_CB_MODES.find(function (x) { return x.key === mode; }) || TGB_CB_MODES[0];
  const chips = guide.querySelector("[data-cb-parsed]");
  if (chips) chips.innerHTML = vals.length
    ? vals.map(function (v) { return '<span class="tgb-cb-chip">' + tgbEsc(v) + "</span>"; }).join("")
    : '<span class="tgb-cb-chip is-empty">留空 = 匹配全部按钮</span>';
  const sum = guide.querySelector("[data-cb-modesum]");
  if (sum) {
    let warn = "";
    if (mode === "starts" && vals.length && !vals.some(function (v) { return /[:|#]$/.test(v); })) {
      warn = '<div class="tgb-cb-sum-warn"><i class="bi bi-exclamation-triangle"></i> ' +
        '前缀一般以 <code>:</code> 结尾（如 <code>del:</code>），否则 <code>{{cb_arg}}</code> 取不到动态参数。</div>';
    }
    sum.innerHTML = '<b>' + tgbEsc(m.name) + "</b> · " + tgbEsc(m.desc) +
      '<div class="tgb-cb-sum-eg">例：' + tgbEsc(m.eg) + "</div>" + warn;
  }
  guide.querySelectorAll("[data-cb-mode]").forEach(function (card) {
    card.classList.toggle("active", card.dataset.cbMode === mode);
  });
  const testEl = guide.querySelector("[data-cb-test]");
  if (testEl && testEl.dataset.cbTestManual !== "1") {
    testEl.value = tgbCbSuggestedSample(raw, mode);
  }
  const out = guide.querySelector("[data-cb-testout]");
  if (out) {
    const sample = testEl ? testEl.value : "";
    if (!sample.trim()) {
      out.innerHTML = '<span class="tgb-cb-muted">在上方输入一个回调数据，即可预览是否命中及提取到的动态参数。</span>';
    } else {
      const r = tgbCbTestMatch(raw, mode, sample);
      if (r.err) {
        out.innerHTML = '<div class="tgb-cb-bad"><i class="bi bi-exclamation-triangle"></i> ' + tgbEsc(r.err) + "</div>";
      } else {
        const rows = Object.keys(r.vars).filter(function (k) { return r.vars[k] !== ""; }).map(function (k) {
          return '<span class="tgb-cb-var"><code>{{' + tgbEsc(k) + "}}</code> = " + tgbEsc(r.vars[k]) + "</span>";
        }).join("");
        out.innerHTML = '<div class="tgb-cb-' + (r.hit ? "ok" : "bad") + '"><i class="bi bi-' +
          (r.hit ? "check-circle-fill" : "x-circle-fill") + '"></i> ' +
          (r.hit ? "命中此触发器" : "不会触发（可调整回调数据或匹配方式）") + "</div>" +
          '<div class="tgb-cb-vars">' + (rows || '<span class="tgb-cb-muted">无动态参数</span>') + "</div>";
      }
    }
  }
}
function tgbCbGuideRefreshAll() {
  document.querySelectorAll(".tgb-cb-guide").forEach(tgbCbGuideRefresh);
}
function tgbCbGuideBind(root) {
  const guide = root.querySelector(".tgb-cb-guide");
  if (!guide || guide.dataset.bound === "1") return;
  guide.dataset.bound = "1";
  const cbEl = root.querySelector('textarea[data-k="callback"]');
  const modeEl = root.querySelector('select[data-k="mode"]');
  const setField = function (el, val) {
    if (!el || el.value === val) return;
    el.value = val;
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  };
  guide.addEventListener("click", function (e) {
    const card = e.target.closest("[data-cb-mode]");
    if (card) { setField(modeEl, card.dataset.cbMode); tgbCbGuideRefresh(guide); return; }
    const tpl = e.target.closest("[data-cb-tpl]");
    if (tpl) {
      const t = TGB_CB_TPLS[Number(tpl.dataset.cbTpl)];
      if (t) {
        const testEl = guide.querySelector("[data-cb-test]");
        if (testEl) { delete testEl.dataset.cbTestManual; testEl.value = t.sample; }
        setField(cbEl, t.callback);
        setField(modeEl, t.mode);
        tgbCbGuideRefresh(guide);
      }
      return;
    }
    if (e.target.closest("[data-cb-test-clear]")) {
      const testEl = guide.querySelector("[data-cb-test]");
      if (testEl) { delete testEl.dataset.cbTestManual; testEl.value = tgbCbSuggestedSample(cbEl ? cbEl.value : "", modeEl ? modeEl.value : "exact"); }
      tgbCbGuideRefresh(guide);
    }
  });
  const testEl = guide.querySelector("[data-cb-test]");
  if (testEl) testEl.addEventListener("input", function () {
    testEl.dataset.cbTestManual = "1";
    tgbCbGuideRefresh(guide);
  });
  tgbCbGuideRefresh(guide);
}

/* 节点表单主体：右侧属性面板与大悬浮编辑框共用，scope 区分内部 id 防止冲突 */
function tgbWhenMatch(when, p) {
  if (!when || !when.length) return true;
  return when.some(function (branch) {
    return Object.keys(branch).every(function (k) {
      const vals = branch[k];
      return (Array.isArray(vals) ? vals : [vals]).indexOf(String(p[k] == null ? "" : p[k])) >= 0;
    });
  });
}
function tgbBindCondFields(root) {
  if (!root) return;
  const refresh = function () {
    // 发起抽奖是从报名者名单中抽奖，「随机数字」是无名单摇号，仅即时开奖可用；
    // 禁用该选项并把历史误选值纠正为「随机抽取」，避免 0 人也开出随机号码。
    const flowSel = root.querySelector('select[data-k="flow"]');
    const modeSel = root.querySelector('select[data-k="mode"]');
    if (flowSel && modeSel) {
      const camp = flowSel.value === "发起抽奖";
      Array.prototype.forEach.call(modeSel.options, function (opt) {
        if (opt.value === "随机数字") opt.disabled = camp;
      });
      if (camp && modeSel.value === "随机数字") {
        modeSel.value = "随机抽取";
        modeSel.dispatchEvent(new Event("change", { bubbles: true }));
      }
    }
    const cur = {};
    root.querySelectorAll("[data-k]").forEach(function (el) { cur[el.dataset.k] = el.value; });
    root.querySelectorAll(".tgb-field-cond").forEach(function (box) {
      let when;
      try { when = JSON.parse(box.dataset.when || "[]"); } catch (_) { when = []; }
      box.style.display = tgbWhenMatch(when, cur) ? "" : "none";
    });
  };
  root.querySelectorAll("[data-k]").forEach(function (el) {
    el.addEventListener("change", refresh);
    if (el.tagName !== "SELECT") el.addEventListener("input", refresh);
  });
  root.querySelectorAll('select[data-k="join_mode"], select[data-k="draw_trigger"]').forEach(function (sel) {
    sel.addEventListener("change", function () {
      const rec = (TGB_LOT_REC[sel.dataset.k] || {})[sel.value] || {};
      Object.keys(rec).forEach(function (k) {
        const el = root.querySelector('[data-k="' + k + '"]');
        if (!el || el.value === rec[k]) return;
        el.value = rec[k];
        el.dispatchEvent(new Event("input", { bubbles: true }));
        if (el.tagName === "SELECT") el.dispatchEvent(new Event("change", { bubbles: true }));
      });
      refresh();
    });
  });
  refresh();
}
function tgbNodeFormHtml(n, scope) {
  const d = TGB.draft || { graph: { nodes: [] } };
  const spec = tgbNodeSpec(n.type);
  const p = n.params || {};
  const F = function (id) { return tgbFid(id, scope); };
  const isRichMsg = n.type === "action.reply";
  const richBases = TGB_RICH_FIELDS[n.type] || null;
  const fields = (spec.fields || []).map(function (f) {
    if (isRichMsg && (f.key === "text" || f.key === "parse_mode")) {
      return f.key === "text" ? tgbMsgEditorHtml(n) : "";
    }
    if (richBases && (f.key === "parse_mode" || richBases.indexOf(f.key) >= 0)) {
      return richBases.indexOf(f.key) >= 0 ? tgbMsgEditorHtml(n, f.key, { label: f.label, ph: f.placeholder, def: f.value || "" }) : "";
    }
    const val = tgbEsc(p[f.key] == null ? (f.value || "") : p[f.key]);
    let ctl;
    if (n.type === "action.create_table" && f.key === "columns") {
      ctl = tgbCtColsFieldHtml(n, f);
    } else if (f.type === "textarea") {
      const taCls = (n.type === "action.code" && f.key === "code") ? ' class="tgb-code-ta"' : "";
      ctl = '<textarea' + taCls + ' data-k="' + tgbEsc(f.key) + '" placeholder="' + tgbEsc(f.placeholder || "") +
        '" rows="' + (f.rows || 3) + '">' + val + "</textarea>";
    } else if (f.type === "select") {
      const isDb = f.options_key === "db_conns";
      if (f.options_key === "bot_tables") {
        // 目标数据表：内置 tgbot_saved + 本 Bot 独立库的自定义表（创建后自动出现在这里）
        const curTbl = String(p[f.key] == null || p[f.key] === "" ? (f.value || "tgbot_saved") : p[f.key]);
        ctl = '<select data-k="' + tgbEsc(f.key) + '" data-bot-tables="1">' +
          tgbBotTableOptionsHtml(curTbl) + "</select>";
      } else {
      const dbList = (TGB.meta && TGB.meta.db_conns) || [];
      const opts = isDb ? [""].concat(dbList.map(function (c) { return String(c.id); })) : (f.options || []);
      const optLabel = function (o) {
        if (isDb) {
          if (!o) return "内置 Bot 独立库（tgbot_saved / 自定义表）";
          const c = dbList.find(function (x) { return String(x.id) === String(o); });
          return c ? (c.name + " · " + c.kind) : String(o);
        }
        if (f.option_labels && f.option_labels[o]) return f.option_labels[o];
        return o || "（无）";
      };
      ctl = '<select data-k="' + tgbEsc(f.key) + '">' + opts.map(function (o) {
        return '<option value="' + tgbEsc(o) + '"' + (String(p[f.key] || f.value || "") === String(o) ? " selected" : "") +
          ">" + tgbEsc(optLabel(o)) + "</option>";
      }).join("") + "</select>";
      }
    } else {
      const dlId = f.datalist === "bot_tables" ? tgbEsc(F("tgbBotTablesDl")) : "";
      ctl = '<input type="' + (f.type === "number" ? "number" : f.type === "password" ? "password" : "text") +
        '" data-k="' + tgbEsc(f.key) + '"' + (dlId ? ' list="' + dlId + '"' : "") +
        ' value="' + val + '" placeholder="' + tgbEsc(f.placeholder || "") + '">' +
        (dlId ? '<datalist id="' + dlId + '" data-bot-tables-dl="1">' + tgbBotTableDatalistHtml() + "</datalist>" : "");
    }
    const vizBtn = (f.key === "keyboard" || f.key === "buttons")
      ? '<button type="button" class="tgb-kbv-open" data-kbv-open="1" title="可视化选择 / 设置按钮">' +
        '<i class="bi bi-grid-3x3-gap"></i> 可视化选择</button>'
      : "";
    const html = '<div class="tgb-field"><label' + (vizBtn ? ' class="tgb-field-has-viz"' : "") + ">" +
      tgbEsc(f.label) + vizBtn + "</label>" + ctl + "</div>";
    if (!f.when) return html;
    return '<div class="tgb-field-cond" data-when="' + tgbEsc(JSON.stringify(f.when)) + '"' +
      (tgbWhenMatch(f.when, p) ? "" : ' style="display:none"') + ">" + html + "</div>";
  }).join("");
  const kbPrev = (n.type === "action.reply" || n.type === "action.keyboard")
    ? '<div class="tgb-field"><label>按钮预览（实时）</label>' +
      '<div class="tgb-ins-desc" style="margin:0 0 6px">每行一组、组内按钮并排显示；可用「按钮布局」统一改成每行 1~4 个或全部一行。跳转按钮写法：<code>标签:https://...</code>、<code>标签:@频道或群</code>、<code>标签:t.me/xxx</code>（显示 ↗，点击打开链接/群/频道，不触发回调）。</div>' +
      '<div id="' + F("tgbKbPrev") + '" class="tgb-kb-prev"></div></div>'
    : "";
  const hookTip = n.type === "trigger.webhook"
    ? '<div class="tgb-field"><label>Webhook 触发地址</label>' +
      '<div style="display:flex;gap:6px;align-items:center">' +
      '<code id="' + F("tgbHookUrl") + '" style="flex:1;word-break:break-all;font-size:11px">' +
      tgbEsc((location.origin || "") + "/api/tgbot/hook/" + (d.id || "<bot_id>")) + "</code>" +
      '<button class="tgb-btn" id="' + F("tgbCopyHook") + '" title="复制完整地址" style="flex:none">' +
      '<i class="bi bi-clipboard"></i></button></div>' +
      '<div class="tgb-ins-desc" style="margin-top:6px">外部系统 POST 发送 JSON（如 <code>{"text":"消息内容","chat_id":"目标会话"}</code>）即可触发本节点；默认需登录会话或 API Token（Bearer / X-API-Token），也可在后台接口模块将该接口设为公开。</div>' +
      '<button class="tgb-btn" id="' + F("tgbHookTry") + '" style="margin-top:6px"><i class="bi bi-lightning-charge"></i> 模拟 Webhook 触发</button></div>'
    : "";
  const saveDbTip = n.type === "action.save_db"
    ? '<div class="tgb-field"><label>字段名自动匹配</label>' +
      '<div class="tgb-ins-desc" style="margin:0 0 6px">按目标表列名自动填值（支持 text / chat_id / first_name / username / message_id / 当前时间，以及「内容 / 聊天ID / 昵称 / 创建时间」等中文列名和 vars.名称），无需手填映射；「额外 / 覆盖字段」可补充或覆盖个别列。</div>' +
      '<div class="tgb-ins-desc" style="margin:0 0 6px">填写「消息模板」后，模板渲染结果会作为入库内容（content / 文本类列），留空则保存用户消息正文。</div>' +
      '<button class="tgb-btn" id="' + F("tgbDbPreview") + '"><i class="bi bi-table"></i> 查看自动匹配字段</button>' +
      '<div id="' + F("tgbDbPreviewOut") + '" style="margin-top:6px"></div></div>'
    : "";
  const saveTblTip = (n.type === "action.save_message" || n.type === "action.save_custom" || n.type === "action.save_db")
    ? '<div class="tgb-field"><label>自定义数据表（固定字段）</label>' +
      '<div class="tgb-ins-desc" style="margin:0 0 6px">在本 Bot 独立库创建自己的表（如 <code>wish_records</code>，字段 <code>content</code>、<code>uid</code>、<code>created_at</code> …），把「目标数据表 / 目标表名」选成它即可直接写入，不再只限 <code>tgbot_saved</code>。</div>' +
      '<div class="tgb-ins-desc" style="margin:0 0 6px">按字段名自动匹配取值：<code>content</code> / <code>text</code>（保存内容）、<code>tag</code>、<code>chat_id</code>、<code>first_name</code>、<code>username</code>、<code>created_at</code>（当前时间）、<code>bot_id</code>、<code>extra</code>，以及「附加字段」里的同名键（如 <code>uid</code>、<code>user</code>）。</div>' +
      '<button type="button" class="tgb-btn" id="' + F("tgbNewTable") + '"><i class="bi bi-plus-square"></i> 新建数据表</button></div>'
    : "";
  const saveSqlTip = (n.type === "action.save_message" || n.type === "action.save_custom" || n.type === "action.save_db")
    ? '<div class="tgb-field"><label>内置写入 SQL（只读）</label>' +
      '<div class="tgb-save-sql" data-save-sql="1">' +
      tgbNfSavedCardHtml(n, n.params || {}, { compact: true, active: TGB.nfActiveVar || "" }) + "</div></div>"
    : "";
  const setMenuTip = n.type === "action.setmenu"
    ? '<div class="tgb-field"><label>底部命令菜单（无需连线自动创建）</label>' +
      '<div class="tgb-ins-desc" style="margin:0 0 6px">每行一条：<code>/命令,说明,作用范围,是否管理员</code>（如 <code>/ban,封禁用户,仅群聊,是</code>；也兼容旧写法 <code>/命令 说明</code>；可按 <code>{{变量}}</code> 动态生成）。<b>作用范围</b>（所有聊天/仅私聊/仅群聊/仅群管理员）与<b>是否管理员</b>（是/否）会实际校验命令权限。<b>无需连线</b>：保存或启用 Bot 时会自动扫描本卡片创建菜单，模拟窗口左下也会自动生成蓝色「菜单」按钮直接点选测试；未连接 Telegram（无 Token）时本地菜单照常可用，配置 Token 后会自动同步为真实底部菜单。下方按钮可立即手动注册（setMyCommands）。</div>' +
      '<div class="tgb-ins-desc" style="margin:0 0 6px">「生效范围」对应 Telegram 命令菜单权限：<b>所有聊天</b>（默认）/ <b>仅私聊</b> / <b>仅群聊</b> / <b>仅群管理员</b>，客户端只会在对应会话显示对应命令；可添加多张「菜单设置」卡片分别设置不同范围的命令。</div>' +
      '<div id="' + F("tgbMenuAutoSt") + '" style="font-size:10.5px;margin:0 0 6px"></div>' +
      '<button class="tgb-btn" id="' + F("tgbMenuReg") + '"><i class="bi bi-list-task"></i> 立即注册到 Telegram</button>' +
      '<div id="' + F("tgbMenuRegOut") + '" style="margin-top:6px"></div></div>'
    : "";
  const cbTip = n.type === "trigger.callback" ? tgbCbGuideHtml() : "";
  const lotteryTip = n.type === "action.lottery"
    ? '<div class="tgb-field"><label>抽奖玩法与试抽</label>' +
      '<div id="' + F("tgbLotTip") + '" class="tgb-lot-tip"></div>' +
      '<button class="tgb-btn" id="' + F("tgbLotTry") + '" style="margin-top:6px"><i class="bi bi-dice-5"></i> 试抽一次</button>' +
      '<div id="' + F("tgbLotTryOut") + '" style="margin-top:6px"></div></div>'
    : "";
  return '<div class="tgb-node-form" data-scope="' + tgbEsc(scope) + '">' +
    '<div class="tgb-field"><label>节点标题</label><input data-node-label="1" value="' +
      tgbEsc(n.label || spec.name) + '"></div>' + fields + cbTip + kbPrev + hookTip + saveDbTip + saveSqlTip + saveTblTip + setMenuTip + lotteryTip +
    "</div>";
}

/* 节点表单里的功能按钮（Webhook 复制/模拟、数据库字段预览、菜单注册）按容器作用域绑定 */
function tgbBindFormExtras(root, n, scope) {
  if (!root) return;
  tgbBindCondFields(root);
  const F = function (id) { return root.querySelector("#" + tgbFid(id, scope)); };
  if (n.type === "trigger.callback") {
    tgbCbGuideBind(root);
    const cbEl = root.querySelector('textarea[data-k="callback"]');
    const modeEl = root.querySelector('select[data-k="mode"]');
    const syncGuide = function () { tgbCbGuideRefreshAll(); };
    if (cbEl) cbEl.addEventListener("input", syncGuide);
    if (modeEl) modeEl.addEventListener("change", syncGuide);
  }
  if (n.type === "trigger.webhook") {
    const copyBtn = F("tgbCopyHook");
    if (copyBtn) copyBtn.onclick = function () {
      const u = (F("tgbHookUrl") || {}).textContent || "";
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(u).then(function () { toast("已复制 Webhook 地址", "ok"); })
          .catch(function () { toast("复制失败，请手动选中地址复制", "err"); });
      } else { toast("请手动选中地址复制", "err"); }
    };
    const tryBtn = F("tgbHookTry");
    if (tryBtn) tryBtn.onclick = function () {
      const bottom = $("tgbBottom"); if (bottom) bottom.classList.remove("collapsed");
      TGB.bottomTab = "test";
      TGB.testMode = "webhook";
      TGB.testExtra = {};
      const textBox = $("tgbTestText");
      if (textBox && !(textBox.value || "").trim()) textBox.value = "Webhook 测试消息";
      if ($("tgbTestCmd")) $("tgbTestCmd").value = "";
      if ($("tgbTestBtn")) $("tgbTestBtn").value = "";
      tgbTest(true);
    };
  }
  if (n.type === "action.save_db") {
    const pv = F("tgbDbPreview");
    if (pv) pv.onclick = function () {
      const out = F("tgbDbPreviewOut");
      const connEl = root.querySelector('select[data-k="conn"]');
      const tblEl = root.querySelector('input[data-k="table"]');
      const ovEl = root.querySelector('textarea[data-k="override"]');
      const conn = (connEl && connEl.value) || "";
      const table = (tblEl && tblEl.value) || "tgbot_saved";
      const override = (ovEl && ovEl.value) || "";
      if (out) out.innerHTML = '<span style="color:#838e9c">正在读取目标表字段…</span>';
      const bid = TGB.currentId || (TGB.draft && TGB.draft.id) || "";
      tgbApi("/api/tgbot/db_columns?conn=" + encodeURIComponent(conn) +
             "&table=" + encodeURIComponent(table) +
             "&bot_id=" + encodeURIComponent(bid)).then(function (r) {
        if (!out) return;
        if (!r || !r.ok) {
          out.innerHTML = '<span style="color:#fb7185">' +
            tgbEsc(tgbErr(r && r.error, "读取目标表字段失败")) + "</span>";
          return;
        }
        const cols = r.columns || [];
        let html = '<div style="font-size:11px;color:#8bc6f5;margin-bottom:4px">示例匹配（' +
          tgbEsc(r.table || table) + "，共 " + cols.length + " 列）</div>";
        html += cols.map(function (c) {
          return '<div style="font-size:11px;line-height:1.6;color:#c7d0da;word-break:break-all">' +
            "<b>" + tgbEsc(c.name) + '</b> <span style="color:#667180">← ' + tgbEsc(c.source) + "</span>" +
            '<div style="color:#838e9c;font-size:10px">示例：' + tgbEsc(String(c.value).slice(0, 60)) + "</div></div>";
        }).join("");
        if (r.skipped && r.skipped.length) {
          html += '<div style="font-size:10px;color:#667180;margin-top:4px">跳过（自增/默认值/未匹配）：' +
            tgbEsc(r.skipped.join(", ")) + "</div>";
        }
        if (override.trim()) {
          html += '<div style="font-size:10px;color:#fbbf24;margin-top:4px">预览未计入「额外 / 覆盖字段」，实际执行时以覆盖值为准。</div>';
        }
        out.innerHTML = html;
      }).catch(function (e) {
        if (out) out.innerHTML = '<span style="color:#fb7185">' + tgbEsc(tgbErr(e, "读取失败")) + "</span>";
      });
    };
  }
  if (n.type === "action.save_custom" || n.type === "action.save_message" || n.type === "action.save_db") {
    const ntBtn = F("tgbNewTable");
    if (ntBtn) ntBtn.onclick = function () {
      tgbTableCreateModal(function (newTbl) {
        // 新建成功后自动把当前节点的目标表切换为这张新表
        const cur = tgbGraph().nodes.find(function (x) { return x.id === TGB.selectedId; });
        if (!cur) return;
        cur.params = cur.params || {};
        cur.params.table = newTbl;
        const peerRoot = root.id === "tgbNodeFloat" ? $("tgbInspector") : $("tgbNodeFloat");
        [root, peerRoot].forEach(function (r0) {
          if (!r0) return;
          const sel = r0.querySelector('select[data-k="table"]');
          const inp = r0.querySelector('input[data-k="table"]');
          const el = sel || inp;
          if (!el) return;
          if (sel) sel.innerHTML = tgbBotTableOptionsHtml(newTbl);
          el.value = newTbl;
        });
        tgbMarkDirty("table:" + cur.id);
        tgbRenderCanvas();
        tgbRefreshBotTableControls();
      });
    };
  }
  if (n.type === "action.setmenu") {
    const autoSt = F("tgbMenuAutoSt"), cmdEl0 = root.querySelector('textarea[data-k="commands"]');
    const updAuto = function () {
      if (!autoSt) return;
      const cs = tgbSimMenuCommands();
      const hasTok = !!(TGB.draft && TGB.draft.has_token);
      const light = document.documentElement.classList.contains("theme-light");
      const okC = light ? "#0f8a5f" : "#7ee0c0", infoC = light ? "#0b7fd4" : "#8bc6f5";
      autoSt.innerHTML = '<span style="color:' + okC + '"><i class="bi bi-check-circle"></i> 已自动生成菜单：' +
        cs.length + ' 条命令</span>' +
        '<span style="color:' + infoC + ';margin-left:6px">' +
        (hasTok ? "已连接 Token，保存/启用时自动注册到 Telegram" :
                  "未配置 Token，本地模拟菜单可用，连接后自动注册") + "</span>";
    };
    if (cmdEl0) cmdEl0.addEventListener("input", function () { setTimeout(updAuto, 0); });
    updAuto();
    const regBtn = F("tgbMenuReg");
    if (regBtn) regBtn.onclick = function () {
      const out = F("tgbMenuRegOut");
      const cmdEl = root.querySelector('textarea[data-k="commands"]');
      const scopeEl = root.querySelector('select[data-k="scope"]');
      const commands = (cmdEl && cmdEl.value) || "";
      const menuScope = (scopeEl && scopeEl.value) || "";
      if (!TGB.draft || !TGB.draft.id) {
        if (out) out.innerHTML = '<span style="color:#fbbf24">请先保存 Bot，保存后会自动创建菜单。</span>';
        return;
      }
      if (!TGB.draft.has_token) {
        if (out) out.innerHTML = '<span style="color:#fbbf24">尚未配置有效 Bot Token，本地模拟菜单已自动生成（' +
          tgbSimMenuCommands().length + ' 条）；在顶部齿轮「Bot 连接设置」填入 Token 后会自动注册到 Telegram。</span>';
        return;
      }
      if (out) out.innerHTML = '<span style="color:#8bc6f5">正在注册到 Telegram…</span>';
      (TGB.dirty ? tgbSave() : Promise.resolve(TGB.draft)).then(function (saved) {
        if (!saved || !saved.id) throw new Error("请先保存 Bot 配置后再注册菜单");
        return tgbApi("/api/tgbot/bots/" + encodeURIComponent(saved.id) + "/menu",
                      { commands: commands, scope: menuScope }, "POST");
      }).then(function (r) {
        if (!out) return;
        if (!r || !r.ok) {
          out.innerHTML = '<span style="color:#fb7185">' + tgbEsc(tgbErr(r && r.error, "注册菜单失败")) + "</span>";
          return;
        }
        const cs = r.commands || [];
        out.innerHTML = '<span style="color:#7ee0c0">已注册 ' + cs.length + ' 条命令到 Telegram 底部菜单</span>' +
          '<div style="font-size:10.5px;color:#8bc6f5;margin-top:3px">' +
          tgbEsc(cs.map(function (c) { return "/" + c.command; }).join("、")) + "</div>";
        tgbSimRender();
        if (TGB.currentId) tgbLoadLogs(TGB.currentId);
      }).catch(function (e) {
        if (out) out.innerHTML = '<span style="color:#fb7185">' + tgbEsc(tgbErr(e, "注册菜单失败")) + "</span>";
      });
    };
  }
  if (n.type === "action.lottery") {
    const tip = F("tgbLotTip"), tryBtn = F("tgbLotTry");
    const getP = function () {
      const p = {};
      root.querySelectorAll("[data-k]").forEach(function (el) { p[el.dataset.k] = el.value; });
      return p;
    };
    const refreshTip = function () {
      if (!tip) return;
      const p = getP();
      const camp = p.flow === "发起抽奖";
      const mode = p.mode || "随机抽取";
      const sv = String(p.save_as || "lottery").replace(/[^A-Za-z0-9_.]/g, "") || "lottery";
      let desc;
      if (camp) {
        desc = '<div class="tgb-lot-tip-hd"><i class="bi bi-megaphone"></i> 发起抽奖 · 完整闭环</div>' +
          '<div class="tgb-lot-tip-desc"><b>参与：</b>' +
          (TGB_LOTTERY_JOIN_TIPS[p.join_mode] || "") + "</div>" +
          '<div class="tgb-lot-tip-desc"><b>开奖：</b>' +
          (TGB_LOTTERY_TRIGGER_TIPS[p.draw_trigger] || "") + "</div>" +
          '<div class="tgb-lot-tip-desc"><b>算法：</b>从报名者名单中抽取中奖用户（「随机数字」仅限即时开奖，发起抽奖自动使用名单抽取）</div>' +
          '<div class="tgb-lot-tip-vars">活动开始时发送公告卡片（含参与/开奖按钮）；后续报名、定时/满人数开奖均由本卡片自动接管，无需额外连线。可用 <code>{{vars.' +
          tgbEsc(sv) + '.id}}</code> 读取活动 ID，开奖结果写入 <code>{{vars.' + tgbEsc(sv) +
          '.winner}}</code> 等变量。右侧「实时效果」与模拟窗口可直接点按钮测试报名/开奖。</div>';
      } else {
        desc = '<div class="tgb-lot-tip-desc">' + (TGB_LOTTERY_TIPS[mode] || "") + "</div>" +
          '<div class="tgb-lot-tip-vars">下游读取：<code>{{vars.' + tgbEsc(sv) +
          '}}</code>（中奖名单）、<code>{{vars.' + tgbEsc(sv) + '.winner}}</code>（第一位）' +
          '、<code>{{vars.' + tgbEsc(sv) + '.count}}</code>（人数）</div>';
      }
      tip.innerHTML = desc;
      if (tryBtn) tryBtn.style.display = camp ? "none" : "";
    };
    root.querySelectorAll("[data-k]").forEach(function (el) {
      if (el.tagName === "SELECT") el.addEventListener("change", function () { setTimeout(refreshTip, 0); });
      else el.addEventListener("input", function () { setTimeout(refreshTip, 0); });
    });
    refreshTip();
    if (tryBtn) tryBtn.onclick = function () {
      const out = F("tgbLotTryOut");
      const p = getP();
      const r = tgbLotteryDraw(p, 0);
      if (!out) return;
      if (!r.ok) {
        out.innerHTML = '<span style="color:#fbbf24">⚠️ ' +
          (r.mode === "随机数字" ? "数字范围无效" : "参与者名单为空") + "</span>";
        return;
      }
      const isNum = r.mode === "随机数字";
      out.innerHTML = '<div class="tgb-lot-try-res"><span>' + (isNum ? "🔢 试抽号码：" : "🏆 试抽结果：") + "</span>" +
        r.winners.map(function (w) { return "<b>" + tgbEsc(w) + "</b>"; }).join("、") + "</div>";
    };
  }
}

function tgbEdgeDataParse(raw) {
  const out = {};
  const s = String(raw || "").trim();
  if (!s) return out;
  if (s.charAt(0) === "{") {
    try {
      const o = JSON.parse(s);
      if (o && typeof o === "object" && !Array.isArray(o)) {
        Object.keys(o).forEach(function (k) { out[String(k).trim()] = String(o[k]); });
        return out;
      }
    } catch (_) {}
  }
  s.replace(/\r\n/g, "\n").split("\n").forEach(function (line) {
    line = line.trim();
    if (!line || line.charAt(0) === "#" || line.indexOf("//") === 0) return;
    const eq = line.indexOf("="), col = line.indexOf(":");
    const idx = eq >= 0 ? eq : col;
    if (idx <= 0) return;
    const k = line.slice(0, idx).trim();
    if (k) out[k] = line.slice(idx + 1).trim();
  });
  return out;
}
function tgbEdgeDataHintRefresh() {
  const ta = $("tgbEdgeData"), hint = $("tgbEdgeDataHint");
  if (!ta || !hint) return;
  const d = tgbEdgeDataParse(ta.value);
  const keys = Object.keys(d);
  const bad = !!String(ta.value || "").trim() && !keys.length;
  hint.className = "tgb-ed-hint" + (bad ? " warn" : "");
  hint.innerHTML = bad
    ? '<i class="bi bi-exclamation-triangle"></i> 未识别到键值对，请按「键=值」每行一条填写'
    : (keys.length ? '<i class="bi bi-check-circle"></i> 已设置 ' + keys.length + ' 项：' +
        keys.map(function (k) { return '<code>' + tgbEsc(k) + '</code>'; }).join("、")
      : '<i class="bi bi-info-circle"></i> 未设置自定义数据（可选）');
}
function tgbRenderInspector() {
  const box = $("tgbInspector");
  if (!box) return;
  const d = TGB.draft || { graph: { nodes: [] } };
  const n = (tgbGraph().nodes || []).find(function (x) { return x.id === TGB.selectedId; });
  const selEdge = (tgbGraph().edges || []).find(function (x) { return x.id === TGB.selectedEdge; });
  if (!n && selEdge) {
    const gn = tgbGraph().nodes || [];
    const from = gn.find(function (x) { return x.id === selEdge.from; });
    const to = gn.find(function (x) { return x.id === selEdge.to; });
    const brLab = tgbBranchLabels(from && from.type);
    const bt = selEdge.branch === "yes" ? "（" + brLab.yes + "）" :
      selEdge.branch === "no" ? "（" + brLab.no + "）" : "";
    box.innerHTML = '<div class="tgb-ins-hd" style="color:#ffd166"><i class="bi bi-link-45deg"></i> 连线属性</div>' +
      '<div class="tgb-ins-desc">连接：' + tgbEsc(from ? (from.label || from.type) : selEdge.from) + bt +
      " → " + tgbEsc(to ? (to.label || to.type) : selEdge.to) + "</div>" +
      '<div class="tgb-field"><label for="tgbEdgeData"><i class="bi bi-braces"></i> 连线自定义数据（只传给下游卡片）</label>' +
      '<textarea id="tgbEdgeData" class="tgb-edge-data" spellcheck="false"' +
      ' placeholder="每行一条 键=值，例如：&#10;tag=VIP&#10;source={{command}}">' +
      tgbEsc(selEdge.data || "") + '</textarea>' +
      '<div class="tgb-ed-hint" id="tgbEdgeDataHint"></div>' +
      '<div class="tgb-ins-desc" style="margin:6px 0 0">下游卡片在文本、条件、按钮等输入框里用 <code>{{vars.键名}}</code> 读取；' +
      '值中支持 <code>{{变量}}</code> 动态取值。不同分支可设置不同的值、互不干扰（也支持 JSON 对象格式）。</div></div>' +
      '<div class="tgb-ins-desc">也可将鼠标移到连线上，点击中部的红色 × 直接删除。</div>' +
      '<button class="tgb-btn danger" id="tgbDelEdge" style="margin-top:6px"><i class="bi bi-trash"></i> 删除该连线</button>';
    tgbEdgeDataHintRefresh();
    return;
  }
  if (!n) {
    box.innerHTML = '<div class="tgb-ins-hd"><i class="bi bi-diagram-3"></i> 节点属性</div>' +
      '<div class="tgb-ins-desc">点击画布节点编辑参数；从左侧拖入节点、从右侧圆点拖到左侧圆点即可连线；选中后按 Delete 删除。</div>' +
      '<div class="tgb-help-card"><b>当前流程</b><br>' +
      tgbGraph().nodes.length + " 个节点 · " + tgbGraph().edges.length + " 条连线<br><br>" +
      "<b>可用模板变量</b><br>" + (TGB.meta.variables || []).map(function (v) {
        const desc = TGB_VAR_DESC[v] || "模板变量";
        return '<div class="tgb-var-row"><span class="tgb-var" title="' + tgbEsc(desc) + '">{{' +
          tgbEsc(v) + "}}</span>" + '<span class="tgb-var-desc">' + tgbEsc(desc) + "</span></div>";
      }).join("") +       "<br><b>小贴士</b><br>在消息内容等输入框输入 <code>{{</code> 会自动弹出模板变量提示，可按关键字筛选、↑↓ 选择、Enter 插入；" +
      "直接点击已有的 <code>{{变量}}</code> 可弹出全部变量一键切换，右侧「实时效果」同步更新；" +
      "条件节点有「是 / 否」两个输出端口；" +
      "AI 节点未填 API Key 时会直接把提示词作为回复，方便先跑通流程。" +
      "<br><br>Webhook 端点：<code>/api/tgbot/hook/" + tgbEsc(d.id || "<bot_id>") + "</code>" +
      "</div>";
    return;
  }
  const spec = tgbNodeSpec(n.type);
  box.innerHTML = '<div class="tgb-ins-hd" style="color:' + tgbEsc(spec.color) + '">' +
    '<i class="bi ' + tgbEsc(spec.icon) + '"></i><span class="tgb-ins-title">' + tgbEsc(spec.name) + "</span>" +
    '<button class="tgb-ins-expand" id="tgbExpandEdit" title="在可拖动的大悬浮框中编辑节点参数">' +
    '<i class="bi bi-arrows-fullscreen"></i> 放大编辑</button></div>' +
    '<div class="tgb-ins-desc">' + tgbEsc(spec.desc) + "</div>" +
    tgbNodeFormHtml(n, "side") +
    '<button class="tgb-btn danger" id="tgbDelNode" style="margin-top:6px"><i class="bi bi-trash"></i> 删除该节点</button>';
  tgbMsgEditorApplyMode(box);
  tgbCodeEditorInit(box);
  tgbKbPreviewRefresh();
  tgbBindFormExtras(box, n, "side");
  tgbSaveSqlRefresh();
  tgbFloatSyncOnRender();
}

/* ---------------- 属性面板 {{ 模板变量关键字自动提示 ---------------- */
function tgbVarPopup() {
  let p = $("tgbVarPopup");
  if (!p) {
    p = document.createElement("div");
    p.id = "tgbVarPopup";
    p.className = "tgb-var-pop";
    p.style.display = "none";
    (document.body || document.documentElement).appendChild(p);
  }
  return p;
}
function tgbVarHintClose() {
  const p = $("tgbVarPopup");
  if (p) p.style.display = "none";
  TGB.varHint = null;
}
/* 当前 Bot 自定义变量候选项（来源：变量管理 {{vars.名称}}），与内置模板变量合并成提示列表 */
function tgbVarHintItems() {
  const base = (TGB.meta && TGB.meta.variables) || [];
  const out = [];
  base.forEach(function (v) {
    if (v === "vars.<名称>") return;
    out.push({ v: v, desc: TGB_VAR_DESC[v] || "模板变量", custom: false, note: "" });
  });
  const custom = TGB.customVars || [];
  custom.forEach(function (r) {
    if (!r || !r.name) return;
    const info = tgbVarTypeInfo(r.value);
    const desc = "自定义变量" + (info && info.short ? " · " + info.short : "");
    out.push({
      v: "vars." + r.name, desc: desc, note: r.note || "", custom: true,
      val: String(r.value === undefined || r.value === null ? "" : r.value),
    });
  });
  if (!custom.length) {
    out.push({ v: "vars.<名称>", desc: "自定义变量（可在底部「变量管理」新增）", custom: false, note: "" });
  }
  return out;
}
/* 弹窗开着时，自定义变量异步加载 / 变量管理修改后实时刷新候选项 */
function tgbVarHintRefreshOpen() {
  const h = TGB.varHint;
  if (!h || !h.el) return;
  if (h.mode === "replace") tgbVarHintShowVar(h.el, { start: h.start, end: h.end, name: h.curVar, token: "" });
  else tgbVarHintCheck(h.el);
}
function tgbVarPopupRender(h) {
  const p = tgbVarPopup();
  const isReplace = h.mode === "replace";
  const isVarsKw = h.kw && String(h.kw).indexOf("vars.") === 0;
  const title = isReplace
    ? "模板变量 · 点击切换（当前「" + (h.curVar || "") + "」）"
    : (isVarsKw ? "自定义变量" : "模板变量") + (h.kw ? " · 匹配「" + tgbEsc(h.kwRaw || h.kw) + "」" : "");
  const tip = isReplace ? "↑↓ 选择 · Enter / 单击 替换 · Esc 关闭" : "↑↓ 选择 · Enter 插入 · Esc 关闭";
  p.innerHTML = '<div class="tgb-var-pop-hd"><i class="bi bi-braces"></i> ' + title +
    '<span class="tip">' + tip + '</span></div>' +
    '<div class="tgb-var-pop-list">' + h.items.map(function (it, i) {
      const cur = isReplace && it.v === h.curVar;
      return '<div class="tgb-var-pop-item' + (i === h.active ? " active" : "") + (cur ? " is-cur" : "") +
        (it.custom ? " is-custom" : "") + '" data-i="' + i + '"' +
        (it.val !== undefined ? ' title="值：' + tgbEsc(it.val.length > 160 ? it.val.slice(0, 160) + "…" : it.val) + '"' : "") + '>' +
        '<span class="v">{{' + tgbEsc(it.v) + "}}</span>" +
        '<span class="desc">' + (cur ? "当前 · " : "") + tgbEsc(it.desc) + "</span></div>";
    }).join("") + "</div>";
  const r = h.el.getBoundingClientRect();
  p.style.display = "block";
  const popH = p.offsetHeight || 180;
  const left = Math.max(8, Math.min(r.left, window.innerWidth - 300));
  const top = (r.bottom + popH + 6 > window.innerHeight && r.top - popH - 6 > 0)
    ? (r.top - popH - 6) : (r.bottom + 4);
  p.style.left = left + "px";
  p.style.top = top + "px";
  p.style.minWidth = Math.min(Math.max(r.width, 220), 340) + "px";
  tgbVarPopupScrollActive();
}
/* 让高亮项始终落在列表可视区内（↑↓ 导航或当前变量置顶时） */
function tgbVarPopupScrollActive() {
  const p = $("tgbVarPopup");
  if (!p || p.style.display === "none") return;
  const list = p.querySelector(".tgb-var-pop-list");
  const act = list && list.querySelector(".tgb-var-pop-item.active");
  if (!list || !act) return;
  const top = act.offsetTop, bot = top + act.offsetHeight;
  if (top < list.scrollTop) list.scrollTop = Math.max(0, top - 3);
  else if (bot > list.scrollTop + list.clientHeight) list.scrollTop = bot - list.clientHeight + 3;
}
/* 找到光标所在或紧邻其后的完整 {{变量}}，用于点击切换 */
function tgbVarTokenAt(el, pos) {
  const s = String(el.value || "");
  const re = /\{\{\s*([\w.]+)\s*\}\}/g;
  let m;
  while ((m = re.exec(s)) !== null) {
    if (pos > m.index && pos <= re.lastIndex) {
      return { start: m.index, end: re.lastIndex, name: m[1], token: m[0] };
    }
    if (pos === m.index - 1 || (pos === m.index && m.index === 0)) {
      return { start: m.index, end: re.lastIndex, name: m[1], token: m[0] };
    }
  }
  return null;
}
/* 点击已有 {{变量}}：当前变量置顶第一条供切换，并高亮实时效果中对应示例值 */
function tgbVarHintShowVar(el, tok) {
  const all = tgbVarHintItems();
  const cur = all.filter(function (x) { return x.v === tok.name; })[0] ||
    { v: tok.name, desc: TGB_VAR_DESC[tok.name] || "自定义变量", custom: tok.name.indexOf("vars.") === 0, note: "" };
  const items = [cur].concat(all.filter(function (x) { return x.v !== tok.name; }));
  TGB.varHint = {
    el: el, start: tok.start, end: tok.end, mode: "replace",
    curVar: tok.name, kw: "", items: items, active: 0
  };
  tgbNfActiveVarSet(tok.name);
  tgbVarPopupRender(TGB.varHint);
}
/* 数据库查询节点：模板编辑器的专属变量提示（{{row.列名}} 等按实际 SQL 解析） */
const TGB_DBQ_TABLE_COLS = {
  "tgbot_saved": ["id", "kind", "tag", "chat_id", "first_name", "username", "content", "extra", "target", "created_at"],
  "tgbot_logs": ["id", "direction", "chat_id", "text", "detail", "chat_type", "chat_title", "user_id", "user_name", "username", "media_type", "file_name", "message_id", "created_at"],
  "tgbot_users": ["id", "user_id", "first_name", "username", "chat_id", "chat_type", "msg_count", "last_action", "last_text", "first_seen", "last_seen"],
};
function tgbSqlSelectCols(sql) {
  const s = String(sql || "").replace(/--[^\n]*|\/\*[\s\S]*?\*\//g, " ");
  const m = s.match(/\bselect\b([\s\S]*?)\bfrom\b/i);
  const cols = [];
  const push = function (c) {
    if (c && c.length <= 40 && cols.indexOf(c) < 0) cols.push(c);
  };
  if (m) {
    let depth = 0, cur = "", parts = [];
    for (let i = 0; i < m[1].length; i++) {
      const ch = m[1][i];
      if (ch === "(") depth++;
      else if (ch === ")") depth = Math.max(0, depth - 1);
      if (ch === "," && depth === 0) { parts.push(cur); cur = ""; continue; }
      cur += ch;
    }
    parts.push(cur);
    parts.forEach(function (p) {
      p = p.trim().replace(/,+$/, "");
      if (!p || p === "*") return;
      const mm = p.match(/\bAS\s+["'`]?([\w]+)["'`]?\s*$/i) || p.match(/["'`]?([\w]+)["'`]?\s*$/);
      if (mm) push(mm[1]);
    });
  }
  if (!cols.length) {
    // SELECT * 或解析失败：从 FROM 表名给内置表真实列名兜底
    const tm = s.match(/\bfrom\s+["'`]?([\w]+)["'`]?/i);
    const known = tm && TGB_DBQ_TABLE_COLS[tm[1].toLowerCase()];
    if (known) known.forEach(push);
  }
  return cols.slice(0, 12);
}
function tgbDbqVarItems(el) {
  if (!el || !el.dataset || typeof el.dataset.k !== "string") return null;
  const k = el.dataset.k;
  if (k !== "template" && k.indexOf("template_") !== 0) return null;
  const nid = TGB.floatNodeId || TGB.selectedId;
  const n = tgbGraph().nodes.find(function (x) { return x.id === nid; });
  if (!n || n.type !== "action.db_query") return null;
  const cols = tgbSqlSelectCols((n.params || {}).sql);
  const out = [
    { v: "count", desc: "查询返回行数", custom: false, note: "" },
    { v: "columns", desc: "列名（| 分隔）", custom: false, note: "" },
    { v: "header", desc: "表头行", custom: false, note: "" },
    { v: "list", desc: "整块列表（每行一条）", custom: false, note: "" },
    { v: "#rows", desc: "逐行块开始，块尾配 {{/rows}}", custom: false, note: "" },
    { v: "i", desc: "行号（{{#rows}} 块内）", custom: false, note: "" },
  ];
  if (cols.length) {
    cols.forEach(function (c) {
      out.push({ v: "row." + c, desc: "本行「" + c + "」列的值", custom: false, note: "" });
    });
  } else {
    out.push({ v: "row.<列名>", desc: "本行某列的值（列名以实际查询为准）", custom: false, note: "" });
  }
  return out;
}
function tgbVarHintCheck(el) {
  if (!el || (el.tagName !== "TEXTAREA" && el.tagName !== "INPUT")) { tgbVarHintClose(); return; }
  if (el.dataset.k == null && el.dataset.nodeLabel == null) { tgbVarHintClose(); return; }
  const pos = typeof el.selectionStart === "number" ? el.selectionStart : -1;
  if (pos < 0) { tgbVarHintClose(); return; }
  const before = el.value.slice(0, pos);
  const m = before.match(/\{\{([^{}\n]*)$/);
  if (!m) { tgbVarHintClose(); return; }
  const kw = (m[1] || "").trim().toLowerCase();
  const pool = tgbDbqVarItems(el) || [];
  const items = tgbVarHintItems().concat(pool).filter(function (it) {
    if (!kw) return true;
    return (it.v + " " + it.desc + " " + (it.note || "")).toLowerCase().indexOf(kw) >= 0;
  });
  if (!items.length) { tgbVarHintClose(); return; }
  TGB.varHint = {
    el: el, start: pos - m[0].length, end: pos, mode: "insert",
    kw: kw, kwRaw: m[1], items: items, active: 0
  };
  tgbVarPopupRender(TGB.varHint);
}
function tgbVarHintAccept(idx) {
  const h = TGB.varHint;
  const item = h && h.items[idx];
  if (!item) return;
  const el = h.el, v = item.v;
  const pos = h.mode === "replace" ? h.end
    : (typeof el.selectionStart === "number" ? el.selectionStart : el.value.length);
  const ins = "{{" + v + "}}";
  el.value = el.value.slice(0, h.start) + ins + el.value.slice(pos);
  const caret = h.start + ins.length;
  try { el.setSelectionRange(caret, caret); } catch (_) {}
  tgbVarHintClose();
  el.focus();
  el.dispatchEvent(new Event("input", { bubbles: true }));
  el.dispatchEvent(new Event("change", { bubbles: true }));
  if (h.mode === "replace") tgbNfActiveVarSet(v);
}

/* ---------------- 数据库查询：SQL 关键字提示（弹层只存在于节点编辑悬浮框内） ---------------- */
const TGB_SQL_KWS = [
  { w: "SELECT", d: "查询列" }, { w: "FROM", d: "数据表" }, { w: "WHERE", d: "过滤条件" },
  { w: "GROUP BY", d: "分组统计" }, { w: "ORDER BY", d: "排序" }, { w: "LIMIT", d: "限制行数" },
  { w: "HAVING", d: "分组后过滤" }, { w: "AS", d: "起别名" }, { w: "DISTINCT", d: "去重" },
  { w: "AND", d: "并且" }, { w: "OR", d: "或者" }, { w: "NOT", d: "取反" },
  { w: "LIKE", d: "模糊匹配 % _" }, { w: "IN", d: "在列表中" }, { w: "BETWEEN", d: "区间判断" },
  { w: "IS NULL", d: "为空判断" }, { w: "IS NOT NULL", d: "非空判断" },
  { w: "JOIN", d: "连接查询" }, { w: "LEFT JOIN", d: "左连接" }, { w: "INNER JOIN", d: "内连接" },
  { w: "ON", d: "连接条件" }, { w: "UNION", d: "合并结果去重" }, { w: "UNION ALL", d: "合并不去重" },
  { w: "WITH", d: "CTE 公共表表达式" }, { w: "CASE WHEN", d: "条件表达式" }, { w: "EXISTS", d: "存在判断" },
  { w: "DESC", d: "降序" }, { w: "ASC", d: "升序" }, { w: "PRAGMA", d: "表结构 / 设置" },
];
const TGB_SQL_FNS = [
  { w: "COUNT(…)", ins: "COUNT()", back: 1, d: "计数" },
  { w: "SUM(…)", ins: "SUM()", back: 1, d: "求和" },
  { w: "AVG(…)", ins: "AVG()", back: 1, d: "平均" },
  { w: "MIN(…)", ins: "MIN()", back: 1, d: "最小值" },
  { w: "MAX(…)", ins: "MAX()", back: 1, d: "最大值" },
  { w: "LENGTH(…)", ins: "LENGTH()", back: 1, d: "字符串长度" },
  { w: "UPPER(…)", ins: "UPPER()", back: 1, d: "转大写" },
  { w: "LOWER(…)", ins: "LOWER()", back: 1, d: "转小写" },
  { w: "SUBSTR(…)", ins: "SUBSTR()", back: 1, d: "截取子串" },
  { w: "REPLACE(…)", ins: "REPLACE()", back: 1, d: "替换" },
  { w: "COALESCE(…)", ins: "COALESCE()", back: 1, d: "取第一个非空" },
  { w: "IFNULL(…)", ins: "IFNULL()", back: 1, d: "空值默认" },
  { w: "ROUND(…)", ins: "ROUND()", back: 1, d: "四舍五入" },
  { w: "ABS(…)", ins: "ABS()", back: 1, d: "绝对值" },
  { w: "DATE(…)", ins: "DATE()", back: 1, d: "日期部分" },
  { w: "STRFTIME(…)", ins: "STRFTIME()", back: 1, d: "时间格式化" },
];
/* Bot 独立 sqlite 库内置表（只读查询常用） */
const TGB_SQL_TABLES = [
  { w: "tgbot_saved", d: "收藏 / 心愿 / 自定义保存" },
  { w: "tgbot_logs", d: "运行日志" },
  { w: "tgbot_users", d: "用户" },
  { w: "tgbot_admins", d: "管理员" },
  { w: "tgbot_bot_chats", d: "群 / 会话" },
  { w: "tgbot_blocks", d: "黑名单" },
  { w: "tgbot_input_pending", d: "等待输入会话" },
  { w: "tgbot_lottery_sessions", d: "抽奖活动" },
  { w: "tgbot_lottery_setup", d: "抽奖配置" },
];
function tgbSqlHintItems() {
  return TGB_SQL_KWS.concat(TGB_SQL_FNS).concat(TGB_SQL_TABLES);
}
function tgbSqlHintPop() {
  const root = $("tgbNodeFloat");
  if (!root) return null;
  let p = root.querySelector("#tgbSqlKwPop");
  if (!p) {
    p = document.createElement("div");
    p.id = "tgbSqlKwPop";
    p.className = "tgb-sql-kw";
    p.style.display = "none";
    root.appendChild(p);
    p.addEventListener("mousedown", function (e) { e.preventDefault(); });
    p.addEventListener("click", function (e) {
      const it = e.target.closest && e.target.closest(".tgb-sql-kw-item");
      if (it) tgbSqlHintAccept(Number(it.dataset.i));
    });
  }
  return p;
}
function tgbSqlHintHide() {
  TGB.sqlHint = null;
  const p = $("tgbNodeFloat") && $("tgbNodeFloat").querySelector("#tgbSqlKwPop");
  if (p) p.style.display = "none";
}
/* 光标在 textarea 里的坐标（镜像测量），返回相对悬浮框的位置 */
function tgbSqlCaretXY(ta) {
  const cs = getComputedStyle(ta);
  const div = document.createElement("div");
  const props = ["fontFamily", "fontSize", "fontWeight", "lineHeight", "letterSpacing",
    "paddingTop", "paddingLeft", "paddingRight", "paddingBottom",
    "borderTopWidth", "borderLeftWidth", "boxSizing", "width"];
  props.forEach(function (k) { div.style[k] = cs[k]; });
  div.style.position = "absolute";
  div.style.visibility = "hidden";
  div.style.left = "-9999px";
  div.style.top = "0";
  div.style.whiteSpace = "pre-wrap";
  div.style.overflowWrap = "break-word";
  div.textContent = ta.value.substring(0, ta.selectionStart || 0);
  const span = document.createElement("span");
  span.textContent = "\u200b";
  div.appendChild(span);
  document.body.appendChild(div);
  const out = { x: span.offsetLeft, y: span.offsetTop, lh: parseFloat(cs.lineHeight) || (parseFloat(cs.fontSize) * 1.4) };
  document.body.removeChild(div);
  return out;
}
/* 光标前的英文单词（SQL 提示匹配用）；光标在 {{ 模板变量里时返回 null（交给变量提示） */
function tgbSqlWordAt(ta) {
  const pos = typeof ta.selectionStart === "number" ? ta.selectionStart : -1;
  if (pos < 0) return null;
  const before = ta.value.slice(0, pos);
  if (/\{\{[^{}\n]*$/.test(before)) return null;   // 正在写 {{变量}}，不抢提示
  const m = before.match(/[A-Za-z_][A-Za-z0-9_]*$/);
  if (!m) return null;
  return { start: pos - m[0].length, end: pos, word: m[0] };
}
function tgbSqlHintCheck(el) {
  if (!el || el.tagName !== "TEXTAREA" || el.dataset.k !== "sql") { tgbSqlHintHide(); return; }
  if (!el.closest || !el.closest("#tgbNodeFloat")) { tgbSqlHintHide(); return; }
  if (TGB.sqlHint && TGB.sqlHint.el && !TGB.sqlHint.el.isConnected) tgbSqlHintHide();
  const tok = tgbSqlWordAt(el);
  if (!tok) { tgbSqlHintHide(); return; }
  // 刚接受过补全且光标没动：不再弹出（避免输入 GROUP BY 后又对 "BY" 重新提示）
  if (TGB.sqlHint && TGB.sqlHint.el === el && TGB.sqlHint.pos === tok.end &&
      TGB.sqlHint.word === tok.word) return;   // 光标与词未变，保留现有弹层（含导航高亮）
  if (TGB._sqlHintDone && TGB._sqlHintDone.el === el && TGB._sqlHintDone.pos === tok.end) {
    tgbSqlHintHide(); return;
  }
  const lw = tok.word.toLowerCase();
  const items = tgbSqlHintItems().filter(function (it) {
    const first = String(it.w).split(" ")[0].replace("(…)", "").toLowerCase();
    return first.indexOf(lw) === 0 || String(it.w).replace("(…)", "").toLowerCase().indexOf(lw) === 0;
  });
  // 唯一候选且词已完整（输入的就是它本身）→ 不弹
  if (!items.length ||
      (items.length === 1 && items[0].w.toLowerCase() === lw)) { tgbSqlHintHide(); return; }
  if (items.length > 12) items.length = 12;
  TGB.sqlHint = { el: el, start: tok.start, end: tok.end, pos: tok.end, word: tok.word, items: items, active: 0 };
  tgbSqlHintRender(TGB.sqlHint);
}
function tgbSqlHintRender(h) {
  const p = tgbSqlHintPop();
  if (!p) return;
  p.innerHTML = '<div class="tgb-sql-kw-hd"><i class="bi bi-database"></i> SQL 关键字 · 匹配「' +
    tgbEsc(h.word) + '」<span class="tip">↑↓ 选择 · Enter / Tab 补全 · Esc 关闭</span></div>' +
    h.items.map(function (it, i) {
      return '<div class="tgb-sql-kw-item' + (i === h.active ? " active" : "") + '" data-i="' + i + '">' +
        '<span class="w">' + tgbEsc(it.w) + "</span>" +
        '<span class="d">' + tgbEsc(it.d) + "</span></div>";
    }).join("");
  p.style.display = "block";
  const ta = h.el;
  const c = tgbSqlCaretXY(ta);
  let left = ta.offsetLeft + c.x - ta.scrollLeft;
  let top = ta.offsetTop + c.y + c.lh - ta.scrollTop + 4;
  const maxL = ta.offsetLeft + ta.offsetWidth - p.offsetWidth - 6;
  if (left > maxL) left = Math.max(ta.offsetLeft, maxL);
  const maxT = ta.offsetLeft + ta.offsetHeight;   // 悬浮框底部留白
  const bottomRoom = ta.offsetTop + ta.offsetHeight - top;
  if (bottomRoom < Math.min(p.offsetHeight + 8, 90) && ta.offsetTop < top) {
    top = ta.offsetTop + c.y - ta.scrollTop - p.offsetHeight - 4;   // 放不下 → 翻到光标上方
  }
  p.style.left = Math.max(ta.offsetLeft, left) + "px";
  p.style.top = Math.max(0, top) + "px";
}
function tgbSqlHintAccept(idx) {
  const h = TGB.sqlHint;
  const item = h && h.items[idx];
  if (!item || !h.el || !h.el.isConnected) { tgbSqlHintHide(); return; }
  const el = h.el;
  const ins = item.ins || item.w;
  el.value = el.value.slice(0, h.start) + ins + el.value.slice(h.end);
  const caret = h.start + ins.length - (item.back || 0);
  try { el.setSelectionRange(caret, caret); } catch (_) {}
  TGB._sqlHintDone = { el: el, pos: caret };
  tgbSqlHintHide();
  el.focus();
  el.dispatchEvent(new Event("input", { bubbles: true }));
}

/* ---------------- 画布交互绑定 ---------------- */
function tgbCSearchReset() {
  TGB.cSearchOpen = false;
  TGB.cSearchKeyword = "";
  TGB.cSearchResults = [];
  TGB.cSearchIds = [];
  TGB.cSearchIdx = -1;
  const box = $("tgbCSearch"); if (box) box.style.display = "none";
  const btn = $("tgbCanvasSearch"); if (btn) btn.classList.remove("active");
  const inp = $("tgbCSearchInput"); if (inp) inp.value = "";
  const list = $("tgbCSearchList"); if (list) list.innerHTML = "";
  const cnt = $("tgbCSearchCount"); if (cnt) cnt.textContent = "";
}
function tgbCSearchToggle(force) {
  const box = $("tgbCSearch");
  if (!box) return;
  const open = force === undefined ? !TGB.cSearchOpen : !!force;
  TGB.cSearchOpen = open;
  box.style.display = open ? "" : "none";
  const btn = $("tgbCanvasSearch");
  if (btn) btn.classList.toggle("active", open);
  const inp = $("tgbCSearchInput");
  if (open) {
    if (inp) { inp.focus(); inp.select(); }
    tgbCSearchRun();
  } else {
    if (inp) inp.value = "";
    TGB.cSearchKeyword = ""; TGB.cSearchResults = []; TGB.cSearchIds = []; TGB.cSearchIdx = -1;
    const nbox = $("tgbNodes");
    if (nbox) {
      Array.prototype.forEach.call(nbox.querySelectorAll(".tgb-node.srch-hit"), function (el) {
        el.classList.remove("srch-hit");
      });
    }
    tgbCSearchPaint();
  }
}
function tgbCSearchMatch(n, kw) {
  const spec = tgbNodeSpec(n.type);
  const p = n.params || {};
  let snippet = "";
  const check = function (labelTxt, raw) {
    const s = raw === null || raw === undefined ? "" :
      (typeof raw === "object" ? JSON.stringify(raw) : String(raw));
    if (!s) return false;
    const pos = s.toLowerCase().indexOf(kw);
    if (pos < 0) return false;
    if (!snippet) {
      const st = Math.max(0, pos - 18);
      const en = pos + kw.length + 42;
      const sub = s.slice(st, Math.min(s.length, en)).replace(/\s+/g, " ");
      snippet = labelTxt + "：" + (st > 0 ? "…" : "") + sub + (en < s.length ? "…" : "");
    }
    return true;
  };
  let ok = check("标题", n.label || spec.name || "");
  if (check("类型", spec.name || "") || check("类型", n.type || "")) ok = true;
  (spec.fields || []).forEach(function (f) {
    if (check(f.label || f.key, p[f.key])) ok = true;
  });
  Object.keys(p).forEach(function (k) {
    if ((spec.fields || []).some(function (f) { return f.key === k; })) return;
    if (check(k, p[k])) ok = true;
  });
  if (check("节点 ID", n.id || "")) ok = true;
  return ok ? { node: n, snippet: snippet || (spec.name || n.type || "") } : null;
}
function tgbCSearchPaint() {
  const box = $("tgbCSearch");
  if (!box) return;
  const kw = TGB.cSearchKeyword || "";
  const res = TGB.cSearchResults || [];
  const cnt = $("tgbCSearchCount"), list = $("tgbCSearchList");
  if (cnt) cnt.textContent = !kw ? "" : (res.length ? ("共 " + res.length + " 个匹配") : "无匹配节点");
  if (!list) return;
  if (!kw) {
    list.innerHTML = '<div class="tgb-csr-empty">输入关键词搜索画布中的节点标题、类型与参数内容</div>';
    return;
  }
  if (!res.length) {
    list.innerHTML = '<div class="tgb-csr-empty">未找到匹配的画布内容</div>';
    return;
  }
  list.innerHTML = res.map(function (r, i) {
    const n = r.node, spec = tgbNodeSpec(n.type);
    return '<button type="button" class="tgb-csr-item' + (i === TGB.cSearchIdx ? " active" : "") +
      '" data-node="' + tgbEsc(n.id) + '">' +
      '<i class="bi ' + tgbEsc(spec.icon || "bi-grid") + '"></i>' +
      '<span class="tgb-csr-tx"><b>' + tgbEsc(n.label || spec.name || n.type) + '</b>' +
      '<small>' + tgbEsc(r.snippet || spec.name || "") + '</small></span></button>';
  }).join("");
}
function tgbCSearchRun() {
  const inp = $("tgbCSearchInput");
  const kw = String((inp ? inp.value : "") || "").trim().toLowerCase();
  TGB.cSearchKeyword = kw;
  TGB.cSearchIdx = -1;
  const res = [];
  if (kw) {
    (tgbGraph().nodes || []).forEach(function (n) {
      const r = tgbCSearchMatch(n, kw);
      if (r) res.push(r);
    });
  }
  TGB.cSearchResults = res;
  TGB.cSearchIds = res.map(function (r) { return r.node.id; });
  const nbox = $("tgbNodes");
  if (nbox) {
    Array.prototype.forEach.call(nbox.querySelectorAll(".tgb-node"), function (el) {
      el.classList.toggle("srch-hit", !!kw && TGB.cSearchIds.indexOf(el.getAttribute("data-id")) >= 0);
    });
  }
  tgbCSearchPaint();
}
function tgbCSearchCenter(n) {
  const stage = $("tgbStage");
  if (!stage || !n) return;
  const nbox = $("tgbNodes");
  const el = nbox ? nbox.querySelector('.tgb-node[data-id="' + tgbEsc(n.id) + '"]') : null;
  const r = stage.getBoundingClientRect();
  const w = el ? el.offsetWidth : 208, h = el ? el.offsetHeight : 64;
  TGB.panX = Math.round(r.width / 2 - (Number(n.x || 0) + w / 2) * TGB.scale);
  TGB.panY = Math.round(r.height / 2 - (Number(n.y || 0) + h / 2) * TGB.scale);
  tgbApplyTransform();
}
function tgbCSearchFocus(idx) {
  const res = TGB.cSearchResults || [];
  if (!res.length) return;
  const i = Math.max(0, Math.min(res.length - 1, Number(idx) || 0));
  TGB.cSearchIdx = i;
  const n = res[i].node;
  TGB.selectedId = n.id; TGB.selectedIds = [n.id]; TGB.selectedEdge = "";
  tgbRenderCanvas();
  tgbRenderInspector();
  tgbCSearchCenter(n);
  tgbCSearchPaint();
}
function tgbCSearchStep(delta) {
  const res = TGB.cSearchResults || [];
  if (!res.length) return;
  let i = (TGB.cSearchIdx < 0 ? (delta > 0 ? 0 : res.length - 1) : TGB.cSearchIdx + delta);
  if (i < 0) i = res.length - 1;
  if (i >= res.length) i = 0;
  tgbCSearchFocus(i);
}

/* 模拟窗口消息 → 画布定位：选中来源节点、居中显示并短暂高亮（供气泡右上角编辑图标调用） */
function tgbSimLocateNode(nid) {
  if (!nid) return;
  const n = (tgbGraph().nodes || []).find(function (x) { return x && x.id === nid; });
  if (!n) { toast("未找到来源节点（可能已被删除）", "err"); return; }
  TGB.selectedId = n.id; TGB.selectedIds = [n.id]; TGB.selectedEdge = "";
  tgbRenderCanvas();
  tgbRenderInspector();
  tgbCSearchCenter(n);
  const nbox = $("tgbNodes");
  const el = nbox ? nbox.querySelector('.tgb-node[data-id="' + nid + '"]') : null;
  if (el) {
    el.classList.add("srch-hit");
    setTimeout(function () { el.classList.remove("srch-hit"); }, 1800);
  }
}

function tgbBindWorkbench() {
  if ($("tgbRoot") && $("tgbRoot").dataset.bound === "1") return;
  const root = $("tgbRoot");
  if (root) root.dataset.bound = "1";

  const on = function (id, ev, fn) { const el = $(id); if (el) el.addEventListener(ev, fn); };
  on("tgbBotSelect", "change", function (e) { tgbSelectBot(e.target.value); });
  on("tgbName", "input", function (e) { if (TGB.draft) { TGB.draft.name = e.target.value; tgbMarkDirty(); tgbAiChatSyncBot(); } });
  on("tgbCanvasSelect", "change", function (e) { tgbCanvasSwitch(e.target.value); });
  on("tgbSelectMode", "click", function () {
    TGB.selectMode = !TGB.selectMode;
    const btn = $("tgbSelectMode"), stg = $("tgbStage");
    if (btn) btn.classList.toggle("on", TGB.selectMode);
    if (stg) stg.classList.toggle("select-mode", TGB.selectMode);
    toast(TGB.selectMode
      ? "已开启框选模式：拖动空白处框选卡片，Ctrl+C 复制 / Delete 删除"
      : "已关闭框选模式：拖动空白处平移画布", "ok");
  });
  on("tgbCanvasNew", "click", tgbCanvasNewDialog);
  on("tgbCanvasRename", "click", tgbCanvasRename);
  on("tgbCanvasDel", "click", tgbCanvasDelete);
  on("tgbAiChat", "click", function () { tgbAiChatToggle(); });
  on("tgbAiChatClose", "click", function () { tgbAiChatToggle(false); });
  on("tgbAiChatClear", "click", function () {
    if (TGB.aiChatBusy) { toast("AI 正在修改画布，请稍候…", "ok"); return; }
    TGB.aiChatMsgs = [];
    TGB.aiChatImgs = [];
    tgbAiChatRenderImgs();
    tgbAiChatRender();
  });
  on("tgbAiChatNew", "click", tgbAiHistNew);
  on("tgbAiChatHistBtn", "click", function () {
    const pop = $("tgbAiChatHistPop");
    if (!pop) return;
    if (pop.style.display === "none" || !pop.style.display) {
      tgbAiHistRenderPop();
      pop.style.display = "";
    } else {
      pop.style.display = "none";
    }
  });
  // 历史弹层内部点击：加载 / 删除会话
  const histPop = $("tgbAiChatHistPop");
  if (histPop && histPop.dataset.histBound !== "1") {
    histPop.dataset.histBound = "1";
    histPop.addEventListener("click", function (e) {
      const del = e.target.closest && e.target.closest("[data-del]");
      if (del) {
        e.stopPropagation();
        const sid = del.dataset.del;
        if (sid === TGB.aiChatSid && TGB.aiChatMsgs.length && !confirm("删除当前正在进行的这条对话？")) return;
        tgbAiHistDel(sid);
        return;
      }
      const it = e.target.closest && e.target.closest(".tgb-ai-hist-item");
      if (it) {
        tgbAiHistOpen(it.dataset.sid);
        histPop.style.display = "none";
      }
    });
  }
  // 点弹层外部自动收起
  if (!TGB._aiHistOutBound) {
    TGB._aiHistOutBound = true;
    document.addEventListener("click", function (e) {
      if (e.target.closest && e.target.closest("#tgbAiChatHistPop, #tgbAiChatHistBtn")) return;
      const pop = $("tgbAiChatHistPop");
      if (pop && pop.style.display !== "none") pop.style.display = "none";
    }, true);
  }
  on("tgbAiChatSend", "click", tgbAiChatSend);
  on("tgbAiChatPermRo", "click", function () { tgbAiChatSetPerm("readonly"); });
  on("tgbAiChatPermFull", "click", function () { tgbAiChatSetPerm("full"); });
  on("tgbAiChatAttach", "click", function () {
    if (TGB.aiChatBusy) { toast("AI 正在处理中，请稍候…", "ok"); return; }
    const f = $("tgbAiChatFile"); if (f) f.click();
  });
  on("tgbAiChatFile", "change", function (e) {
    tgbAiChatAddImgs(e.target.files);
    e.target.value = "";
  });
  on("tgbAiChatInput", "keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); tgbAiChatSend(); }
  });
  on("tgbAiChatInput", "paste", function (e) {
    const fs = e.clipboardData && e.clipboardData.files;
    if (fs && fs.length && Array.from(fs).some(function (f) { return (f.type || "").indexOf("image/") === 0; })) {
      e.preventDefault();
      tgbAiChatAddImgs(fs);
    }
  });
  const aiCompose = $("tgbAiChatCompose");
  if (aiCompose) {
    aiCompose.addEventListener("dragover", function (e) {
      if (e.dataTransfer && Array.from(e.dataTransfer.types || []).indexOf("Files") >= 0) {
        e.preventDefault();
        e.dataTransfer.dropEffect = "copy";
        aiCompose.classList.add("drop-on");
      }
    });
    aiCompose.addEventListener("dragleave", function (e) {
      if (!aiCompose.contains(e.relatedTarget)) aiCompose.classList.remove("drop-on");
    });
    aiCompose.addEventListener("drop", function (e) {
      const fs = e.dataTransfer && e.dataTransfer.files;
      if (fs && fs.length) {
        e.preventDefault();
        aiCompose.classList.remove("drop-on");
        tgbAiChatAddImgs(fs);
      }
    });
  }
  on("tgbSettings", "click", tgbOpenSettings);
  on("tgbAdminOpen", "click", function () {
    if (!TGB.draft || !TGB.draft.id) { toast("请先保存 Bot，再打开管理后台网页", "err"); return; }
    window.open("/tgbot-admin/" + encodeURIComponent(TGB.draft.id), "_blank", "noopener");
  });
  on("tgbNewInline", "click", tgbWizard);
  on("tgbSave", "click", tgbSave);
  on("tgbToggle", "click", tgbToggle);
  on("tgbZoomIn", "click", function () { TGB.scale = Math.min(1.8, TGB.scale * 1.15); tgbApplyTransform(); });
  on("tgbZoomOut", "click", function () { TGB.scale = Math.max(.35, TGB.scale / 1.15); tgbApplyTransform(); });
  on("tgbZoomFit", "click", function () { TGB.scale = 1; TGB.panX = 0; TGB.panY = 0; tgbApplyTransform(); });
  on("tgbAutoLayout", "click", tgbAutoLayout);
  on("tgbAutoExpand", "click", function () { tgbAutoExpandSet(!TGB.autoExpand); });
  on("tgbCanvasSearch", "click", function () { tgbCSearchToggle(); });
  on("tgbCSearchClose", "click", function () { tgbCSearchToggle(false); });
  on("tgbCSearchInput", "input", tgbCSearchRun);
  on("tgbCSearchInput", "keydown", function (e) {
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); tgbCSearchToggle(false); return; }
    if (e.key === "Enter") { e.preventDefault(); tgbCSearchStep(e.shiftKey ? -1 : 1); return; }
    if (e.key === "ArrowDown") { e.preventDefault(); tgbCSearchStep(1); return; }
    if (e.key === "ArrowUp") { e.preventDefault(); tgbCSearchStep(-1); }
  });
  const csList = $("tgbCSearchList");
  if (csList && csList.dataset.bound !== "1") {
    csList.dataset.bound = "1";
    csList.addEventListener("click", function (e) {
      const it = e.target.closest(".tgb-csr-item");
      if (!it) return;
      const id = it.getAttribute("data-node") || "";
      const idx = (TGB.cSearchResults || []).findIndex(function (r) { return r.node.id === id; });
      if (idx >= 0) tgbCSearchFocus(idx);
    });
  }
  on("tgbUndo", "click", tgbUndo);
  on("tgbRedo", "click", tgbRedo);
  on("tgbClear", "click", function () {
    tgbGraph().nodes = []; tgbGraph().edges = [];
    TGB.selectedId = ""; TGB.selectedIds = []; TGB.selectedEdge = ""; tgbMarkDirty();
    tgbRenderCanvas(); tgbRenderInspector();
  });
  on("tgbTestCmd", "change", function (e) {
    TGB.testExtra = {};
    if (e.target.value === "") { TGB.testMode = "message"; return; }
    const it = tgbTestOptions().cmds[Number(e.target.value)];
    if (!it) return;
    const box = $("tgbTestText");
    if (it.isWebhook) {
      if (box && !(box.value || "").trim()) box.value = "Webhook 测试消息";
      TGB.testMode = "webhook";
    } else {
      if (box) box.value = it.value;
      TGB.testMode = "message";
      if (it.isMedia) {
        const mt = it.mediaType && it.mediaType !== "any" ? it.mediaType : "photo";
        TGB.testExtra = { media_type: mt, file_id: it.fileId || "TEST_FILE_ID",
          file_name: it.fileName || it.value || "", caption: it.value || "" };
      } else if (it.isNewMember) {
        TGB.testExtra = { type: "newmember", member_names: it.memberNames || it.value || "" };
      } else if (it.isEvent) {
        TGB.testExtra = { type: it.type };
        if (it.extra) Object.assign(TGB.testExtra, it.extra);
        if (it.chatId) TGB.testExtra.chat_id = it.chatId;
      }
    }
    if ($("tgbTestBtn")) $("tgbTestBtn").value = "";
  });
  on("tgbTestBtn", "change", function (e) {
    TGB.testExtra = {};
    if (e.target.value === "") { TGB.testMode = "message"; return; }
    const it = tgbTestOptions().btns[Number(e.target.value)];
    if (!it) return;
    const box = $("tgbTestText"); if (box) box.value = it.kind === "callback" ? it.value : it.text;
    TGB.testMode = it.kind;
    if ($("tgbTestCmd")) $("tgbTestCmd").value = "";
  });
  on("tgbTestText", "input", function () {
    TGB.testMode = "message";
    TGB.testExtra = {};
    if ($("tgbTestCmd")) $("tgbTestCmd").value = "";
    if ($("tgbTestBtn")) $("tgbTestBtn").value = "";
  });
  on("tgbPalSearch", "input", function (e) {
    TGB.palKeyword = e.target.value || "";
    tgbRenderPalette();
  });
  on("tgbPalAllBtn", "click", tgbCatalogOpen);
  on("tgbTplAllBtn", "click", tgbTplOpen);
  on("tgbTestDry", "click", function () { tgbTest(true); });
  on("tgbTestReal", "click", function () { tgbTest(false); });
  tgbBindSim();
  on("tgbBottomFold", "click", function () {
    const collapsed = $("tgbBottom").classList.toggle("collapsed");
    const rz = $("tgbResizer");
    if (rz) rz.classList.toggle("hidden", collapsed);
  });
  [["tgbTabTest", "test"], ["tgbTabMsgs", "msgs"],
   ["tgbTabLogs", "logs"], ["tgbTabSaved", "saved"],
   ["tgbTabUsers", "users"], ["tgbTabDb", "db"],
   ["tgbTabVars", "vars"]].forEach(function (x) {
    on(x[0], "click", function () {
      TGB.bottomTab = x[1];
      $("tgbBottom").classList.remove("collapsed");
      const rz = $("tgbResizer");
      if (rz) rz.classList.remove("hidden");
      $("tgbTestPane").style.display = x[1] === "test" ? "" : "none";
      $("tgbMsgsPane").style.display = x[1] === "msgs" ? "" : "none";
      $("tgbLogsPane").style.display = x[1] === "logs" ? "" : "none";
      $("tgbSavedPane").style.display = x[1] === "saved" ? "" : "none";
      $("tgbUsersPane").style.display = x[1] === "users" ? "" : "none";
      $("tgbDbPane").style.display = x[1] === "db" ? "" : "none";
      $("tgbVarsPane").style.display = x[1] === "vars" ? "" : "none";
      $("tgbTabTest").classList.toggle("tab-active", x[1] === "test");
      $("tgbTabMsgs").classList.toggle("tab-active", x[1] === "msgs");
      $("tgbTabLogs").classList.toggle("tab-active", x[1] === "logs");
      $("tgbTabSaved").classList.toggle("tab-active", x[1] === "saved");
      $("tgbTabUsers").classList.toggle("tab-active", x[1] === "users");
      $("tgbTabDb").classList.toggle("tab-active", x[1] === "db");
      $("tgbTabVars").classList.toggle("tab-active", x[1] === "vars");
      if (x[1] === "msgs" && TGB.currentId) tgbLoadMsgs(TGB.currentId);
      if (x[1] === "logs" && TGB.currentId) tgbLoadLogs(TGB.currentId);
      if (x[1] === "saved" && TGB.currentId) tgbLoadSaved(TGB.currentId);
      if (x[1] === "users" && TGB.currentId) tgbLoadUsers(TGB.currentId);
      if (x[1] === "db" && TGB.currentId) tgbLoadDb(TGB.currentId);
      if (x[1] === "vars" && TGB.currentId) tgbLoadVars(TGB.currentId);
    });
  });

  const pal = $("tgbPalette");
  if (pal && pal.dataset.bound !== "1") {
    pal.dataset.bound = "1";
    // 使用鼠标事件自实现拖入（不依赖 HTML5 dataTransfer）：
    // 原生拖放在部分浏览器/主题下会出现 drop 丢失、拖拽态卡住等问题。
    pal.addEventListener("mousedown", function (e) {
      if (e.button !== 0) return;
      const it = e.target.closest(".tgb-pal-item");
      if (!it) return;
      e.preventDefault();
      TGB.palDrag = { type: it.dataset.type, sx: e.clientX, sy: e.clientY, started: false };
    });
  }

  const stage = $("tgbStage");
  if (stage && stage.dataset.bound !== "1") {
    stage.dataset.bound = "1";
    stage.addEventListener("wheel", function (e) {
      if (e.target.closest(".tgb-sim") || e.target.closest(".tgb-csearch")) return;
      e.preventDefault();
      const before = tgbStagePoint(e);
      const rect = stage.getBoundingClientRect();
      TGB.scale = Math.max(.35, Math.min(1.8, TGB.scale * (e.deltaY < 0 ? 1.1 : .9)));
      TGB.panX = (e.clientX - rect.left) - before.x * TGB.scale;
      TGB.panY = (e.clientY - rect.top) - before.y * TGB.scale;
      tgbApplyTransform();
    }, { passive: false });
    // 空白处按下：框选模式 / Shift / Ctrl+左键拖动框选；默认左键拖动平移画布；中键 / Alt+左键也可平移
    stage.addEventListener("mousedown", function (e) {
      if (e.target.closest(".tgb-node") || e.target.closest(".tgb-stage-tools") ||
          e.target.closest(".tgb-csearch") ||
          e.target.closest(".tgb-edge") || e.target.closest(".tgb-sim")) return;
      if (e.button !== 0 && e.button !== 1) return;
      const wantMarquee = e.button === 0 && !e.altKey &&
        (!!TGB.selectMode || !!(e.ctrlKey || e.metaKey || e.shiftKey));
      if (e.button === 1 || e.altKey || !wantMarquee) {
        e.preventDefault();
        TGB.panStart = { x: e.clientX, y: e.clientY, px: TGB.panX, py: TGB.panY, moved: false,
          clearOnClick: e.button === 0 && !e.altKey };
        return;
      }
      e.preventDefault();
      const additive = !!(e.ctrlKey || e.metaKey || e.shiftKey);
      TGB.selectedEdge = "";
      TGB.panStart = null;
      if (!additive) {
        TGB.selectedId = ""; TGB.selectedIds = [];
        tgbPaintNodeSel();
        tgbDrawWiresOnly();
        tgbRenderInspector();
      }
      TGB.marquee = { sx: e.clientX, sy: e.clientY, additive: additive,
        base: additive ? tgbSelectedIds() : [], moved: false };
    });
  }

  const nbox = $("tgbNodes");
  if (nbox && nbox.dataset.bound !== "1") {
    nbox.dataset.bound = "1";
    nbox.addEventListener("mousedown", function (e) {
      const del = e.target.closest("[data-del]");
      if (del) {
        e.stopPropagation();
        tgbDeleteNode(del.dataset.del);
        return;
      }
      const port = e.target.closest(".tgb-port");
      if (port) {
        e.stopPropagation(); e.preventDefault();
        // 输入端口只作为落点，不能作为连线起点
        if (port.dataset.port === "in") return;
        const nodeEl = port.closest(".tgb-node");
        TGB.linkFrom = { id: nodeEl.dataset.id, branch: port.dataset.port === "out" ? "" : port.dataset.port };
        const p = tgbPortPos(nodeEl, tgbGraph().nodes.find(function (x) { return x.id === nodeEl.dataset.id; }),
          port.dataset.port);
        TGB.tmpWire = p ? tgbWireD(p, tgbStagePoint(e)) : null;
        // 不在 mousedown 中重建节点 DOM（会销毁按下的端口导致拉线丢失/卡住），只重画连线
        tgbDrawWiresOnly();
        tgbSetLinking(true);
        return;
      }
      // 点卡片任意位置（标题栏或正文摘要）都可选中并在右侧修改参数、拖动位置
      const nodeEl = e.target.closest(".tgb-node");
      if (!nodeEl) return;
      const n = tgbGraph().nodes.find(function (x) { return x.id === nodeEl.dataset.id; });
      if (!n) return;
      e.preventDefault();
      const additive = !!(e.ctrlKey || e.metaKey || e.shiftKey);
      let ids = tgbSelectedIds();
      if (additive) {
        const at = ids.indexOf(n.id);
        if (at >= 0) ids.splice(at, 1); else ids.push(n.id);
        TGB.selectedIds = ids;
        TGB.selectedId = ids.length ? (at >= 0 ? ids[ids.length - 1] : n.id) : "";
        TGB.selectedEdge = "";
        tgbPaintNodeSel();
        tgbDrawWiresOnly();
        tgbRenderInspector();
        if (at >= 0) return;
      } else if (!tgbIsNodeSelected(n.id) || !(TGB.selectedIds || []).length) {
        // 未选中节点：单选；已有多选中的节点：保持多选一起拖动
        tgbSetSelection([n.id], n.id);
      } else {
        TGB.selectedId = n.id; TGB.selectedEdge = "";
        tgbPaintNodeSel();
        tgbDrawWiresOnly();
        tgbRenderInspector();
      }
      const dragIds = tgbSelectedIds();
      const pos = {};
      tgbGraph().nodes.forEach(function (x) {
        if (dragIds.indexOf(x.id) >= 0) pos[x.id] = { x: Number(x.x || 0), y: Number(x.y || 0) };
      });
      TGB.dragNode = { id: n.id, ids: dragIds, pos: pos,
        sx: e.clientX, sy: e.clientY, x: Number(n.x || 0), y: Number(n.y || 0), moved: false };
      dragIds.forEach(function (id) {
        const el = nbox.querySelector('.tgb-node[data-id="' + id + '"]');
        if (el) el.classList.add("tgb-drag");
      });
    });
    // 右键节点：选中并打开可拖动的节点参数悬浮编辑窗口
    nbox.addEventListener("contextmenu", function (e) {
      const nodeEl = e.target.closest(".tgb-node");
      if (!nodeEl) return;
      e.preventDefault();
      e.stopPropagation();
      const n = tgbGraph().nodes.find(function (x) { return x.id === nodeEl.dataset.id; });
      if (!n) return;
      TGB.selectedId = n.id; TGB.selectedIds = [n.id]; TGB.selectedEdge = "";
      TGB.dragNode = null;
      tgbDragNodeClean();
      tgbPaintNodeSel();
      tgbRenderInspector();
      if (!TGB.floatOpen) tgbFloatOpen();
    });
  }

  const svg = $("tgbWires");
  if (svg && svg.dataset.bound !== "1") {
    svg.dataset.bound = "1";
    svg.addEventListener("click", function (e) {
      const del = e.target.closest(".tgb-wire-del");
      if (del) { e.stopPropagation(); tgbDeleteEdge(del.dataset.delEdge); return; }
      const hit = e.target.closest(".tgb-edge");
      TGB.selectedEdge = hit ? (hit.dataset.edge || "") : "";
      TGB.selectedId = ""; TGB.selectedIds = [];
      tgbRenderCanvas(); tgbRenderInspector();
    });
  }

  tgbBindNodeForm($("tgbInspector"));
  tgbBindNodeForm($("tgbNodeFloat"));
  const insp = $("tgbInspector");
  if (insp && insp.dataset.edgeDataBound !== "1") {
    insp.dataset.edgeDataBound = "1";
    insp.addEventListener("input", function (e) {
      if (e.target.id !== "tgbEdgeData") return;
      const edge = (tgbGraph().edges || []).find(function (x) { return x.id === TGB.selectedEdge; });
      if (!edge) return;
      edge.data = e.target.value;
      tgbEdgeDataHintRefresh();
      tgbDrawWiresOnly();
      tgbVarHintCheck(e.target);
      tgbMarkDirty("edge:" + edge.id);
    });
  }
}

/* ---------------- 节点表单：右侧属性面板 + 可拖动大悬浮框双向同步 ---------------- */
let tgbFloatPos = null;
function tgbFloatPeer(root) {
  return root && root.id === "tgbNodeFloat" ? $("tgbInspector") : $("tgbNodeFloat");
}
function tgbFloatSyncInto(root) {
  const peer = tgbFloatPeer(root);
  if (!peer || peer.style.display === "none" || !peer.getClientRects().length) return;
  let ctDirty = false;
  root.querySelectorAll("[data-node-label], [data-k]").forEach(function (src) {
    let dst = src.dataset.nodeLabel != null
      ? peer.querySelector("[data-node-label]")
      : peer.querySelector('[data-k="' + src.dataset.k.replace(/"/g, '\\"') + '"]');
    if (!dst || dst.value === src.value) return;
    dst.dataset.syncing = "1";
    dst.value = src.value;
    if (dst.tagName === "SELECT") dst.dispatchEvent(new Event("change", { bubbles: true }));
    else delete dst.dataset.syncing;
    if (src.dataset.k === "columns") ctDirty = true;
  });
  if (ctDirty) tgbCtSyncPeer(peer);
  tgbCodeEditorSync(root);
  tgbCodeEditorSync(peer);
  tgbMsgEditorApplyMode(peer);
  tgbNfPreviewRefresh();
}
function tgbFloatBox() {
  let el = $("tgbNodeFloat");
  if (!el) {
    el = document.createElement("div");
    el.id = "tgbNodeFloat";
    el.className = "tgb-node-float";
    el.style.display = "none";
    // 挂进工作台根节点而非 body：IDE 顶层容器是 position:fixed 的独立层叠上下文，
    // 挂 body 的大悬浮框(z 9999)会永远压住工作台内的模拟窗口/ AI 面板；
    // 挂进 #tgbRoot 后与 .tgb-sim(10020)/自由 AI 面板(10010)/停靠 AI 面板(40) 同层比较，
    // 大悬浮框打开时后两者仍可操作。切走标签页时随 .cm-host 一起隐藏，也更合理。
    const tgbRootEl = $("tgbRoot");
    (tgbRootEl || document.body || document.documentElement).appendChild(el);
    tgbBindNodeForm(el);
    tgbFloatBindDrag(el);
  }
  return el;
}
function tgbFloatOpen() {
  const n = tgbGraph().nodes.find(function (x) { return x.id === TGB.selectedId; });
  if (!n) { toast("请先选中一个节点", "err"); return; }
  const spec = tgbNodeSpec(n.type);
  const el = tgbFloatBox();
  el.innerHTML =
    '<div class="tgb-nf-hd" id="tgbNfHd" style="border-left:3px solid ' + tgbEsc(spec.color) + '">' +
      '<span class="tgb-nf-ico" style="background:' + tgbEsc(spec.color) + '22;color:' + tgbEsc(spec.color) + '">' +
        '<i class="bi ' + tgbEsc(spec.icon) + '"></i></span>' +
      '<div class="tgb-nf-hd-tx"><span class="tgb-nf-title">' + tgbEsc(n.label || spec.name) + "</span>" +
        '<span class="tgb-nf-sub">' + tgbEsc(spec.name) + ' · 编辑实时生效，与右侧设置双向同步</span></div>' +
      '<span class="tgb-nf-tip"><i class="bi bi-arrows-move"></i> 拖动移动 · 右下角缩放</span>' +
      '<button class="tgb-nf-x" id="tgbNfClose" title="关闭"><i class="bi bi-x-lg"></i></button>' +
    "</div>" +
    '<div class="tgb-nf-main">' +
      '<div class="tgb-nf-body">' + tgbNodeFormHtml(n, "float") + "</div>" +
      '<div class="tgb-nf-preview">' +
        '<div class="tgb-nfp-hd"><i class="bi bi-eye"></i> 实时效果' +
          '<span class="tgb-nfp-live"><i></i>LIVE</span>' +
          '<button class="tgb-nfp-toggle" id="tgbNfpToggle" title="折叠 / 展开实时效果"><i class="bi bi-chevron-right"></i></button></div>' +
        '<div class="tgb-nfp-body" id="tgbNfPreview"></div>' +
      "</div>" +
    "</div>" +
    '<div class="tgb-nf-foot"><span class="tgb-nf-desc">按 Esc 关闭 · 拖拽右下角可调整窗口大小</span>' +
      (n.type === "action.db_query"
        ? '<button class="tgb-btn" id="tgbNfTestRun"><i class="bi bi-play-circle"></i> 运行测试</button>'
        : "") +
      '<button class="tgb-btn primary" id="tgbNfDone"><i class="bi bi-check-lg"></i> 完成</button></div>';
  tgbMsgEditorApplyMode(el);
  tgbCodeEditorInit(el);
  el.style.display = "flex";
  if (tgbFloatPos) {
    el.style.left = Math.max(0, Math.min(tgbFloatPos.left, window.innerWidth - 120)) + "px";
    el.style.top = Math.max(0, Math.min(tgbFloatPos.top, window.innerHeight - 40)) + "px";
  } else {
    const w = Math.min(1040, window.innerWidth - 60), h = Math.min(660, window.innerHeight - 60);
    el.style.width = w + "px";
    el.style.height = h + "px";
    el.style.left = Math.max(16, Math.round((window.innerWidth - w) / 2)) + "px";
    el.style.top = Math.max(16, Math.round((window.innerHeight - h) / 2)) + "px";
    tgbFloatPos = { left: parseInt(el.style.left, 10), top: parseInt(el.style.top, 10) };
  }
  TGB.floatOpen = true;
  TGB.floatNodeId = n.id;
  tgbNfRealClear();
  tgbKbPreviewRefresh();
  tgbNfPreviewRefresh();
  tgbBindFormExtras(el, n, "float");
}
function tgbFloatClose() {
  const el = $("tgbNodeFloat");
  if (el) el.style.display = "none";
  TGB.floatOpen = false;
  TGB.floatNodeId = "";
  TGB.nfActiveVar = "";
  tgbVarHintClose();
  tgbSqlHintHide();
  tgbKbVizClose();
}
function tgbFloatSyncOnRender() {
  const el = $("tgbNodeFloat");
  if (!el || !TGB.floatOpen) return;
  const n = tgbGraph().nodes.find(function (x) { return x.id === TGB.selectedId; });
  if (!n) { tgbFloatClose(); return; }
  if (TGB.floatNodeId !== n.id) { tgbFloatOpen(); return; }
  tgbFloatSyncInto(el);
}
function tgbFloatBindDrag(el) {
  let dragging = null;
  el.addEventListener("mousedown", function (e) {
    if (!e.target.closest("#tgbNfHd") || e.target.closest("button")) return;
    const r = el.getBoundingClientRect();
    dragging = { dx: e.clientX - r.left, dy: e.clientY - r.top };
    e.preventDefault();
  });
  document.addEventListener("mousemove", function (e) {
    if (!dragging) return;
    const left = Math.max(0, Math.min(e.clientX - dragging.dx, window.innerWidth - 120));
    const top = Math.max(0, Math.min(e.clientY - dragging.dy, window.innerHeight - 40));
    el.style.left = left + "px";
    el.style.top = top + "px";
  });
  document.addEventListener("mouseup", function () {
    if (!dragging) return;
    dragging = null;
    const r = el.getBoundingClientRect();
    tgbFloatPos = { left: Math.round(r.left), top: Math.round(r.top) };
  });
}
function tgbBindNodeForm(root) {
  if (!root || root.dataset.bound === "1") return;
  root.dataset.bound = "1";
  const applyField = function (target, isChange) {
    const n = tgbGraph().nodes.find(function (x) { return x.id === TGB.selectedId; });
    if (!n) return;
    if (target.dataset.nodeLabel != null) {
      n.label = target.value;
      tgbFloatSyncInto(root);
      tgbRenderCanvas(); tgbMarkDirty("label:" + n.id);
      return;
    }
    const k = target.dataset.k;
    if (!k) return;
    n.params = n.params || {};
    n.params[k] = target.value;
    if (!isChange) tgbMarkDirty("field:" + n.id + ":" + k);
    tgbFloatSyncInto(root);
    if (k === (tgbNodeSpec(n.type).fields[0] || {}).key && !isChange) tgbRenderCanvas();
    if (k === "keyboard" || k === "buttons" || k === "layout") tgbKbPreviewRefresh();
    // 改了 SQL / 最多行数后旧测试结果已过期，实时效果回到示例数据
    if (n.type === "action.db_query" && (k === "sql" || k === "limit")) TGB.nfTestResult = null;
    if (k === "callback" || k === "mode") tgbCbGuideRefreshAll();
    tgbNfPreviewRefresh();
  };
  root.addEventListener("mousedown", function (e) {
    const sqlCp = e.target.closest(".tgb-sq-copy");
    if (!sqlCp) return;
    e.preventDefault();
    const wrap0 = sqlCp.closest(".tgb-sq-wrap");
    const pre0 = wrap0 && wrap0.querySelector(".tgb-sq-code");
    if (pre0) tgbNfCopySql(pre0.dataset.sql || pre0.textContent || "");
  });
  root.addEventListener("input", function (e) {
    if (e.target.dataset.syncing) return;
    if (e.target.closest && e.target.closest("[data-ct-cols]")) { tgbCtApply(root, false); return; }
    applyField(e.target, false);
    tgbVarHintCheck(e.target);
    tgbSqlHintCheck(e.target);
  });
  root.addEventListener("keyup", function (e) {
    if (e.key === "Escape") {
      // keydown 已消耗过这次 Esc（关闭弹层）→ 同一次按键的 keyup 直接忽略，
      // 否则会把弹层状态丢失后误判为「无弹层」而关掉整个悬浮框
      if (Date.now() - (TGB._nfEscAt || 0) < 250) return;
      if (TGB.kbViz) { tgbKbVizClose(); return; }
      if (TGB.floatOpen && root.id === "tgbNodeFloat" && !TGB.varHint) { tgbFloatClose(); return; }
      tgbVarHintClose(); return;
    }
    if (["ArrowDown", "ArrowUp", "Enter", "Tab"].indexOf(e.key) >= 0 && TGB.varHint) return;
    tgbVarHintCheck(e.target);
    if (!TGB.varHint) tgbSqlHintCheck(e.target);
  });
  root.addEventListener("keydown", function (e) {
    const sh = TGB.sqlHint;
    if (sh && sh.el === e.target) {
      if (e.key === "Escape") {
        e.preventDefault(); TGB._nfEscAt = Date.now(); tgbSqlHintHide(); return;
      }
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        const d = e.key === "ArrowDown" ? 1 : -1;
        sh.active = (sh.active + d + sh.items.length) % sh.items.length;
        const pop = sh.el.closest("#tgbNodeFloat") &&
          sh.el.closest("#tgbNodeFloat").querySelector("#tgbSqlKwPop");
        if (pop) pop.querySelectorAll(".tgb-sql-kw-item").forEach(function (it, i) {
          it.classList.toggle("active", i === sh.active);
        });
        return;
      }
      if (e.key === "Enter" || e.key === "Tab") {
        e.preventDefault();
        TGB._nfEscAt = 0;
        tgbSqlHintAccept(sh.active);
        return;
      }
    }
    const h = TGB.varHint;
    if (!h || h.el !== e.target) return;
    if (e.key === "Escape") { e.preventDefault(); TGB._nfEscAt = Date.now(); tgbVarHintClose(); }
    else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const d = e.key === "ArrowDown" ? 1 : -1;
      h.active = (h.active + d + h.items.length) % h.items.length;
      const pop = $("tgbVarPopup");
      if (pop) pop.querySelectorAll(".tgb-var-pop-item").forEach(function (it, i) {
        it.classList.toggle("active", i === h.active);
      });
      tgbVarPopupScrollActive();
    } else if (e.key === "Enter" || e.key === "Tab") {
      e.preventDefault();
      tgbVarHintAccept(h.active);
    }
  });
  root.addEventListener("scroll", function () {
    if (TGB.sqlHint) tgbSqlHintCheck(TGB.sqlHint.el);
    if (!TGB.varHint) return;
    if (TGB.varHint.mode === "replace") tgbVarPopupRender(TGB.varHint);
    else tgbVarHintCheck(TGB.varHint.el);
  }, true);
  root.addEventListener("change", function (e) {
    if (e.target.dataset.syncing) { delete e.target.dataset.syncing; return; }
    // 连线自定义数据由独立监听处理，避免失焦 change 重绘画布吞掉下一次点击
    if (e.target.id === "tgbEdgeData") return;
    if (e.target.closest && e.target.closest("[data-ct-cols]")) { tgbCtApply(root, true); return; }
    applyField(e.target, true);
    tgbRenderCanvas(); tgbMarkDirty();
  });
  root.addEventListener("click", function (e) {
    const ctAdd = e.target.closest("[data-ct-add]");
    if (ctAdd) {
      const box = ctAdd.closest("[data-ct-cols]");
      const rowsBox = box && box.querySelector("[data-ct-rows]");
      if (rowsBox) {
        const tmp = document.createElement("div");
        tmp.innerHTML = tgbTblColRowHtml("", "TEXT", false, false);
        const row = tmp.firstChild;
        rowsBox.appendChild(row);
        tgbCtApply(root, true);
        const ins = row.querySelector(".tgb-tbl-c-nm");
        if (ins) ins.focus();
      }
      return;
    }
    const ctDel = e.target.closest("[data-ct-cols] .tgb-tbl-c-del");
    if (ctDel) {
      const row = ctDel.closest(".tgb-tbl-col");
      if (row && row.parentNode) row.parentNode.removeChild(row);
      tgbCtApply(root, true);
      return;
    }
    if (e.target.closest(".tgb-sq-more")) {
      TGB.saveSqlOpen = !TGB.saveSqlOpen;
      tgbNfPreviewRefresh();
      return;
    }
    if (e.target.closest("#tgbExpandEdit")) { tgbFloatOpen(); return; }
    if (e.target.closest("#tgbNfClose") || e.target.closest("#tgbNfDone")) { tgbFloatClose(); return; }
    if (e.target.closest("#tgbNfTestRun")) { tgbNfTestRun(); return; }
    if (e.target.closest("#tgbNfpToggle")) {
      const pv = $("tgbNodeFloat") && $("tgbNodeFloat").querySelector(".tgb-nf-preview");
      if (pv) {
        const folded = pv.classList.toggle("folded");
        $("tgbNodeFloat").classList.toggle("nf-folded", folded);
      }
      return;
    }
    if (e.target.closest("#tgbDelNode")) { tgbFloatClose(); tgbDeleteNode(TGB.selectedId); return; }
    if (e.target.closest("#tgbDelEdge")) { tgbDeleteEdge(TGB.selectedEdge); return; }
    const kbvOpen = e.target.closest("[data-kbv-open]");
    if (kbvOpen) { tgbKbVizOpen(root, kbvOpen); return; }
    const tabBtn = e.target.closest(".tgb-me-tab");
    if (tabBtn) { tgbMsgEditorSetMode(tabBtn.closest(".tgb-msg-ed"), tabBtn.dataset.fmt); return; }
    const toolBtn = e.target.closest(".tgb-me-tool");
    if (toolBtn) { tgbMsgEditorTool(toolBtn.closest(".tgb-msg-ed"), toolBtn); return; }
    const el = e.target;
    if (el && (el.tagName === "TEXTAREA" || el.tagName === "INPUT") &&
        (el.dataset.k != null || el.dataset.nodeLabel != null)) {
      const pos = typeof el.selectionStart === "number" ? el.selectionStart : -1;
      const tok = pos >= 0 ? tgbVarTokenAt(el, pos) : null;
      if (tok) { tgbVarHintShowVar(el, tok); return; }
    }
    if (el && el.tagName === "TEXTAREA" && el.dataset.k === "sql") tgbSqlHintCheck(el);
    else if (!e.target.closest("#tgbSqlKwPop")) tgbSqlHintHide();
    tgbNfActiveVarSet("");
    tgbVarHintCheck(el);
  });
  const pop = tgbVarPopup();
  if (root.id === "tgbInspector") {
    pop.addEventListener("mousedown", function (e) { e.preventDefault(); });
    pop.addEventListener("click", function (e) {
      const it = e.target.closest(".tgb-var-pop-item");
      if (it) tgbVarHintAccept(Number(it.dataset.i));
    });
    document.addEventListener("mousedown", function (e) {
      if (TGB.varHint && !e.target.closest("#tgbVarPopup") && e.target !== TGB.varHint.el) tgbVarHintClose();
      if (TGB.nfActiveVar && !e.target.closest("#tgbVarPopup") &&
          !e.target.closest(".tgb-node-float") && !e.target.closest("#tgbInspector")) tgbNfActiveVarSet("");
    });
  }
}

/* ---------------- 节点库 → 画布：鼠标自定义拖放 ---------------- */
function tgbPalDragClean() {
  TGB.palDrag = null;
  document.body.classList.remove("tgb-dragging");
  const g = $("tgbPalGhost"); if (g) g.remove();
  const st = $("tgbStage"); if (st) st.classList.remove("drop-active");
}
function tgbPalGhostShow(d, e) {
  let g = $("tgbPalGhost");
  if (!g) {
    g = document.createElement("div");
    g.id = "tgbPalGhost";
    g.className = "tgb-pal-ghost";
    document.body.appendChild(g);
  }
  const spec = tgbNodeSpec(d.type);
  if (g.dataset.type !== d.type) {
    g.dataset.type = d.type;
    g.style.setProperty("--tgb-color", spec.color || "#52b6ff");
    g.innerHTML = '<i class="bi ' + tgbEsc(spec.icon) + '"></i><span>' + tgbEsc(spec.name) + "</span>";
  }
  g.style.left = (e.clientX + 14) + "px";
  g.style.top = (e.clientY + 12) + "px";
  const st = $("tgbStage");
  if (st) {
    const hit = document.elementFromPoint(e.clientX, e.clientY);
    st.classList.toggle("drop-active", !!(hit && hit.closest && hit.closest("#tgbStage")));
  }
}

function tgbSetLinking(on) {
  const st = $("tgbStage");
  if (st) st.classList.toggle("linking", !!on);
  const nbox = $("tgbNodes");
  if (!nbox) return;
  nbox.querySelectorAll(".tgb-port.linkable, .tgb-port.link-src")
    .forEach(function (p) { p.classList.remove("linkable", "link-src"); });
  if (!on || !TGB.linkFrom) return;
  const from = TGB.linkFrom;
  const srcPort = from.branch === "yes" ? "yes" : from.branch === "no" ? "no" : "out";
  const srcEl = nbox.querySelector('.tgb-node[data-id="' + from.id + '"] .tgb-port.' + srcPort);
  if (srcEl) srcEl.classList.add("link-src");
  // 仅标记可接入的目标：非自身、且该分支尚未连到此节点
  const g = tgbGraph();
  const used = {};
  (g.edges || []).forEach(function (e) {
    if (e.from === from.id && (e.branch || "") === (from.branch || "")) used[e.to] = 1;
  });
  (g.nodes || []).forEach(function (n) {
    if (n.id === from.id || used[n.id]) return;
    const el = nbox.querySelector('.tgb-node[data-id="' + n.id + '"] .tgb-port.in');
    if (el) el.classList.add("linkable");
  });
}
function tgbDragNodeClean() {
  const nbox = $("tgbNodes");
  if (nbox) nbox.querySelectorAll(".tgb-drag")
    .forEach(function (el) { el.classList.remove("tgb-drag"); });
}
function tgbDragStateClean() {
  tgbPalDragClean();
  tgbDragNodeClean();
  TGB.dragNode = null; TGB.linkFrom = null; TGB.tmpWire = null; TGB.panStart = null;
  TGB.marquee = null;
  tgbMarqueeHide();
  tgbSetLinking(false);
}

/* 全局拖动 / 拉线 / 键盘删除（只绑定一次） */
if (!window.__tgbGlobalBound) {
  window.__tgbGlobalBound = true;
  // 记录鼠标按下状态：异步刷新侧栏时避让，防止在拖动中途销毁 DOM 造成拖放锁定
  document.addEventListener("mousedown", function () { TGB.pointerDown = true; }, true);
  window.addEventListener("mouseup", function () {
    TGB.pointerDown = false;
    if (TGB.pendingSideRefresh) { TGB.pendingSideRefresh = false; tgbRenderSide(); }
  }, true);
  // 禁止 TG Bot 区域内触发浏览器原生 HTML5 拖放 / 文本拖拽（会导致松手后页面卡死）
  document.addEventListener("dragstart", function (e) {
    const t = e.target;
    if (t && t.closest && t.closest(".tgb-app, #tgbBotList, .tgb-wizard")) e.preventDefault();
  }, true);
  document.addEventListener("dragend", tgbDragStateClean, true);
  // 悬浮设置框内字段用事件委托同步（弹窗每次打开会重建 DOM）
  document.addEventListener("input", function (e) {
    if (!TGB.draft) return;
    if (e.target.id === "tgbToken") { TGB.draft.token = e.target.value; tgbMarkDirty(); tgbCfgAutoSaveSchedule(); }
    else if (e.target.id === "tgbApiBase") { TGB.draft.api_base = e.target.value; tgbMarkDirty(); tgbCfgAutoSaveSchedule(); }
    else if (e.target.id === "tgbProxy") { TGB.draft.proxy = e.target.value; tgbMarkDirty(); tgbCfgAutoSaveSchedule(); }
    else if (e.target.id === "tgbAvatar") {
      TGB.draft.avatar = e.target.value; tgbMarkDirty(); tgbSimRender(); tgbCfgAutoSaveSchedule();
    }
  });
  document.addEventListener("click", function (e) {
    if (e.target.closest && e.target.closest("#tgbVerify")) tgbVerify();
    const eye = e.target.closest && e.target.closest("#tgbTokenEye");
    if (eye) {
      const t = $("tgbToken");
      if (t) {
        const show = t.classList.toggle("tgb-token-show");
        eye.innerHTML = '<i class="bi bi-' + (show ? "eye-slash" : "eye") + '"></i>';
      }
    }
  });
  document.addEventListener("mousemove", function (e) {
    // 工作台已切走但拖拽态残留时立即清理，避免影响其它区域鼠标操作
    if ((TGB.palDrag || TGB.dragNode || TGB.linkFrom || TGB.panStart || TGB.marquee) && !$("tgbRoot")) {
      tgbDragStateClean();
      return;
    }
    if (TGB.palDrag) {
      const d = TGB.palDrag;
      if (!d.started && Math.hypot(e.clientX - d.sx, e.clientY - d.sy) > 5) {
        d.started = true;
        document.body.classList.add("tgb-dragging");
      }
      if (d.started) tgbPalGhostShow(d, e);
      return;
    }
    if (TGB.dragNode) {
      const d = TGB.dragNode;
      const g = tgbGraph();
      const dx = (e.clientX - d.sx) / TGB.scale, dy = (e.clientY - d.sy) / TGB.scale;
      if (Math.abs(dx) > 2 || Math.abs(dy) > 2) d.moved = true;
      const ids = (d.ids && d.ids.length) ? d.ids : [d.id];
      const nbox = $("tgbNodes");
      ids.forEach(function (id) {
        const n = g.nodes.find(function (x) { return x.id === id; });
        if (!n) return;
        const p = (d.pos && d.pos[id]) || { x: Number(n.x || 0), y: Number(n.y || 0) };
        n.x = Math.round(p.x + dx); n.y = Math.round(p.y + dy);
        const el = nbox ? nbox.querySelector('.tgb-node[data-id="' + n.id + '"]') : null;
        if (el) { el.style.left = n.x + "px"; el.style.top = n.y + "px"; }
      });
      tgbDrawWiresOnly();
      return;
    }
    if (TGB.marquee) {
      const m = TGB.marquee;
      if (!m.moved && Math.abs(e.clientX - m.sx) <= 3 && Math.abs(e.clientY - m.sy) <= 3) return;
      m.moved = true;
      const box = tgbMarqueeUpdate(m.sx, m.sy, e.clientX, e.clientY);
      if (!box) return;
      const nbox = $("tgbNodes");
      const ids = m.additive ? (m.base || []).slice() : [];
      if (nbox) {
        Array.prototype.forEach.call(nbox.querySelectorAll(".tgb-node"), function (el) {
          const r = el.getBoundingClientRect();
          if (r.right >= box.left && r.left <= box.right &&
              r.bottom >= box.top && r.top <= box.bottom) {
            const id = el.getAttribute("data-id");
            if (id && ids.indexOf(id) < 0) ids.push(id);
          }
        });
        Array.prototype.forEach.call(nbox.querySelectorAll(".tgb-node"), function (el) {
          el.classList.toggle("sel", ids.indexOf(el.getAttribute("data-id")) >= 0);
        });
      }
      TGB.selectedIds = ids;
      TGB.selectedId = ids.length ? ids[ids.length - 1] : "";
      TGB.selectedEdge = "";
      return;
    }
    if (TGB.linkFrom) {
      const g = tgbGraph();
      const n = g.nodes.find(function (x) { return x.id === TGB.linkFrom.id; });
      const nodeEl = $("tgbNodes").querySelector('.tgb-node[data-id="' + TGB.linkFrom.id + '"]');
      const p = n && nodeEl ? tgbPortPos(nodeEl, n, TGB.linkFrom.branch || "out") : null;
      TGB.tmpWire = p ? tgbWireD(p, tgbStagePoint(e)) : null;
      tgbDrawWiresOnly();
      return;
    }
    if (TGB.panStart) {
      TGB.panX = TGB.panStart.px + (e.clientX - TGB.panStart.x);
      TGB.panY = TGB.panStart.py + (e.clientY - TGB.panStart.y);
      if (Math.abs(e.clientX - TGB.panStart.x) > 2) TGB.panStart.moved = true;
      tgbApplyTransform();
    }
  });
  document.addEventListener("mouseup", function (e) {
    if (TGB.palDrag) {
      const d = TGB.palDrag;
      const st = $("tgbStage");
      if (d.started) {
        // 用画布矩形判定落点，避免跟随幽灵 / 工具提示 / 模拟窗口等浮层遮挡
        // elementFromPoint 导致「拖到画布松手却没生成节点」
        const r = st ? st.getBoundingClientRect() : null;
        const hit = document.elementFromPoint(e.clientX, e.clientY);
        const inSim = hit && hit.closest && hit.closest(".tgb-sim");
        if (r && !inSim && e.clientX >= r.left && e.clientX <= r.right &&
            e.clientY >= r.top && e.clientY <= r.bottom) {
          const p = tgbStagePoint(e);
          tgbAddNode(d.type, p.x - 100, p.y - 20);
        }
      } else if (st) {
        // 单击节点库：在画布可见区域中偏左上的位置快速添加
        const r = st.getBoundingClientRect();
        const p = tgbStagePoint({ clientX: r.left + 180 + Math.random() * 120,
                                  clientY: r.top + 120 + Math.random() * 140 });
        tgbAddNode(d.type, p.x, p.y);
      }
      const fromCat = !!d.fromCatalog;
      tgbPalDragClean();
      if (fromCat) {
        tgbCatalogClose();
        toast("已添加「" + tgbNodeSpec(d.type).name + "」到画布", "ok");
      }
      return;
    }
    if (TGB.dragNode) {
      if (TGB.dragNode.moved) tgbMarkDirty();
      TGB.dragNode = null;
      tgbDragNodeClean();
    }
    if (TGB.marquee) {
      const m = TGB.marquee;
      TGB.marquee = null;
      tgbMarqueeHide();
      if (m.moved) {
        tgbPaintNodeSel();
        tgbDrawWiresOnly();
        tgbRenderInspector();
      }
      return;
    }
    if (TGB.linkFrom) {
      const from = TGB.linkFrom;
      const el = document.elementFromPoint(e.clientX, e.clientY);
      const port = el && el.closest ? el.closest(".tgb-port.in") : null;
      if (port) {
        const to = port.closest(".tgb-node").dataset.id;
        const g = tgbGraph();
        const exists = g.edges.some(function (x) {
          return x.from === from.id && x.to === to && (x.branch || "") === (from.branch || "");
        });
        if (!exists && to !== from.id) {
          g.edges.push({ id: "e" + Math.random().toString(36).slice(2, 9),
            from: from.id, to: to, branch: from.branch || "" });
          tgbMarkDirty();
        }
      }
      TGB.linkFrom = null; TGB.tmpWire = null;
      tgbSetLinking(false);
      tgbRenderCanvas(); tgbRenderInspector();
    }
    if (TGB.panStart) {
      const _p = TGB.panStart;
      TGB.panStart = null;
      if (!_p.moved && _p.clearOnClick) {
        TGB.selectedId = ""; TGB.selectedIds = []; TGB.selectedEdge = "";
        tgbPaintNodeSel();
        tgbDrawWiresOnly();
        tgbRenderInspector();
      }
    }
  });
  document.addEventListener("keydown", function (e) {
    if (!findTab(TGB_VIEW_PATH) || !active || active.path !== TGB_VIEW_PATH) return;
    const tag = (e.target && e.target.tagName || "").toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select") return;
    const mod = e.ctrlKey || e.metaKey;
    const key = String(e.key || "").toLowerCase();
    if (mod && key === "z") {
      e.preventDefault();
      if (e.shiftKey) tgbRedo(); else tgbUndo();
      return;
    }
    if (mod && key === "y") {
      e.preventDefault(); tgbRedo(); return;
    }
    if (mod && key === "f") {
      e.preventDefault(); tgbCSearchToggle(true); return;
    }
    if (mod && key === "a") {
      e.preventDefault(); tgbSelectAllNodes(); return;
    }
    if (mod && key === "c") {
      if (tgbCopySelection()) {
        e.preventDefault();
        toast("已复制 " + tgbSelectedIds().length + " 个节点，可在任意画布 Ctrl+V 粘贴", "ok");
      }
      return;
    }
    if (mod && key === "x") {
      if (tgbCutSelection()) e.preventDefault();
      return;
    }
    if (mod && key === "v") {
      if (tgbPasteClipboard()) e.preventDefault();
      return;
    }
    if (e.key !== "Delete" && e.key !== "Backspace") return;
    if (tgbSelectedIds().length > 1) { e.preventDefault(); tgbDeleteSelected(); }
    else if (TGB.selectedId) { e.preventDefault(); tgbDeleteNode(TGB.selectedId); }
    else if (TGB.selectedEdge) {
      e.preventDefault(); tgbDeleteEdge(TGB.selectedEdge);
    }
  });
  window.addEventListener("blur", function () {
    TGB.pointerDown = false;
    if (TGB.pendingSideRefresh) { TGB.pendingSideRefresh = false; tgbRenderSide(); }
    tgbDragStateClean();
  });
}

function tgbDeleteEdge(id) {
  const g = tgbGraph();
  g.edges = (g.edges || []).filter(function (x) { return x.id !== id; });
  if (TGB.selectedEdge === id) TGB.selectedEdge = "";
  tgbMarkDirty(); tgbRenderCanvas(); tgbRenderInspector();
}
function tgbDeleteNode(id) {
  const g = tgbGraph();
  g.nodes = g.nodes.filter(function (x) { return x.id !== id; });
  g.edges = g.edges.filter(function (x) { return x.from !== id && x.to !== id; });
  TGB.selectedIds = (TGB.selectedIds || []).filter(function (x) { return x !== id; });
  if (TGB.selectedId === id) {
    TGB.selectedId = TGB.selectedIds.length ? TGB.selectedIds[TGB.selectedIds.length - 1] : "";
  }
  tgbMarkDirty(); tgbRenderCanvas(); tgbRenderInspector();
}
/* 自动排序卡片：按流程方向（从左到右）分层排版
   - 循环回连（回边）不参与分层，避免循环的卡片全部堆在第一层
   - 按卡片实际高度纵向堆叠，互不重叠；同层按连线重心排序减少交叉
   - 排完自动适配视口，可 Ctrl+Z 撤销 */
function tgbAutoLayout() {
  const g = tgbGraph(), nodes = g.nodes || [], edges = g.edges || [];
  if (!nodes.length) { toast("画布还没有卡片，先拖入卡片再自动排序", "err"); return; }
  const nbox = $("tgbNodes");
  const byId = {}, size = {}, orig = {};
  nodes.forEach(function (n) {
    byId[n.id] = n;
    orig[n.id] = { x: Number(n.x || 0), y: Number(n.y || 0) };
    let w = 208, h = 96;
    const el = nbox && nbox.querySelector('.tgb-node[data-id="' + tgbEsc(n.id) + '"]');
    if (el) { w = el.offsetWidth || w; h = el.offsetHeight || h; }
    size[n.id] = { w: w, h: h };
  });
  /* 1) 连线去重 + DFS 标出回边，只保留 DAG 边（回边不参与分层） */
  const adj = {}, seenPair = {};
  nodes.forEach(function (n) { adj[n.id] = []; });
  edges.forEach(function (e) {
    if (!e || !byId[e.from] || !byId[e.to] || e.from === e.to) return;
    const k = e.from + ">" + e.to;
    if (seenPair[k]) return;
    seenPair[k] = 1;
    adj[e.from].push(e.to);
  });
  const order = nodes.slice().sort(function (a, b) {
    return (orig[a.id].y - orig[b.id].y) || (orig[a.id].x - orig[b.id].x);
  });
  const color = {}, dagAdj = {}, dagPred = {};
  nodes.forEach(function (n) { color[n.id] = 0; dagAdj[n.id] = []; dagPred[n.id] = []; });
  function dfs(id) {
    color[id] = 1;
    (adj[id] || []).forEach(function (to) {
      if (color[to] === 1) return;          // 指回当前路径上的节点：回边（循环）
      dagAdj[id].push(to); dagPred[to].push(id);
      if (!color[to]) dfs(to);
    });
    color[id] = 2;
  }
  order.forEach(function (n) { if (!color[n.id]) dfs(n.id); });
  /* 2) 最长路径分层（Kahn 拓扑序） */
  const indeg = {}, layer = {}, q = [];
  nodes.forEach(function (n) { indeg[n.id] = dagPred[n.id].length; layer[n.id] = 0; });
  nodes.forEach(function (n) { if (!indeg[n.id]) q.push(n.id); });
  let guard = 0;
  while (q.length && guard++ < 20000) {
    const id = q.shift();
    (dagAdj[id] || []).forEach(function (to) {
      layer[to] = Math.max(layer[to], layer[id] + 1);
      indeg[to] -= 1;
      if (indeg[to] <= 0) q.push(to);
    });
  }
  const connected = nodes.filter(function (n) { return dagAdj[n.id].length || dagPred[n.id].length; });
  const isolated = nodes.filter(function (n) { return !(dagAdj[n.id].length || dagPred[n.id].length); });
  const placement = {};   // id -> { x, y }
  const PAD_X = 60, PAD_Y = 60, GAP_X = 74, GAP_Y = 34;

  if (!connected.length) {
    /* 全是孤立卡片：按原顺序排成网格 */
    const cols = Math.min(4, Math.max(1, Math.ceil(Math.sqrt(nodes.length))));
    let rowY = PAD_Y, maxX = PAD_X;
    for (let r = 0; r * cols < order.length; r++) {
      const row = order.slice(r * cols, r * cols + cols);
      let colX = PAD_X, rowH = 0;
      row.forEach(function (n) {
        placement[n.id] = { x: Math.round(colX), y: Math.round(rowY) };
        colX += size[n.id].w + GAP_X;
        maxX = Math.max(maxX, colX - GAP_X);
        rowH = Math.max(rowH, size[n.id].h);
      });
      rowY += rowH + GAP_Y;
    }
  } else {
    /* 3) 分层 + 层内重心排序 */
    const buckets = {};
    let maxLayer = 0;
    connected.forEach(function (n) {
      const l = layer[n.id];
      (buckets[l] = buckets[l] || []).push(n);
      if (l > maxLayer) maxLayer = l;
    });
    if (isolated.length) buckets[maxLayer + 1] = isolated.slice();
    const layerKeys = Object.keys(buckets).map(Number).sort(function (a, b) { return a - b; });
    layerKeys.forEach(function (lk) {
      buckets[lk].sort(function (a, b) {
        return (orig[a.id].y - orig[b.id].y) || (orig[a.id].x - orig[b.id].x);
      });
    });
    const bcMap = {};
    function bcPass(dir) {
      const seq = dir > 0 ? layerKeys : layerKeys.slice().reverse();
      seq.forEach(function (lk) {
        const arr = buckets[lk];
        const idx = {};
        arr.forEach(function (n, i) { idx[n.id] = i; });
        arr.forEach(function (n) {
          const rel = dir > 0 ? dagPred[n.id] : dagAdj[n.id];
          const prev = buckets[lk + (dir > 0 ? -1 : 1)];
          let sum = 0, cnt = 0;
          if (prev) {
            const prevIdx = {};
            prev.forEach(function (x, j) { prevIdx[x.id] = j; });
            (rel || []).forEach(function (pid) {
              if (prevIdx[pid] !== undefined) { sum += prevIdx[pid]; cnt++; }
            });
          }
          bcMap[n.id] = cnt ? sum / cnt : idx[n.id];
        });
        arr.sort(function (a, b) {
          return (bcMap[a.id] - bcMap[b.id]) ||
            (orig[a.id].y - orig[b.id].y) || (orig[a.id].x - orig[b.id].x);
        });
      });
    }
    bcPass(1); bcPass(-1); bcPass(1);
    /* 4) 坐标计算：列宽按该层最大卡片宽，列高按实际高度堆叠，各列垂直居中 */
    const colInfo = {};
    let maxH = 0, totalW = 0;
    layerKeys.forEach(function (lk) {
      const arr = buckets[lk];
      let colH = 0, colW = 0;
      arr.forEach(function (n, i) {
        colH += size[n.id].h + (i ? GAP_Y : 0);
        colW = Math.max(colW, size[n.id].w);
      });
      colInfo[lk] = { x: PAD_X + totalW, h: colH, w: colW };
      totalW += colW + GAP_X;
      if (colH > maxH) maxH = colH;
    });
    layerKeys.forEach(function (lk) {
      const arr = buckets[lk], ci = colInfo[lk];
      let y = PAD_Y + (maxH - ci.h) / 2;
      arr.forEach(function (n) {
        placement[n.id] = { x: Math.round(ci.x), y: Math.round(y) };
        y += size[n.id].h + GAP_Y;
      });
    });
  }
  /* 5) 写入坐标 + 适配视口（自动缩放到能看全所有卡片） */
  let maxX = 0, maxY = 0;
  nodes.forEach(function (n) {
    const p = placement[n.id] || { x: PAD_X, y: PAD_Y };
    n.x = p.x; n.y = p.y;
    maxX = Math.max(maxX, p.x + size[n.id].w);
    maxY = Math.max(maxY, p.y + size[n.id].h);
  });
  const stage = $("tgbStage");
  const sw = stage ? stage.clientWidth : 0, sh = stage ? stage.clientHeight : 0;
  if (sw > 120 && sh > 120) {
    const fit = Math.min((sw - 80) / Math.max(1, maxX), (sh - 80) / Math.max(1, maxY));
    TGB.scale = Math.max(.35, Math.min(1, fit));
    TGB.panX = Math.max(16, (sw - maxX * TGB.scale) / 2);
    TGB.panY = Math.max(16, (sh - maxY * TGB.scale) / 2);
  } else {
    TGB.scale = 1; TGB.panX = 0; TGB.panY = 0;
  }
  tgbMarkDirty();
  tgbRenderCanvas();
  toast("已自动排序 " + nodes.length + " 张卡片（按流程从左到右排版，Ctrl+Z 可撤销）", "ok");
}

/* ---------------- 保存 / 启停 / 验证 / 测试 / 日志 ---------------- */
function tgbSave() {
  const d = TGB.draft;
  if (!d) return Promise.resolve(null);
  const name = (d.name || "").trim();
  if (!name) { toast("请填写 Bot 名称", "err"); return Promise.resolve(null); }
  TGB.canvasByBot[d.id || ""] = d.canvasId || "";
  const canvases = tgbCanvasPayload();
  const body = { name: name, bot_type: d.bot_type, token: d.token,
    api_base: d.api_base, proxy: d.proxy, avatar: d.avatar || "",
    graph: tgbGraph(), canvases: canvases };
  const p = d.id ? tgbApi("/api/tgbot/bots/" + encodeURIComponent(d.id), body, "PUT")
                 : tgbApi("/api/tgbot/bots", body, "POST");
  return p.then(function (res) {
    if (!res || !res.ok) { toast(tgbErr(res && res.error, "保存失败，请稍后重试"), "err"); return null; }
    TGB.currentId = res.bot.id;
    TGB.dirty = false;
    const hasMenu = (tgbGraph().nodes || []).some(function (n) { return n && n.type === "action.setmenu"; });
    toast("已保存「" + name + "」" + (hasMenu ? "，底部菜单已自动创建" : ""), "ok");
    return tgbLoadBots(true).then(function () { tgbSelectBot(TGB.currentId, true); return res.bot; });
  });
}
function tgbToggle() {
  const d = TGB.draft;
  if (!d || !d.id) { toast("请先保存 Bot 再启用", "err"); return; }
  const want = !d.enabled;
  tgbApi("/api/tgbot/bots/" + encodeURIComponent(d.id) + "/toggle",
    { enabled: want }, "POST").then(function (res) {
    if (!res || !res.ok) { toast(tgbErr(res && res.error, "操作失败，请稍后重试"), "err"); return; }
    toast(want ? "已启用轮询（后台自动 getUpdates）" : "已停用轮询", "ok");
    if (res && res.bot) {
      const b = res.bot;
      const cur = tgbBotById(b.id);
      if (cur) { cur.enabled = !!b.enabled; cur.last_error = b.last_error || ""; }
      d.enabled = !!b.enabled;
      tgbSyncTopToggle();
    }
    tgbLoadBots(true);
    if (TGB.bottomTab === "logs") tgbLoadLogs(d.id);
  });
}
function tgbCfgStatusSet(cls, text) {
  [$("tgbStatus"), $("tgbCfgStatus")].forEach(function (st) {
    if (st) { st.className = "tgb-status" + (cls ? " " + cls : ""); st.textContent = text; st.title = text || ""; }
  });
}
function tgbCfgErrSet(msg) {
  const box = $("tgbCfgErr");
  if (!box) return;
  if (!msg) { box.style.display = "none"; box.textContent = ""; return; }
  box.style.display = "";
  box.textContent = msg;
}
function tgbVerify() {
  const d = TGB.draft;
  if (!d || !d.id) { toast("请先保存 Bot 再验证 Token", "err"); return; }
  tgbCfgStatusSet("", "验证中…");
  tgbCfgErrSet("");
  tgbApi("/api/tgbot/bots/" + encodeURIComponent(d.id) + "/verify", {}, "POST").then(function (res) {
    if (!res || !res.ok) {
      const msg = tgbErr(res && res.error, "请检查 Token、代理与网络设置");
      TGB.lastVerifyErr = msg;
      tgbCfgStatusSet("err", "验证失败");
      tgbCfgErrSet("验证失败（完整信息）：" + msg);
      toast(msg, "err");
      return;
    }
    TGB.lastVerifyErr = "";
    tgbCfgStatusSet("ok", "@" + (res.username || res.first_name || "ok"));
    tgbCfgErrSet("");
    tgbSimAvatarReload();
    toast("Token 有效：" + (res.username ? "@" + res.username : res.first_name || "OK"), "ok");
  });
}
function tgbSimAvatarReload() {
  const av = $("tgbSimAvatar"), d = TGB.draft;
  if (!av || !d) return;
  av.dataset.sig = "";
  tgbSimRender();
  const img = av.querySelector("img");
  if (img) {
    const sep = img.src.indexOf("?") >= 0 ? "&" : "?";
    img.src = img.src + sep + "_t=" + Date.now();
  }
}
function tgbTest(dry) {
  const d = TGB.draft;
  if (!d) return;
  const text = ($("tgbTestText").value || "").trim() || "/start";
  const chat = ($("tgbTestChat").value || "").trim();
  const out = $("tgbOut");
  if (out) out.innerHTML = '<span style="color:#838e9c">正在' + (dry ? "推演" : "发送") + "…</span>";
  // 有未保存改动时先落库，保证推演/触发跑的是当前画布，而不是上次保存的旧图
  const saveP = (!d.id || TGB.dirty) ? tgbSave() : Promise.resolve(d);
  saveP.then(function (saved) {
    if (!saved || !saved.id) { if (out) out.innerHTML = "请先保存 Bot"; return; }
    const isCb = TGB.testMode === "callback";
    const isHook = TGB.testMode === "webhook";
    const body = { text: text, chat_id: chat, dry_run: !!dry,
      source: isHook ? "webhook" : "",
      type: isCb ? "callback" : "message", callback: isCb ? text : "" };
    Object.assign(body, TGB.testExtra || {});
    return tgbApi("/api/tgbot/bots/" + encodeURIComponent(saved.id) + "/test", body, "POST");
  }).then(function (res) {
    if (!res || !res.ok) {
      tgbFlowClear();
      if (out) out.innerHTML = '<span style="color:#fb7185">' + tgbEsc(tgbErr(res && res.error, "测试失败，请稍后重试")) + "</span>";
      return;
    }
    const steps = res.steps || [];
    tgbFlowPlay(steps);
    let html = '<div style="color:#8bc6f5;margin-bottom:6px">' +
      (dry ? "推演" : "真实发送") + (res.matched ? " · 匹配到触发节点" : " · 无匹配触发节点") +
      (steps.length ? ' · <span style="color:#7ee0c0">已在画布播放执行路径与传输特效</span>' : "") +
      (res.error ? ' · <span style="color:#fb7185">' + tgbEsc(tgbErr(res.error, "执行出错，请检查节点配置")) + "</span>" : "") + "</div>";
    if (!steps.length) html += '<div style="color:#838e9c">没有节点被执行，请检查触发器配置。</div>';
    steps.forEach(function (s) {
      const isErr = s.status === "err";
      html += '<div class="tgb-step' + (isErr ? " err" : "") + '">' +
        '<span class="badge">' + tgbEsc(s.node || s.type) + "</span>" +
        '<span class="detail">' + tgbEsc(isErr ? tgbErr(s.detail, "节点执行出错，请检查参数配置") : (s.detail || s.status)) + "</span></div>";
    });
    if (out) out.innerHTML = html;
    if (TGB.currentId) tgbLoadLogs(TGB.currentId);
    if (TGB.currentId && !dry) tgbRefreshMsgBadge();
    if (TGB.currentId && !dry && TGB.bottomTab === "msgs") tgbLoadMsgs(TGB.currentId);
    if (TGB.currentId && TGB.bottomTab === "saved") tgbLoadSaved(TGB.currentId);
  }).catch(function (e) {
    tgbFlowClear();
    if (out) out.innerHTML = '<span style="color:#fb7185">' + tgbEsc(tgbErr(e, "测试失败，请检查网络或服务状态后重试")) + "</span>";
  });
}
/* ---------------- 模拟真实 Telegram 聊天窗口（按当前画布实时推演） ---------------- */
/* 模拟窗口全局拖动：fixed 浮窗，初次落在画布右侧，按住标题栏可在整个页面自由拖动并记忆位置 */
function tgbSimPosApply() {
  const sim = $("tgbTgSim"), stage = $("tgbStage");
  if (!sim) return;
  let p = null;
  try { p = JSON.parse(localStorage.getItem("ide.tgbot.simPos") || "null"); } catch (_) {}
  if (!p && stage) {
    const sr0 = stage.getBoundingClientRect();
    if (sr0.width < 100 || sr0.height < 100) return; // 宿主尚未布局，等激活后再定位
  }
  const w = 318, margin = 10, vw = window.innerWidth, vh = window.innerHeight;
  let left, top, height;
  if (p && isFinite(p.left) && isFinite(p.top)) {
    left = Math.max(margin, Math.min(p.left, vw - w - margin));
    height = isFinite(p.height)
      ? Math.max(180, Math.min(p.height, vh - margin * 2))
      : Math.max(180, Math.min(420, vh - margin * 2));
    top = Math.max(margin, Math.min(p.top, vh - height - margin));
  } else if (stage) {
    const r = stage.getBoundingClientRect();
    left = Math.max(margin, r.right - w - 12);
    height = Math.max(180, Math.min(Math.max(420, r.bottom - 12 - (r.top + 52)), vh - margin * 2));
    top = Math.max(margin, Math.min(r.top + 52, vh - height - margin));
  } else {
    left = vw - w - 12; height = Math.max(180, Math.min(420, vh - margin * 2));
    top = Math.max(margin, Math.min(52, vh - height - margin));
  }
  sim.style.left = left + "px";
  sim.style.top = top + "px";
  sim.style.width = w + "px";
  sim.style.height = height + "px";
  sim.style.right = "auto";
  sim.style.bottom = "auto";
}
function tgbSimInitDrag() {
  const sim = $("tgbTgSim"), hd = sim && sim.querySelector(".tgb-sim-hd");
  if (!hd || sim.dataset.dragBound) return;
  sim.dataset.dragBound = "1";
  tgbSimPosApply();
  hd.addEventListener("mousedown", function (e) {
    if (e.button !== 0) return;
    if (e.target.closest && e.target.closest("button")) return;
    e.preventDefault();
    const r = sim.getBoundingClientRect();
    sim.style.left = r.left + "px"; sim.style.top = r.top + "px";
    sim.style.width = r.width + "px"; sim.style.height = r.height + "px";
    sim.style.right = "auto"; sim.style.bottom = "auto";
    const dx = e.clientX - r.left, dy = e.clientY - r.top;
    hd.classList.add("tgb-sim-dragging");
    sim.classList.add("tgb-sim-drag");
    document.body.classList.add("tgb-sim-dragging");
      const move = function (ev) {
        const left = Math.max(4, Math.min(ev.clientX - dx, window.innerWidth - r.width - 4));
        const top = Math.max(4, Math.min(ev.clientY - dy, window.innerHeight - r.height - 4));
        sim.style.left = left + "px";
        sim.style.top = top + "px";
      };
    const up = function () {
      document.removeEventListener("mousemove", move);
      document.removeEventListener("mouseup", up);
      hd.classList.remove("tgb-sim-dragging");
      sim.classList.remove("tgb-sim-drag");
      document.body.classList.remove("tgb-sim-dragging");
      const rr = sim.getBoundingClientRect();
      try { localStorage.setItem("ide.tgbot.simPos", JSON.stringify({ left: rr.left, top: rr.top, height: rr.height })); } catch (_) {}
    };
    document.addEventListener("mousemove", move);
    document.addEventListener("mouseup", up);
  });
  window.addEventListener("resize", function () {
    const r = sim.getBoundingClientRect();
    const h = Math.max(180, Math.min(r.height, window.innerHeight - 12));
    const top = Math.max(4, Math.min(r.top, window.innerHeight - h - 4));
    sim.style.left = Math.max(4, Math.min(r.left, window.innerWidth - r.width - 4)) + "px";
    sim.style.top = top + "px";
    sim.style.height = h + "px";
  });
  // 底部手柄：上下拖动调整窗口高度（向下拉大，到底后自动整体上移继续拉大；双击恢复默认高度）
  const rs = sim.querySelector(".tgb-sim-resize");
  if (rs) {
    rs.addEventListener("mousedown", function (e) {
      if (e.button !== 0) return;
      e.preventDefault();
      const r = sim.getBoundingClientRect(), startY = e.clientY;
      sim.style.left = r.left + "px"; sim.style.top = r.top + "px";
      sim.style.width = r.width + "px"; sim.style.height = r.height + "px";
      sim.style.right = "auto"; sim.style.bottom = "auto";
      rs.classList.add("tgb-sim-resizing");
      sim.classList.add("tgb-sim-drag");
      document.body.classList.add("tgb-sim-resizing");
      const move = function (ev) {
        const minH = 180, margin = 6, vh = window.innerHeight;
        let want = r.height + (ev.clientY - startY);
        let top = r.top;
        if (want < minH) want = minH;
        if (want > vh - top - margin) {
          top = Math.max(margin, top - (want - (vh - top - margin)));
          want = Math.max(minH, Math.min(want, vh - top - margin));
        }
        sim.style.top = top + "px";
        sim.style.height = want + "px";
      };
      const up = function () {
        document.removeEventListener("mousemove", move);
        document.removeEventListener("mouseup", up);
        rs.classList.remove("tgb-sim-resizing");
        sim.classList.remove("tgb-sim-drag");
        document.body.classList.remove("tgb-sim-resizing");
        const rr = sim.getBoundingClientRect();
        try { localStorage.setItem("ide.tgbot.simPos", JSON.stringify({ left: rr.left, top: rr.top, height: rr.height })); } catch (_) {}
      };
      document.addEventListener("mousemove", move);
      document.addEventListener("mouseup", up);
    });
    rs.addEventListener("dblclick", function () {
      const r = sim.getBoundingClientRect();
      const h = Math.max(180, Math.min(420, window.innerHeight - r.top - 10));
      sim.style.height = h + "px";
      try { localStorage.setItem("ide.tgbot.simPos", JSON.stringify({ left: r.left, top: r.top, height: h })); } catch (_) {}
    });
  }
}
function tgbSimSetOpen(open) {
  TGB.simOpen = !!open;
  const el = $("tgbTgSim"), btn = $("tgbSimToggle");
  if (el) el.style.display = TGB.simOpen ? "flex" : "none";
  if (btn) btn.classList.toggle("on", TGB.simOpen);
  try { localStorage.setItem("ide.tgbot.simOpen", TGB.simOpen ? "1" : "0"); } catch (_) {}
  if (TGB.simOpen) { tgbSimPosApply(); tgbSimRender(); }
}
function tgbSimClearTimers() {
  (TGB.simTimers || []).forEach(clearTimeout);
  TGB.simTimers = [];
  TGB.simBusy = false;
  const tp = $("tgbSimTyping");
  if (tp) tp.style.display = "none";
}
function tgbSimPush(msg) {
  const m = Object.assign({ who: "bot", text: "", time: tgbTime(Date.now() / 1000) }, msg);
  // 兼容未重启的旧后端：无结构化 poll 时从「📊 投票：问题\n1. 选项…」文本解析
  if (m.who !== "user" && !m.poll && /^📊\s*投票[：:]/.test(String(m.text || ""))) {
    const lines = String(m.text).replace(/^📊\s*投票[：:]\s*/, "").split("\n");
    const question = (lines.shift() || "").trim();
    const options = lines.map(function (l) { return l.replace(/^\s*\d+\s*[.、)]\s*/, "").trim(); }).filter(Boolean);
    if (question && options.length >= 2) {
      m.poll = { question: question, options: options, anonymous: true, multiple: false };
    }
  }
  if (m.poll && !m._pid) { TGB._pollSeq = (TGB._pollSeq || 0) + 1; m._pid = "p" + Date.now() + "_" + TGB._pollSeq; }
  if (m.lottery && !m._lpid) { TGB._lotSeq = (TGB._lotSeq || 0) + 1; m._lpid = "l" + Date.now() + "_" + TGB._lotSeq; }
  TGB.simMsgs.push(m);
  if (TGB.simMsgs.length > 120) TGB.simMsgs = TGB.simMsgs.slice(-120);
  tgbSimRender();
}
/* 文件大小格式化（与后端 _fmt_size 一致）：123456 → 120.6KB */
function tgbFmtSize(n) {
  let f = Number(n) || 0;
  if (f <= 0) return "";
  const units = ["B", "KB", "MB", "GB", "TB"];
  for (let i = 0; i < units.length; i++) {
    if (f < 1024 || i === units.length - 1) {
      return (i === 0 ? String(Math.round(f)) : f.toFixed(1)) + units[i];
    }
    f /= 1024;
  }
  return "";
}
function tgbSimMediaIcon(kind) {
  return kind === "video" ? "bi-camera-video" : kind === "audio" ? "bi-music-note-beamed" :
    kind === "photo" ? "bi-image" : "bi-file-earmark-arrow-down";
}
/* 媒体无法直接播放/加载（文件格式不支持、file_id 等）时的占位卡片 */
function tgbSimMediaFallback(kind, name, size) {
  const label = kind === "video" ? "视频" : kind === "audio" ? "音频" : kind === "photo" ? "图片" : "文件";
  const sz = tgbFmtSize(size);
  const nm = String(name || label).split(/[\\/]/).pop() || label;
  return '<div class="tgb-sim-mfile"><i class="bi ' + tgbSimMediaIcon(kind) + '"></i>' +
    '<span class="tgb-sim-mfile-tx"><b>' + tgbEsc(nm) + "</b><em>" + label + (sz ? " · " + sz : "") + "</em></span></div>";
}
/* 单条媒体：图片 / 视频 / 音频用真实播放器或缩略图，文件用 Telegram 风格文件卡片 */
function tgbSimMediaItemHtml(it, kind) {
  let k = String(it.kind || kind || "document");
  // 「发送文件」方式发出的音频 / 视频 / 图片按扩展名自动识别，照样能直接播放或预览
  if (k === "document" || !k) {
    const nm = String(it.name || it.url || "").split("?")[0].toLowerCase();
    if (/\.(mp3|flac|m4a|aac|wav|ogg|oga|opus|wma)$/.test(nm)) k = "audio";
    else if (/\.(mp4|webm|mov|m4v|ogv|3gp)$/.test(nm)) k = "video";
    else if (/\.(jpe?g|png|gif|webp|bmp|svg)$/.test(nm)) k = "photo";
  }
  const url = String(it.url || "");
  const name = String(it.name || "");
  const size = Number(it.size) || 0;
  if (!url) return tgbSimMediaFallback(k, name, size);
  const sz = tgbFmtSize(size);
  if (k === "photo") {
    return '<div class="tgb-sim-photo-wrap">' +
      '<a href="' + tgbEsc(url) + '" target="_blank" rel="noopener" title="点击查看大图">' +
      '<img class="tgb-sim-photo" src="' + tgbEsc(url) + '" alt="' + tgbEsc(name || "图片") + '" loading="lazy"></a>' +
      tgbSimMediaFallback(k, name, size) + "</div>";
  }
  if (k === "video") {
    return '<div class="tgb-sim-video-wrap">' +
      '<video class="tgb-sim-video" src="' + tgbEsc(url) + '" controls preload="metadata" playsinline></video>' +
      tgbSimMediaFallback(k, name, size) + "</div>";
  }
  if (k === "audio") {
    return '<div class="tgb-sim-audio-wrap">' +
      '<div class="tgb-sim-audio-hd">' +
      '<span class="tgb-sim-audio-ico"><i class="bi bi-music-note-beamed"></i></span>' +
      '<span class="tgb-sim-audio-tx"><b>' + tgbEsc(name || "音频") + "</b><em>" + (sz || "音频") + "</em></span></div>" +
      '<audio class="tgb-sim-audio" src="' + tgbEsc(url) + '" controls preload="metadata"></audio>' +
      tgbSimMediaFallback(k, name, size) + "</div>";
  }
  return '<a class="tgb-sim-doc" href="' + tgbEsc(url) + '" target="_blank" rel="noopener" title="点击打开 / 下载">' +
    '<span class="tgb-sim-doc-ico"><i class="bi ' + tgbSimMediaIcon(k) + '"></i></span>' +
    '<span class="tgb-sim-doc-tx"><b>' + tgbEsc(name || "文件") + "</b><em>文件" +
    (sz ? " · " + sz : "") + " · 点击打开</em></span></a>";
}
function tgbSimMediaHtml(card) {
  const kind = card.kind || "";
  let items = Array.isArray(card.mediaItems) ? card.mediaItems.filter(function (x) {
    return x && (x.url || x.name);
  }) : [];
  if (!items.length) {
    // 兼容旧数据：http(s) 资源可直接预览；file_id / 本地不存在路径退回占位卡片
    const raw = card.media;
    const arr = Array.isArray(raw) ? raw : (raw ? [raw] : []);
    items = arr.map(function (v) {
      const s = String(v || "").trim();
      if (/^https?:\/\//i.test(s)) {
        return { kind: kind, name: s.split("/").pop().split("?")[0] || kind, size: 0, url: s };
      }
      return { kind: kind, name: s, size: 0, url: "" };
    });
  }
  if (!items.length) return "";
  // 多图按 Telegram 相册两列展示
  const album = kind === "photo" && items.length > 1;
  return '<div class="tgb-sim-media' + (album ? " is-album" : "") + '">' + items.map(function (it) {
    return tgbSimMediaItemHtml(it, kind);
  }).join("") + "</div>";
}
function tgbSimMarkupHtml(markup) {
  if (!markup || typeof markup !== "object") return "";
  const rows = markup.inline_keyboard || markup.keyboard || [];
  if (!Array.isArray(rows) || !rows.length) return "";
  const inline = !!markup.inline_keyboard;
  return '<div class="tgb-sim-kb">' + rows.map(function (row) {
    return '<div class="tgb-sim-kb-row">' + (Array.isArray(row) ? row : []).map(function (b) {
      const label = String((b && (b.text || b.label)) || "");
      if (!label) return "";
      const url = String((b && b.url) || "");
      if (url) {
        // 跳转链接按钮（群 / 频道 / 网址）：右上角显示 ↗，点击打开链接，不发回调
        return '<button type="button" data-sim="url" data-url="' + tgbEsc(url) +
          '" data-label="' + tgbEsc(label) + '" title="跳转链接：' + tgbEsc(url) + '">' + tgbEsc(label) +
          '<span class="tgb-sim-kb-arr" aria-hidden="true">↗</span></button>';
      }
      const cb = String((b && (b.callback_data || b.callback || b.text)) || "");
      return '<button type="button" data-sim="' + (inline ? "cb" : "txt") +
        '" data-v="' + tgbEsc(cb) + '" data-label="' + tgbEsc(label) + '">' + tgbEsc(label) + "</button>";
    }).join("") + "</div>";
  }).join("") + "</div>";
}
function tgbSimAvatarHtml(d) {
  const name = (d && d.name) || "Bot";
  const letter = tgbEsc(name.trim().charAt(0).toUpperCase() || "B");
  const custom = (d && d.avatar || "").trim();
  const api = (d && d.id) ? "/api/tgbot/bots/" + encodeURIComponent(d.id) + "/avatar" : "";
  // 自定义图片链接优先；否则走后端代理拉取 Telegram 真实头像；加载失败回退到首字母渐变头像
  const src = /^https?:\/\//i.test(custom) ? custom : api;
  const pal = ["#2aabee,#229ed9", "#6d5efc,#a06ce8", "#f2994a,#eb5757", "#27ae60,#2ecc71",
    "#00b4db,#0083b0", "#e056a0,#b06ab3"][Math.abs(name.split("").reduce(function (a, c) { return a + c.charCodeAt(0); }, 0)) % 6];
  const bg = "linear-gradient(135deg," + pal + ")";
  const img = src ? '<img src="' + tgbEsc(src) + '" alt="" onerror="this.style.display=\'none\'">' : "";
  return '<span class="tgb-sim-av-init" style="background:' + bg + '">' + letter + "</span>" + img;
}
/* 解析单行菜单命令：/命令,说明,作用范围,是否管理员（兼容旧写法 /命令 说明） */
function tgbParseMenuLine(line) {
  line = String(line || "").trim();
  if (!line || line.charAt(0) === "#" || line.slice(0, 2) === "//") return null;
  const scopeMap = { "所有聊天": "", "默认": "", "default": "", "仅私聊": "all_private_chats",
    "all_private_chats": "all_private_chats", "仅群聊": "all_group_chats",
    "all_group_chats": "all_group_chats", "仅群管理员": "all_chat_administrators",
    "all_chat_administrators": "all_chat_administrators" };
  const scopeLabels = { "": "所有聊天", all_private_chats: "仅私聊",
    all_group_chats: "仅群聊", all_chat_administrators: "仅群管理员" };
  const adminTrue = { "是": 1, "管理员": 1, "仅管理员": 1, "管理员可用": 1, "仅管理员使用": 1,
    "管理员专用": 1, "admin": 1, "admin_only": 1, "true": 1, "yes": 1, "1": 1, "y": 1 };
  const adminFalse = { "否": 1, "普通": 1, "普通用户": 1, "普通人": 1, "所有人": 1,
    "非管理员": 1, "所有人可用": 1, "no": 1, "false": 1, "0": 1, "n": 1 };
  const adminFlag = function (v) {
    const s = String(v || "").trim().toLowerCase();
    if (adminTrue[s]) return true;
    if (adminFalse[s]) return false;
    return null;
  };
  let cmd = "", desc = "", scope = "", adminOnly = false;
  if (line.indexOf(",") >= 0 || line.indexOf("，") >= 0) {
    const parts = line.split(/[,，]/).map(function (x) { return x.trim(); });
    const m0 = /^\/?([A-Za-z0-9_\-]+)$/.exec(parts[0] || "");
    if (!m0) return null;
    cmd = m0[1];
    let rest = parts.slice(1);
    if (rest.length >= 2 && rest[rest.length - 1] && adminFlag(rest[rest.length - 1]) !== null) {
      adminOnly = !!adminFlag(rest[rest.length - 1]);
      rest = rest.slice(0, -1);
    }
    if (rest.length >= 2 && rest[rest.length - 1] &&
        Object.prototype.hasOwnProperty.call(scopeMap, rest[rest.length - 1])) {
      scope = scopeLabels[scopeMap[rest[rest.length - 1]]] || "所有聊天";
      rest = rest.slice(0, -1);
    }
    if (rest.length >= 1) desc = rest.filter(function (x) { return x !== ""; }).join("、");
  } else {
    let m = /^\s*\/?([A-Za-z0-9_\-]+)(?:\s*[:：|]\s*|\s+)(.*)$/.exec(line);
    if (m) { cmd = m[1]; desc = String(m[2] || "").replace(/^[\s:：|]+|[\s:：|]+$/g, ""); }
    else {
      m = /^\s*\/?([A-Za-z0-9_\-]+)\s*$/.exec(line);
      if (!m) return null;
      cmd = m[1];
    }
  }
  cmd = cmd.toLowerCase().slice(0, 32);
  if (!cmd) return null;
  return { command: cmd, description: String(desc || "").slice(0, 256),
    scope: scope, scope_key: scopeMap[scope] !== undefined ? scopeMap[scope] : "",
    admin_only: adminOnly };
}
/* 从画布「菜单设置」卡片实时解析 Telegram 底部命令菜单 */
function tgbSimMenuCommands() {
  const cmds = [], seen = Object.create(null);
  const allNodes = [];
  tgbCanvasEnsure().forEach(function (c) {
    (c.graph.nodes || []).forEach(function (n) { allNodes.push(n); });
  });
  allNodes.forEach(function (n) {
    if (n.type !== "action.setmenu") return;
    const cardScope = String(((n.params || {}).scope) || "").trim();
    String(((n.params || {}).commands) || "").replace(/\r/g, "").split("\n").forEach(function (line) {
      const it = tgbParseMenuLine(line);
      if (!it || seen[it.command]) return;
      seen[it.command] = 1;
      if (!it.scope && cardScope) {
        const labelMap = { all_private_chats: "仅私聊", all_group_chats: "仅群聊",
          all_chat_administrators: "仅群管理员" };
        it.scope = labelMap[cardScope] || cardScope;
        it.scope_key = ({ "仅私聊": "all_private_chats", "仅群聊": "all_group_chats",
          "仅群管理员": "all_chat_administrators" })[it.scope] || "";
      }
      cmds.push(it);
    });
  });
  return cmds;
}
function tgbSimRenderMenu() {
  const btn = $("tgbSimMenuBtn"), pop = $("tgbSimMenuPop");
  const cmds = tgbSimMenuCommands();
  if (btn) btn.style.display = cmds.length ? "" : "none";
  if (!pop) return;
  if (!cmds.length) { pop.style.display = "none"; pop.dataset.open = ""; return; }
  const name = String((TGB.draft && TGB.draft.name) || "Bot").trim();
  const letter = tgbEsc(name.charAt(0).toUpperCase() || "B");
  pop.innerHTML = cmds.map(function (c) {
    return '<button type="button" class="tgb-sim-menu-row" data-sim="menu" data-cmd="/' +
      tgbEsc(c.command) + '">' +
      '<span class="tgb-sim-menu-av">' + letter + "</span>" +
      '<span class="tgb-sim-menu-tx"><b>/' + tgbEsc(c.command) + "</b>" +
      (c.description ? "<span>" + tgbEsc(c.description) + "</span>" : "") +
      "</span></button>";
  }).join("");
  pop.style.display = pop.dataset.open === "1" ? "block" : "none";
}
function tgbSimChipsArrows() {
  const chips = $("tgbSimChips"), l = $("tgbSimChipsL"), r = $("tgbSimChipsR");
  if (!chips) return;
  const max = chips.scrollWidth - chips.clientWidth;
  if (l) l.classList.toggle("show", chips.scrollLeft > 2);
  if (r) r.classList.toggle("show", max > 2 && chips.scrollLeft < max - 2);
}
/* 消息文本：把 /命令（可带 @bot）高亮成 Telegram 蓝色可点击命令链接 */
function tgbSimFmtText(txt, pm) {
  const s = String(txt == null ? "" : txt);
  // 节点显式指定解析模式（HTML / Markdown / MarkdownV2）时按该模式富文本渲染
  const M = String(pm || "").trim();
  if (M === "HTML" || M === "Markdown" || M === "MarkdownV2") {
    return '<span class="tgb-nfp-stage tgb-sim-rich">' + tgbNfFmtRich(s, M) + "</span>";
  }
  // 含 Telegram HTML 核心标签时按富文本渲染，与真实 Bot（parse_mode=HTML）效果一致
  if (/<(?:b|strong|i|em|u|ins|s|strike|del|code|pre|a|blockquote|tg-spoiler|tg-emoji)\b/i.test(s) ||
      /<span\s+class=["']tg-spoiler["']>/i.test(s)) {
    return '<span class="tgb-nfp-stage tgb-sim-rich">' + tgbNfFmtRich(s, "HTML") + "</span>";
  }
  const re = /(^|[^A-Za-z0-9_:/.@-])(\/[A-Za-z][A-Za-z0-9_-]{0,31}(?:@[A-Za-z0-9_]{3,32})?)(?![A-Za-z0-9_\/-])/g;
  let out = "", last = 0, m;
  while ((m = re.exec(s))) {
    const cmd = m[2];
    const start = m.index + m[1].length;
    out += tgbEsc(s.slice(last, start));
    out += '<span class="tgb-sim-cmd" role="button" tabindex="0" data-sim="cmdtext" data-cmd="' +
      tgbEsc(cmd) + '" title="点击发送 ' + tgbEsc(cmd) + '">' + tgbEsc(cmd) + "</span>";
    last = m.index + m[0].length;
  }
  out += tgbEsc(s.slice(last));
  return out.replace(/\n/g, "<br>");
}
/* 模拟窗口的音视频消息使用开源播放器 Plyr（本地 vendor）：统一深/浅主题皮肤，
   重绘消息列表前先销毁旧实例，避免残留控制的 DOM/事件 */
function tgbSimDestroyPlayers() {
  (TGB.simPlayers || []).forEach(function (p) {
    try { if (p && typeof p.destroy === "function") p.destroy(); } catch (_) {}
  });
  TGB.simPlayers = [];
}
function tgbSimInitPlayers(root) {
  tgbSimDestroyPlayers();
  if (!root || typeof window.Plyr !== "function") return;
  const list = root.querySelectorAll("video.tgb-sim-video, audio.tgb-sim-audio");
  Array.prototype.forEach.call(list, function (el) {
    const isAudio = el.tagName.toLowerCase() === "audio";
    try {
      const p = new window.Plyr(el, {
        // 本地同源图标文件：href 会拼成 plyr.svg#plyr-play（iconPrefix 不要带结尾的 -）
        iconUrl: "/static/vendor/plyr/plyr.svg",
        // 音频：紧凑播放条；视频：悬浮大播放键 + 进度 / 时间 / 静音 / 全屏
        controls: isAudio
          ? ["play", "progress", "current-time", "duration", "mute"]
          : ["play-large", "play", "progress", "current-time", "mute", "fullscreen"],
        settings: [],
        tooltips: { controls: false, seek: false },
        hideControls: !isAudio,
        invertTime: false,
        clickToPlay: true,
        keyboard: { focused: true, global: false },
        storage: { enabled: false },
        i18n: {
          play: "播放", pause: "暂停", mute: "静音", unmute: "取消静音",
          enterFullscreen: "全屏", exitFullscreen: "退出全屏",
          played: "已播放", buffered: "缓冲", currentTime: "当前时间", duration: "总时长",
          volume: "音量", noFullscreen: "无法全屏", noAudio: "没有音频轨道",
        },
      });
      TGB.simPlayers.push(p);
    } catch (_) {}
  });
}
/* 模拟窗口原生投票卡片：本地可点选、统计百分比、支持撤回/改票，贴近真实 Telegram 投票 */
function tgbSimPollState(pid, poll) {
  if (!TGB.simPolls) TGB.simPolls = Object.create(null);
  if (!TGB.simPolls[pid]) {
    const n = (poll && Array.isArray(poll.options)) ? poll.options.length : 0;
    TGB.simPolls[pid] = { voted: false, chosen: [], base: tgbSimPollBaseline(poll) };
    if (!TGB.simPolls[pid].base.length) TGB.simPolls[pid].base = new Array(n).fill(0);
  }
  return TGB.simPolls[pid];
}
/* 确定性的模拟基础票数（同一问题/选项每次一致），让百分比条更接近真实 Telegram */
function tgbSimPollBaseline(poll) {
  const opts = (poll && Array.isArray(poll.options)) ? poll.options : [];
  const seed = String((poll && poll.question) || "") + "|" + opts.join("|");
  let h = 2166136261;
  for (let i = 0; i < seed.length; i++) { h ^= seed.charCodeAt(i); h = Math.imul(h, 16777619); }
  return opts.map(function (_, i) {
    const x = Math.abs((h >>> 0) + i * 2654435761) % 11;
    return 2 + x;
  });
}
function tgbSimPollHtml(m, idx) {
  const P = m.poll || {};
  const opts = Array.isArray(P.options) ? P.options : [];
  const pid = m._pid || ("idx" + idx);
  const st = tgbSimPollState(pid, P);
  const multi = !!P.multiple;
  const anon = P.anonymous !== false;
  const votes = opts.map(function (_, i) {
    return (Number(st.base[i]) || 0) + (st.chosen.indexOf(i) >= 0 ? 1 : 0);
  });
  const total = votes.reduce(function (a, b) { return a + b; }, 0);
  const q = tgbEsc(P.question || "（未填写问题）").replace(/\n/g, "<br>");
  const meta = (anon ? "匿名投票" : "公开投票") + " · " + (multi ? "多选" : "单选");
  const rows = opts.map(function (o, i) {
    const picked = st.chosen.indexOf(i) >= 0;
    const pct = total > 0 ? Math.round(votes[i] * 100 / total) : 0;
    const canPick = !st.voted || picked;
    return '<div class="tgb-sim-poll-opt' + (picked ? " is-chosen" : "") +
      (st.voted ? " is-result" : "") + (canPick ? "" : " is-locked") + '"' +
      (canPick ? ' data-sim-poll="opt" data-pid="' + tgbEsc(pid) + '" data-oi="' + i + '"' : "") + ">" +
      '<span class="tgb-sim-poll-bar" style="width:' + (st.voted ? pct : 0) + '%"></span>' +
      '<span class="tgb-sim-poll-main"><i class="bi ' +
        (picked ? "bi-check2" : (multi ? "bi-square" : "bi-circle")) + '"></i>' +
      '<span class="tgb-sim-poll-tx">' + tgbEsc(o).replace(/\n/g, "<br>") + "</span></span>" +
      (st.voted ? '<span class="tgb-sim-poll-pct">' + pct + "%</span>" : "") +
      "</div>";
  }).join("");
  let foot = '<div class="tgb-sim-poll-ft"><span class="tgb-sim-poll-meta"><i class="bi bi-bar-chart"></i> ' +
    total + " 人投票</span><span>" + tgbEsc(meta) + "</span></div>";
  if (multi && !st.voted) {
    foot += '<button type="button" class="tgb-sim-poll-btn"' + (st.chosen.length ? "" : " disabled") +
      ' data-sim-poll="submit" data-pid="' + tgbEsc(pid) + '">投票</button>';
  }
  if (st.voted) {
    foot += '<button type="button" class="tgb-sim-poll-btn"' +
      ' data-sim-poll="retract" data-pid="' + tgbEsc(pid) + '">撤回投票</button>';
  }
  return '<div class="tgb-sim-poll"><div class="tgb-sim-poll-q">' + q + "</div>" +
    '<div class="tgb-sim-poll-opts">' + rows + "</div>" + foot + "</div>";
}
function tgbSimPollAct(act, pid, oi) {
  const m = (TGB.simMsgs || []).find(function (x) { return (x._pid || ("idx" + TGB.simMsgs.indexOf(x))) === pid; });
  if (!m || !m.poll) return;
  const P = m.poll;
  const st = tgbSimPollState(pid, P);
  const multi = !!P.multiple;
  if (act === "opt") {
    if (st.voted) return;  // 已投票先「撤回投票」再重投（与真实 Telegram 一致）
    if (multi) {
      const k = st.chosen.indexOf(oi);
      if (k >= 0) st.chosen.splice(k, 1); else st.chosen.push(oi);
    } else {
      st.chosen = [oi];
      st.voted = true;
    }
  } else if (act === "submit") {
    if (!st.chosen.length) return;
    st.voted = true;
  } else if (act === "retract") {
    st.voted = false; st.chosen = [];
  }
  tgbSimRender();
}
function tgbSimLotteryHtml(m, idx) {
  const L = m.lottery || {};
  const pid = m._lpid || ("lot" + idx);
  if (L.kind === "setup") {
    const lines = String(L.text || "").split("\n");
    return '<div class="tgb-sim-lot tgb-sim-lot-setup">' +
      '<div class="tgb-sim-lot-hd"><i class="bi bi-sliders2"></i><b>' +
      tgbEsc(lines[0] || "⚙️ 抽奖设置") + '</b><span class="tgb-sim-lot-mode">TG 内交互</span></div>' +
      '<div class="tgb-sim-lot-meta">' + tgbEsc(lines.slice(1).join("\n").replace(/\n/g, " · ")) + "</div>" +
      "</div>";
  }
  if (L.kind === "campaign") {
    const drawn = L.status === "drawn";
    const wins = Array.isArray(L.winners) ? L.winners : [];
    const chips = wins.length
      ? wins.map(function (w) { return '<span class="tgb-sim-lot-win">' + tgbEsc(w) + "</span>"; }).join("")
      : (drawn ? '<span class="tgb-sim-lot-empty">无人参与，抽奖已结束</span>' : "");
    const meta = ["👥 报名 " + (L.total || 0) + " 人" + (L.target_count ? " / 满 " + L.target_count + " 人" : "")];
    if (L.join_mode === "发送关键词参与" || L.join_mode === "按钮+关键词") {
      meta.push("🔑 关键词「" + String(L.keyword || "我要抽奖").split(/[,，]/)[0] + "」");
    } else if (L.join_mode === "群消息计数参与") {
      meta.push("💬 满 " + (L.min_messages || 10) + " 条");
    }
    if (L.draw_trigger === "指定时间开奖" && L.draw_at) {
      meta.push("⏰ " + new Date(L.draw_at * 1000).toLocaleString("zh-CN", { hour12: false }));
    }
    let baseCb = "";
    ((m.markup && m.markup.inline_keyboard) || []).forEach(function (row) {
      (Array.isArray(row) ? row : []).forEach(function (b) {
        const v = b && b.callback_data;
        if (v && v.indexOf("lot:") === 0 && !baseCb) baseCb = v;
      });
    });
    const cp = baseCb.split(":");
    const simNid = cp.length >= 3 ? cp[1] : (L.node_id || "");
    const simTag = cp.length >= 3 ? cp[2] : (L.tag || "0");
    const simCb = simNid ? ("lot:" + simNid + ":" + simTag + ":simjoin") : "";
    return '<div class="tgb-sim-lot tgb-sim-lot-camp">' +
      '<div class="tgb-sim-lot-hd"><i class="bi bi-gift"></i><b>' +
      tgbEsc(L.title || "🎉 抽奖活动") + '</b><span class="tgb-sim-lot-mode">' +
      (drawn ? "已开奖" : "报名中") + "</span></div>" +
      '<div class="tgb-sim-lot-meta">' + tgbEsc(meta.join(" · ")) + "</div>" +
      (chips ? '<div class="tgb-sim-lot-label">' + (drawn ? "🏆 中奖名单" : "👥 已报名") +
        '</div><div class="tgb-sim-lot-wins">' + chips + "</div>" : "") +
      (!drawn && simCb
        ? '<div class="tgb-sim-lot-ft"><button type="button" class="tgb-sim-lot-btn" data-sim-lot="simjoin" data-cb="' +
          tgbEsc(simCb) + '"><i class="bi bi-people"></i> 模拟 3 人报名</button></div>'
        : "") + "</div>";
  }
  const isNum = L.mode === "随机数字";
  const wins = Array.isArray(L.winners) ? L.winners : [];
  const chips = wins.length
    ? wins.map(function (w) { return '<span class="tgb-sim-lot-win">' + tgbEsc(w) + "</span>"; }).join("")
    : '<span class="tgb-sim-lot-empty">' + tgbEsc(L.error || "暂无中奖者") + "</span>";
  const meta = isNum
    ? ("范围 " + L.lo + "-" + L.hi + " · " + wins.length + " 个号码")
    : (L.total + " 人参与 · " + wins.length + " 位中奖" + (L.mode === "权重抽取" ? " · 按权重" : ""));
  return '<div class="tgb-sim-lot"><div class="tgb-sim-lot-hd"><i class="bi bi-gift"></i><b>' +
    tgbEsc(L.title || "🎉 抽奖结果") + '</b><span class="tgb-sim-lot-mode">' +
    tgbEsc(L.mode || "随机抽取") + "</span></div>" +
    '<div class="tgb-sim-lot-meta">' + tgbEsc(meta) + "</div>" +
    '<div class="tgb-sim-lot-label">' + (isNum ? "🔢 中奖号码" : "🏆 中奖名单") + "</div>" +
    '<div class="tgb-sim-lot-wins">' + chips + "</div>" +
    '<div class="tgb-sim-lot-ft"><button type="button" class="tgb-sim-lot-btn" data-sim-lot="redraw" data-pid="' +
    tgbEsc(pid) + '"><i class="bi bi-dice-5"></i> 再抽一次</button></div></div>';
}
function tgbSimLotteryRedraw(pid) {
  const i = (TGB.simMsgs || []).findIndex(function (x, idx) {
    return x.lottery && (x._lpid || ("lot" + idx)) === pid;
  });
  if (i < 0) return;
  const m = TGB.simMsgs[i], L = m.lottery;
  let parts = (L.entries || []).slice();
  if (L.mode === "权重抽取" && Array.isArray(L.weights)) {
    parts = parts.map(function (n, k) { return n + ":" + L.weights[k]; });
  }
  const p = { mode: L.mode, title: L.title, participants: parts.join("\n"),
              count: L.count, range: (L.lo != null ? L.lo + "-" + L.hi : "1-100"),
              shuffle: L.shuffle ? "是" : "否" };
  const r = tgbLotteryDraw(p, L.nextCursor || 0);
  L.winners = r.winners;
  L.nextCursor = r.nextCursor;
  m.text = (L.title || "🎉 抽奖结果") + " · " + L.mode + "\n" + (r.winners.join("、") || "（无中奖者）");
  tgbSimRender();
}
function tgbSimRender() {
  const d = TGB.draft;
  const nm = $("tgbSimName"), sub = $("tgbSimSub"), av = $("tgbSimAvatar");
  if (nm) nm.textContent = (d && d.name) ? d.name : "Telegram Bot";
  if (sub) sub.innerHTML = '<i class="tgb-sim-online"></i> ' +
    (d && d.bot_type ? tgbEsc(tgbTypeInfo(d.bot_type).name) + " · 在线" : "在线 · 模拟实时推演");
  if (av) {
    const sig = (d && d.name || "") + "|" + (d && d.id || "") + "|" + (d && d.avatar || "");
    if (av.dataset.sig !== sig) { av.dataset.sig = sig; av.innerHTML = tgbSimAvatarHtml(d); }
  }
  const chips = $("tgbSimChips");
  if (chips) {
    const opts = tgbTestOptions();
    const list = opts.cmds.slice(0, 8).map(function (c, i) {
      return '<button type="button" data-sim="cmd" data-i="' + i + '">' +
        tgbEsc(c.value.length > 18 ? c.value.slice(0, 18) : c.value) + "</button>";
    });
    const b0 = opts.btns.slice(0, 4);
    b0.forEach(function (b, i) {
      list.push('<button type="button" data-sim="btn" data-i="' + i + '">' + tgbEsc(b.text) + "</button>");
    });
    chips.innerHTML = list.length ? list.join("") : '<span class="tgb-sim-empty">保存后可从画布自动识别命令与按钮</span>';
    tgbSimChipsArrows();
  }
  const box = $("tgbSimBody");
  if (!box) return;
  tgbSimDestroyPlayers();
  const datePill = '<div class="tgb-sim-date">今天</div>';
  box.innerHTML = TGB.simMsgs.length ? (datePill + TGB.simMsgs.map(function (m, idx) {
    if (m.who === "sys") {
      return '<div class="tgb-sim-sys">' + tgbEsc(m.text) + "</div>";
    }
    const isUser = m.who === "user";
    const txt = String(m.text || "");
    const kb = isUser ? "" : tgbSimMarkupHtml(m.markup);
    const poll = (!isUser && m.poll) ? tgbSimPollHtml(m, idx) : "";
    const lottery = (!isUser && m.lottery) ? tgbSimLotteryHtml(m, idx) : "";
    const media = (!isUser && !poll && !lottery && m.kind && m.kind !== "text") ? tgbSimMediaHtml(m) : "";
    const showText = !poll && !lottery && !(m.kind && m.kind !== "text" && txt.indexOf("[") === 0);
    const hasText = showText && !!txt;
    const check = isUser ? '<i class="bi bi-check2-all"></i>' : "";
    const tm = '<span class="tgb-sim-tm">' + tgbEsc(m.time || "") + check + "</span>";
    // 悬停 Bot 消息时右上角显示「定位节点」编辑图标，点击跳到画布对应卡片
    const editBtn = (!isUser && m.nodeId)
      ? '<button type="button" class="tgb-sim-edit" data-sim="editnode" data-nid="' +
        tgbEsc(m.nodeId) + '" title="在画布中定位此消息的编辑卡片"><i class="bi bi-pencil-square"></i></button>'
      : "";
    const content = (poll || lottery || media || "") +
      (hasText
        ? '<div class="tgb-sim-tx">' + tgbSimFmtText(txt, m.parseMode) + tm + "</div>"
        : '<div class="tgb-sim-tm-alone">' + tm + "</div>");
    return '<div class="tgb-sim-row ' + (isUser ? "me" : "bot") + '" data-si="' + idx + '">' +
      '<div class="tgb-sim-msg">' + editBtn +
      '<div class="tgb-sim-bub">' + content + "</div>" +
      kb +
      "</div></div>";
  }).join("")) : '<div class="tgb-sim-welcome">' +
    '<span class="tgb-sim-wav-av">' + tgbSimAvatarHtml(d) + "</span>" +
    '<b>' + tgbEsc((d && d.name) || "Telegram Bot") + "</b>" +
    '<span>这是一个 Bot。发送消息或点击下方命令，按当前画布流程实时测试（仅本地推演，不会真正发送到 Telegram）。</span></div>';
  if (box.dataset.richBound !== "1") {
    box.dataset.richBound = "1";
    // 富文本卡片交互（剧透揭开 / 可展开引用 / 日期时间切换）、原生投票点选与抽奖重抽
    box.addEventListener("mousedown", function (e) {
      const eb = e.target.closest('[data-sim="editnode"]');
      if (eb) {
        e.preventDefault();
        e.stopPropagation();
        tgbSimLocateNode(eb.getAttribute("data-nid") || "");
        return;
      }
      const sj = e.target.closest('[data-sim-lot="simjoin"]');
      if (sj) {
        e.preventDefault();
        const cb = sj.getAttribute("data-cb") || "";
        if (cb) tgbSimSend(cb, { kind: "callback", label: "模拟 3 人报名" });
        return;
      }
      const lo = e.target.closest("[data-sim-lot]");
      if (lo) {
        e.preventDefault();
        tgbSimLotteryRedraw(lo.getAttribute("data-pid") || "");
        return;
      }
      const po = e.target.closest("[data-sim-poll]");
      if (po) {
        e.preventDefault();
        if (po.disabled) return;
        tgbSimPollAct(po.getAttribute("data-sim-poll"),
          po.getAttribute("data-pid") || "", Number(po.getAttribute("data-oi")));
        return;
      }
      const sp = e.target.closest(".tgb-nfp-spoiler");
      if (sp) { e.preventDefault(); sp.classList.toggle("is-open"); return; }
      const fold = e.target.closest(".tgb-nfp-quote-fold");
      if (fold) {
        e.preventDefault();
        const q = fold.closest(".tgb-nfp-quote");
        if (q) {
          q.classList.toggle("is-open");
          fold.textContent = q.classList.contains("is-open") ? "收起" : "展开";
        }
        return;
      }
      const tm = e.target.closest(".tgb-nfp-time");
      if (tm) {
        e.preventDefault();
        if (tm.dataset.alt === "1") {
          tm.textContent = tm.dataset.main || tm.textContent;
          tm.dataset.alt = "0";
        } else {
          tm.dataset.main = tm.textContent;
          const u = Number(tm.dataset.unix);
          tm.textContent = u > 0 ? new Date(u * 1000).toLocaleString() : (tm.dataset.fmt || tm.textContent);
          tm.dataset.alt = "1";
        }
      }
    });
  }
  tgbSimInitPlayers(box);
  box.scrollTop = box.scrollHeight;
  tgbSimRenderMenu();
}
function tgbSimSend(text, opts) {
  const d = TGB.draft;
  if (!d) return;
  opts = opts || {};
  const val = String(text == null ? "" : text).trim();
  if (!val && !opts.mediaType) return;
  tgbSimClearTimers();
  const isCb = opts.kind === "callback";
  const show = isCb ? ("[按钮] " + (opts.label || val)) :
    (opts.mediaType ? ("[" + ({ photo: "图片", video: "视频", audio: "音频", document: "文件" }[opts.mediaType] || "媒体") + "] " + (val || "示例媒体")) : val);
  // 内联按钮回调不产生用户聊天气泡（真实 Telegram 点内联按钮只发 callback_query），仅记录运行日志
  if (!isCb) tgbSimPush({ who: "user", text: show });
  const input = $("tgbSimInput");
  if (input) input.value = "";
  const att = $("tgbSimAttach");
  if (att) att.style.display = "none";
  if (TGB.simBusy) return;
  TGB.simBusy = true;
  const tp = $("tgbSimTyping");
  if (tp) tp.style.display = "block";
  const saveP = (!d.id || TGB.dirty) ? tgbSave() : Promise.resolve(d);
  saveP.then(function (saved) {
    if (!saved || !saved.id) { throw new Error("请先保存 Bot 再测试"); }
    const body = { text: val || (opts.mediaType ? "示例媒体" : ""), chat_id: opts.chatId || "模拟用户 10001",
      dry_run: true, type: isCb ? "callback" : (opts.type || "message"),
      first_name: "模拟用户", username: "sim_user", user_id: "10001" };
    if (opts.extra) Object.assign(body, opts.extra);
    if (isCb) body.callback = val;
    if (opts.mediaType) {
      body.media_type = opts.mediaType;
      body.file_id = "SIM_FILE_ID";
      body.file_name = val || ("示例" + opts.mediaType);
      body.caption = val || "";
    }
    return tgbApi("/api/tgbot/bots/" + encodeURIComponent(saved.id) + "/test", body, "POST");
  }).then(function (res) {
    TGB.simBusy = false;
    if (tp) tp.style.display = "none";
    if (!res || !res.ok) {
      tgbSimPush({ who: "sys", text: "推演失败：" + tgbErr(res && res.error, "请检查服务与网络") });
      return;
    }
    tgbFlowPlay(res.steps || []);
    const cards = (Array.isArray(res.cards) && res.cards.length) ? res.cards :
      (res.replies || []).map(function (t) { return { text: t, kind: "text" }; });
    if (!cards.length) {
      tgbSimPush({ who: "sys", text: res.matched ? "节点已执行，但没有回复消息" : "没有匹配的触发节点，请检查触发器配置" });
    }
    cards.forEach(function (card, i) {
      const id = setTimeout(function () {
        tgbSimPush({ who: "bot", text: card.text || "", kind: card.kind || "text",
          media: card.media, mediaItems: card.media_items, markup: card.markup,
          poll: card.poll, lottery: card.lottery, parseMode: card.parse_mode || "",
          nodeId: card.node_id || (card.lottery && card.lottery.node_id) || "" });
      }, 320 + i * 480);
      TGB.simTimers.push(id);
    });
    if (res.error) {
      const id = setTimeout(function () {
        tgbSimPush({ who: "sys", text: "执行出错：" + tgbErr(res.error, "请检查节点参数配置") });
      }, 320 + cards.length * 480);
      TGB.simTimers.push(id);
    }
    if (TGB.currentId) {
      tgbLoadLogs(TGB.currentId);
      if (TGB.bottomTab === "saved") tgbLoadSaved(TGB.currentId);
    }
  }).catch(function (e) {
    TGB.simBusy = false;
    if (tp) tp.style.display = "none";
    tgbSimPush({ who: "sys", text: "推演失败：" + tgbErr(e, "请检查服务与网络") });
  });
}
function tgbBindSim() {
  try {
    const saved = localStorage.getItem("ide.tgbot.simOpen");
    TGB.simOpen = saved === null ? true : saved === "1";
  } catch (_) {}
  // 闭包内没有全局 on（与 tgbBindWorkbench / tgbBindSidebar 一致，各自定义局部 on）；
  // 缺了它会在 tgbBindWorkbench 绑定中途抛 ReferenceError，导致节点库拖拽 /
  // 画布节点拖动 / 单击添加等后续绑定全部失效（且 dataset.bound 已置 1 不会重绑）。
  const on = function (id, ev, fn) { const e = $(id); if (e) e.addEventListener(ev, fn); };
  tgbSimSetOpen(TGB.simOpen);
  tgbSimInitDrag();
  setTimeout(tgbSimPosApply, 200);
  const sim = $("tgbTgSim");
  if (!sim) return;
  // 图片/视频/音频加载失败（格式不支持 / 文件被移除）时退回文件卡片占位（error 不冒泡，用捕获阶段监听）
  const simBody = $("tgbSimBody");
  if (simBody && !simBody.dataset.mediaErrBound) {
    simBody.dataset.mediaErrBound = "1";
    simBody.addEventListener("error", function (e) {
      const t = e.target;
      if (!t || !t.tagName) return;
      const tag = t.tagName.toLowerCase();
      if (tag !== "img" && tag !== "video" && tag !== "audio") return;
      const w = t.closest(".tgb-sim-photo-wrap, .tgb-sim-video-wrap, .tgb-sim-audio-wrap");
      if (w) w.classList.add("is-err");
    }, true);
  }
  sim.addEventListener("click", function (e) {
    if (TGB._chipsDragged) { TGB._chipsDragged = false; return; }
    const el = e.target.closest("[data-sim],[data-m]");
    if (!el) return;
    const act = el.getAttribute("data-sim");
    if (act === "cmdtext") {
      const cmd = el.getAttribute("data-cmd") || "";
      if (cmd) tgbSimSend(cmd);
      return;
    }
    if (act === "menu") {
      const pop = $("tgbSimMenuPop");
      if (pop) { pop.dataset.open = ""; pop.style.display = "none"; }
      tgbSimSend(el.getAttribute("data-cmd") || "");
      return;
    }
    if (act === "cmd") {
      const it = tgbTestOptions().cmds[Number(el.getAttribute("data-i"))];
      if (!it) return;
      if (it.isWebhook) { tgbSimSend("Webhook 测试消息", { type: "message" }); return; }
      if (it.isNewMember) { tgbSimSend("新成员：测试用户", { type: "newmember" }); return; }
      if (it.isEvent) { tgbSimSend(it.value || "", { type: it.type, chatId: it.chatId, extra: it.extra }); return; }
      if (it.isMedia) {
        const mt = it.mediaType && it.mediaType !== "any" ? it.mediaType : "photo";
        tgbSimSend(it.value || "", { mediaType: mt });
        return;
      }
      tgbSimSend(it.value);
    } else if (act === "btn") {
      const it = tgbTestOptions().btns[Number(el.getAttribute("data-i"))];
      if (!it) return;
      tgbSimSend(it.kind === "callback" ? it.value : it.text,
        it.kind === "callback" ? { kind: "callback", label: it.text } : {});
    } else if (act === "url") {
      // 跳转链接按钮：直接打开链接（群/频道/网址），不发送回调、不产生聊天气泡
      const u = el.getAttribute("data-url") || "";
      if (!u) return;
      if (/^https?:\/\//i.test(u)) {
        let win = null;
        try { win = window.open(u, "_blank", "noopener,noreferrer"); } catch (_) { win = null; }
        toast(win ? ("已在新标签页打开跳转链接：" + u) : "新窗口被浏览器拦截，请允许弹出窗口后重试", win ? "ok" : "err");
      } else {
        toast("跳转链接：" + u + "（该协议需在 Telegram 客户端内打开）", "ok");
      }
    } else if (act === "cb" || act === "txt") {
      const v = el.getAttribute("data-v") || "";
      const label = el.getAttribute("data-label") || v;
      if (act === "cb") {
        // 内联按钮：按 callback_query 推演（不发送用户消息气泡），键盘保持显示不消失
        tgbSimSend(v, { kind: "callback", label: label });
      } else {
        tgbSimSend(label || v);
      }
    } else if (el.hasAttribute("data-m")) {
      const box = $("tgbSimInput");
      tgbSimSend((box && box.value || "").trim(), { mediaType: el.getAttribute("data-m") });
    }
  });
  on("tgbSimToggle", "click", function () { tgbSimSetOpen(!TGB.simOpen); });
  // 快捷命令栏左右滚动：左右箭头 / 鼠标滚轮 / 按住拖拽
  const chips = $("tgbSimChips");
  if (chips) {
    const step = 170;
    on("tgbSimChipsL", "click", function () { chips.scrollBy({ left: -step, behavior: "smooth" }); });
    on("tgbSimChipsR", "click", function () { chips.scrollBy({ left: step, behavior: "smooth" }); });
    chips.addEventListener("scroll", tgbSimChipsArrows, { passive: true });
    chips.addEventListener("wheel", function (e) {
      const max = chips.scrollWidth - chips.clientWidth;
      if (max <= 2) return;
      const delta = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
      if (!delta) return;
      // 已经滚到边界时不拦截，交还页面正常纵向滚动
      if ((delta > 0 && chips.scrollLeft >= max - 2) || (delta < 0 && chips.scrollLeft <= 2)) return;
      e.preventDefault();
      chips.scrollLeft += delta;
    }, { passive: false });
    let dragX = 0, dragLeft = 0, dragging = false, moved = false;
    chips.addEventListener("mousedown", function (e) {
      if (e.button !== 0) return;
      dragging = true; moved = false; dragX = e.clientX; dragLeft = chips.scrollLeft;
      chips.classList.add("dragging");
    });
    document.addEventListener("mousemove", function (e) {
      if (!dragging) return;
      const dx = e.clientX - dragX;
      if (Math.abs(dx) > 4) moved = true;
      if (moved) chips.scrollLeft = dragLeft - dx;
    });
    document.addEventListener("mouseup", function () {
      if (!dragging) return;
      dragging = false; chips.classList.remove("dragging");
      if (moved) { TGB._chipsDragged = true; setTimeout(function () { TGB._chipsDragged = false; }, 80); }
    });
    window.addEventListener("resize", tgbSimChipsArrows);
    setTimeout(tgbSimChipsArrows, 0);
  }
  on("tgbSimClose", "click", function () { tgbSimSetOpen(false); });
  on("tgbSimClear", "click", function () {
    tgbSimClearTimers(); TGB.simMsgs = []; TGB.simPolls = Object.create(null); tgbSimRender();
    toast("已清空模拟聊天记录", "ok");
  });
  on("tgbSimMenuBtn", "click", function () {
    const pop = $("tgbSimMenuPop");
    if (!pop) return;
    const open = pop.dataset.open !== "1";
    pop.dataset.open = open ? "1" : "";
    tgbSimRenderMenu();
  });
  document.addEventListener("mousedown", function (e) {
    const pop = $("tgbSimMenuPop");
    if (!pop || pop.dataset.open !== "1") return;
    if (e.target.closest && (e.target.closest("#tgbSimMenuPop") || e.target.closest("#tgbSimMenuBtn"))) return;
    pop.dataset.open = "";
    pop.style.display = "none";
  });
  on("tgbSimAttachBtn", "click", function () {
    const att = $("tgbSimAttach");
    if (att) att.style.display = att.style.display === "none" ? "flex" : "none";
  });
  on("tgbSimSendBtn", "click", function () {
    const box = $("tgbSimInput");
    tgbSimSend(box ? box.value : "");
  });
  const inp = $("tgbSimInput");
  if (inp) inp.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); tgbSimSend(inp.value); }
  });
}
function tgbDur(sec) {
  sec = Math.max(0, Math.floor(Number(sec) || 0));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  const p = function (n) { return n < 10 ? "0" + n : String(n); };
  return h ? (h + "时" + p(m) + "分" + p(s) + "秒") : (m ? (m + "分" + p(s) + "秒") : (s + "秒"));
}
function tgbUpdateLogStat() {
  const el = $("tgbLogStat");
  if (!el) return;
  const b = tgbBotById(TGB.currentId);
  if (!b) { el.innerHTML = ""; return; }
  const dur = (b.enabled && b.enabled_at) ? tgbDur(Date.now() / 1000 - Number(b.enabled_at)) : "未启用";
  const fails = Math.max(0, Number(b.fail_count) || 0);
  el.innerHTML =
    '<span class="k">启用时长</span><span class="v' + (b.enabled ? " on" : "") + '">' + tgbEsc(dur) + "</span>" +
    '<span class="sep">·</span><span class="k">失败次数</span><span class="v' + (fails ? " err" : "") + '">' + fails + " 次</span>" +
    '<span class="sep">·</span><span class="k">消息</span><span class="v jump" id="tgbMsgJump" title="点击查看消息列表">' + (Number(b.msg_count) || 0) + " 条</span>";
  const jmp = $("tgbMsgJump");
  if (jmp) jmp.addEventListener("click", function () {
    const tb = $("tgbTabMsgs");
    if (tb) tb.click();
  });
}
function tgbLoadLogs(id) {
  const box = $("tgbLogsPane");
  if (!box || !id) return;
  tgbApi("/api/tgbot/logs?bot_id=" + encodeURIComponent(id) + "&limit=100").then(function (d) {
    if (!d || !d.ok) return;
    TGB.logs = d.logs || [];
    box.innerHTML = '<div class="tgb-log-stat" id="tgbLogStat"></div>' +
      (TGB.logs.length ? TGB.logs.map(function (l) {
        return '<div class="tgb-log-line"><span class="tm">' + tgbTime(l.created_at) + "</span>" +
          '<span class="dir ' + tgbEsc(l.direction) + '">' + tgbEsc(l.direction) + "</span>" +
          '<span class="msg">' + tgbEsc(l.text || l.detail || "") +
          (l.chat_id ? ' <span style="color:#667180">[' + tgbEsc(l.chat_id) + "]</span>" : "") +
          "</span></div>";
      }).join("") : '<span style="color:#838e9c">暂无运行日志</span>');
    tgbUpdateLogStat();
  });
}
/* ---------------- 消息列表未读徽标 ----------------
   按 Bot 记录「最后已读时间点」（localStorage），后台心跳用 after_ts
   只统计该时间点之后的收发消息（in/out），正在查看列表时即时标记已读。 */
function tgbMsgSeenTs(id) {
  try { return Number(localStorage.getItem("ide.tgbot.msgSeen." + (id || ""))) || 0; }
  catch (_) { return 0; }
}
function tgbMarkMsgsSeen(id, ts) {
  try { localStorage.setItem("ide.tgbot.msgSeen." + (id || ""),
    String(ts || Date.now() / 1000)); } catch (_) {}
  tgbRenderMsgBadge(0);
}
function tgbRenderMsgBadge(n) {
  n = Math.max(0, Number(n) || 0);
  TGB.msgUnread = n;
  const b = $("tgbMsgBadge");
  if (b) {
    b.textContent = n > 99 ? "99+" : String(n);
    b.style.display = n > 0 ? "" : "none";
  }
  const tab = $("tgbTabMsgs");
  if (tab) tab.classList.toggle("has-unread", n > 0);
}
function tgbRefreshMsgBadge() {
  const id = TGB.currentId;
  const bottom = $("tgbBottom");
  // 正在查看消息列表（未折叠）时由 tgbLoadMsgs 落「已读」，无需请求
  if (bottom && TGB.bottomTab === "msgs" && !bottom.classList.contains("collapsed")) {
    tgbRenderMsgBadge(0);
    return;
  }
  if (!id || !$("tgbRoot")) { tgbRenderMsgBadge(0); return; }
  tgbApi("/api/tgbot/messages?bot_id=" + encodeURIComponent(id) +
    "&limit=1&after_ts=" + encodeURIComponent(tgbMsgSeenTs(id))).then(function (d) {
    if (!d || !d.ok || TGB.currentId !== id) return;
    tgbRenderMsgBadge(Number(d.new_count) || 0);
  }).catch(function () {});
}
function tgbMsgMediaItems(r) {
  const mt = String(r.media_type || "");
  if (!mt) return [];
  const raw = String(r.media_url || "").trim();
  if (raw) {
    return raw.split(/\n+/).map(function (u) { return u.trim(); }).filter(Boolean).map(function (u) {
      return { kind: mt, src: u, thumb: "", hasThumb: false, title: r.file_name || "消息媒体" };
    });
  }
  const src = String(r.media_src || "");
  const thumbSrc = String(r.media_thumb_src || "");
  if (!src && !thumbSrc) return [];
  const hasThumb = (mt === "document" || mt === "video") && !!r.thumb_file_id && !!thumbSrc;
  return [{
    kind: mt, src: src || thumbSrc, thumb: hasThumb ? thumbSrc : "",
    hasThumb: hasThumb, title: r.file_name || "消息媒体"
  }];
}
function tgbMsgKindLabel(kind) {
  return { photo: "图片", sticker: "表情", video: "视频", document: "文件" }[kind] || "媒体";
}
function tgbMsgOneMediaHtml(it, inGrid) {
  const mt = String(it.kind || "");
  const src = String(it.src || it.thumb || "");
  if (!src) return "";
  const safeSrc = tgbEsc(src);
  const title = tgbEsc(it.title || "媒体");
  const kindLabel = tgbMsgKindLabel(mt);
  const badge = '<span class="tgb-msg-kind' + (mt === "video" ? " tgb-kind-video" : "") + '">' +
    (mt === "video" ? "▶ 视频" : kindLabel) + "</span>";
  if (mt === "photo" || mt === "sticker") {
    const isSticker = mt === "sticker";
    return '<a class="tgb-msg-media" href="' + safeSrc + '" target="_blank" rel="noopener"' +
      ' data-tgb-view="1" data-src="' + safeSrc + '" data-title="' + title + '">' +
      '<img class="tgb-msg-img' + (isSticker ? " sticker" : "") + '" src="' + safeSrc +
      '" loading="lazy" data-ifail="0" alt="' + (isSticker ? "表情" : "图片") + '">' + badge + "</a>";
  }
  if (mt === "video") {
    // 视频统一用「缩略图 / 占位 + 播放按钮 + 视频角标」展示，点击弹窗播放；
    // 列表渲染时不自动加载视频本体，避免反复请求后端与 Telegram
    if (it.hasThumb && it.thumb) {
      return '<a class="tgb-msg-media tgb-vposter" href="' + safeSrc + '" target="_blank" rel="noopener"' +
        ' data-tgb-video="1" data-src="' + safeSrc + '" data-title="' + title + '">' +
        '<img class="tgb-msg-img" src="' + tgbEsc(it.thumb) + '" loading="lazy" data-ifail="0"' +
        ' data-vposter="1" alt="视频缩略图">' +
        '<span class="tgb-msg-play">▶</span>' + badge +
        (it.title ? '<span class="tgb-msg-vname">' + title + "</span>" : "") + "</a>";
    }
    return '<a class="tgb-msg-media tgb-vnoimg" href="' + safeSrc + '" target="_blank" rel="noopener"' +
      ' data-tgb-video="1" data-src="' + safeSrc + '" data-title="' + title + '">' +
      '<span class="tgb-msg-play">▶</span>' + badge +
      (it.title ? '<span class="tgb-msg-vname">' + title + "</span>" : "") + "</a>";
  }
  if (mt === "document" && it.hasThumb && it.thumb) {
    return '<a class="tgb-msg-media" href="' + tgbEsc(it.thumb) + '" target="_blank" rel="noopener"' +
      ' data-tgb-view="1" data-src="' + tgbEsc(it.thumb) + '" data-title="' + title + ' · 文件缩略图">' +
      '<img class="tgb-msg-img" src="' + tgbEsc(it.thumb) + '" loading="lazy" data-ifail="0" alt="文件">' +
      badge + "</a>";
  }
  return "";
}
function tgbMsgMediaBlock(members) {
  let items = [];
  members.forEach(function (r) {
    items = items.concat(tgbMsgMediaItems(r));
  });
  items = items.slice(0, 12);
  const htmls = [];
  const inGrid = items.length > 1;
  items.forEach(function (it) {
    const h = tgbMsgOneMediaHtml(it, inGrid);
    if (h) htmls.push(h);
  });
  if (!htmls.length) return "";
  if (htmls.length === 1) return htmls[0];
  const n = htmls.length;
  const gridCls = n === 2 ? " n2" : (n === 3 ? " n3" : (n === 4 ? " n4" : " many"));
  return '<div class="tgb-msg-grid' + gridCls + '">' +
    htmls.map(function (h) { return '<div class="tgb-msg-grid-cell">' + h + "</div>"; }).join("") +
    "</div>";
}
function tgbMsgAlbumLabel(members) {
  const counts = {};
  let total = 0;
  members.forEach(function (r) {
    tgbMsgMediaItems(r).forEach(function (it) {
      const k = String(it.kind || "media");
      counts[k] = (counts[k] || 0) + 1;
      total++;
    });
  });
  if (total < 2) return "";
  const keys = Object.keys(counts);
  if (keys.length === 1) return tgbMsgKindLabel(keys[0]) + " ×" + counts[keys[0]];
  return "相册 · " + keys.map(function (k) {
    return tgbMsgKindLabel(k) + " ×" + counts[k];
  }).join(" + ");
}
function tgbGroupMsgs(rows) {
  const out = [];
  let i = 0;
  while (i < rows.length) {
    const r = rows[i];
    const gid = String(r.media_group_id || "");
    if (gid && String(r.media_type || "")) {
      const members = [r];
      let j = i + 1;
      while (j < rows.length) {
        const n = rows[j];
        if (String(n.media_group_id || "") !== gid) break;
        if (String(n.chat_id || "") !== String(r.chat_id || "")) break;
        if (String(n.direction || "") !== String(r.direction || "")) break;
        members.push(n);
        j++;
      }
      if (members.length > 1) {
        out.push({ album: true, head: r, rows: members.slice().reverse() });
        i = j;
        continue;
      }
    }
    out.push({ album: false, head: r, rows: [r] });
    i++;
  }
  return out;
}
function tgbMsgCloseViewer() {
  const ov = document.getElementById("tgbMsgViewer");
  if (!ov) return;
  const vid = ov.querySelector("video");
  if (vid) {
    try { vid.pause(); } catch (_) {}
    try { vid.removeAttribute("src"); if (vid.load) vid.load(); } catch (_) {}
  }
  ov.classList.remove("show");
  ov.innerHTML = "";
}
function tgbMsgOpenViewer(src, title, kind) {
  if (!src) return;
  let ov = document.getElementById("tgbMsgViewer");
  if (!ov) {
    ov = document.createElement("div");
    ov.id = "tgbMsgViewer";
    ov.className = "tgb-img-viewer";
    document.body.appendChild(ov);
  }
  const isVid = kind === "video";
  ov.innerHTML = '<span class="tgb-imv-title">' + tgbEsc(title || (isVid ? "视频播放" : "图片预览")) + "</span>" +
    '<button type="button" class="tgb-imv-x" title="关闭" aria-label="关闭">×</button>' +
    '<span class="tgb-imv-tip">点击空白处 / × / Esc 关闭</span>' +
    (isVid
      ? '<video class="tgb-imv-vid" controls autoplay playsinline src="' + tgbEsc(src) + '"></video>'
      : '<img class="tgb-imv-img" src="' + tgbEsc(src) + '" alt="预览">');
  const bx = ov.querySelector(".tgb-imv-x");
  if (bx) bx.onclick = function (ev) {
    if (ev) { ev.preventDefault(); ev.stopPropagation(); }
    tgbMsgCloseViewer();
  };
  ov.classList.add("show");
}
function tgbBindMsgMediaEvents() {
  if (window.__tgbMsgMediaEvt) return;
  window.__tgbMsgMediaEvt = 1;
  document.addEventListener("error", function (e) {
    const t = e.target;
    if (!t || !t.classList) return;
    if (t.classList.contains("tgb-imv-vid")) {
      const ov = document.getElementById("tgbMsgViewer");
      const err = document.createElement("div");
      err.className = "tgb-imv-err";
      err.textContent = "视频无法在线播放（可能超过 20MB、已过期或网络超时）";
      if (ov && t.parentNode) t.parentNode.replaceChild(err, t);
      return;
    }
    if (t.classList.contains("tgb-msg-vid")) {
      if (t.getAttribute("data-vfail") === "1") return;
      t.setAttribute("data-vfail", "1");
      const poster = t.getAttribute("poster") || "";
      const html = poster
        ? '<a class="tgb-msg-media tgb-vid-fail" data-tgb-view="1" data-src="' + tgbEsc(poster) +
          '" data-title="视频缩略图（原视频无法在线播放）"><img class="tgb-msg-img" src="' +
          tgbEsc(poster) + '" alt="视频缩略图"><span class="tgb-msg-kind tgb-kind-video">▶ 视频</span>' +
          '<span class="tgb-vid-note">视频无法在线播放（可能超过 20MB 或已过期）</span></a>'
        : '<div class="tgb-msg-media-missing">视频无法在线播放（可能超过 20MB 或已过期）</div>';
      const tmp = document.createElement("div");
      tmp.innerHTML = html;
      const node = tmp.firstChild;
      const wrap = t.parentNode;
      const holder = (wrap && wrap.classList && wrap.classList.contains("tgb-msg-vwrap")) ? wrap : t;
      if (node && holder.parentNode) holder.parentNode.replaceChild(node, holder);
      return;
    }
    if (t.classList.contains("tgb-msg-img")) {
      if (t.getAttribute("data-ifail") === "1") return;
      t.setAttribute("data-ifail", "1");
      if (t.getAttribute("data-vposter") === "1") {
        // 视频缩略图加载失败：保留视频格子与角标，改为可点击播放的占位
        const a = t.closest ? t.closest("[data-tgb-video]") : null;
        if (a) {
          a.classList.add("tgb-vnoimg");
          if (t.parentNode) t.parentNode.removeChild(t);
          return;
        }
      }
      const tb = t.parentNode;
      if (tb && tb.parentNode) {
        const miss = document.createElement("div");
        miss.className = "tgb-msg-media-missing";
        miss.textContent = "图片无法加载（可能已过期、超过大小限制或网络超时）";
        tb.parentNode.replaceChild(miss, tb);
      }
    }
  }, true);
  // 预览弹窗关闭：用 window 捕获阶段接管，避免被页面其他全局点击/拖拽处理拦截
  const viewerCloseHandler = function (e) {
    const ov = document.getElementById("tgbMsgViewer");
    if (!ov || !ov.classList.contains("show")) return;
    const t = e.target;
    const x = t && t.closest ? t.closest(".tgb-imv-x") : null;
    if (x) {
      e.preventDefault();
      e.stopPropagation();
      tgbMsgCloseViewer();
      return;
    }
    if (t === ov) {
      e.preventDefault();
      tgbMsgCloseViewer();
      return;
    }
    const tag = t && t.tagName;
    if (tag && tag !== "IMG" && tag !== "VIDEO") {
      e.preventDefault();
      e.stopPropagation();
      tgbMsgCloseViewer();
    }
  };
  window.addEventListener("click", viewerCloseHandler, true);
  document.addEventListener("click", function (e) {
    if (e.target && e.target.closest && e.target.closest(".tgb-imv-x")) return;
    const a = e.target && e.target.closest
      ? e.target.closest("[data-tgb-video],[data-tgb-view]") : null;
    if (!a) return;
    e.preventDefault();
    const src = a.getAttribute("data-src") || "";
    const title = a.getAttribute("data-title") || "";
    if (a.hasAttribute("data-tgb-video")) tgbMsgOpenViewer(src, title, "video");
    else tgbMsgOpenViewer(src, title, "image");
  });
  window.addEventListener("keydown", function (e) {
    if (e.key !== "Escape") return;
    const ov = document.getElementById("tgbMsgViewer");
    if (ov && ov.classList.contains("show")) {
      e.preventDefault();
      tgbMsgCloseViewer();
    }
  }, true);
}
function tgbMsgChatHtml(r) {
  const cid = String(r.chat_id || "");
  if (!cid) return "";
  const ct = String(r.chat_type || "").toLowerCase();
  let label = "";
  if (ct === "private") label = "私聊消息";
  else if (ct === "channel") label = "频道消息";
  else if (ct === "group" || ct === "supergroup") label = "群消息";
  else if (cid.charAt(0) === "-") label = "群消息";
  else label = "私聊消息";
  const title = String(r.chat_title || "").trim();
  const shown = label + (title ? " " + title : "") + " (" + cid + ")";
  return '<span class="cid tgb-msg-chat" title="Chat ID：' + tgbEsc(cid) + '">' +
    tgbEsc(shown) + "</span>";
}
function tgbMsgUserHtml(r) {
  const uid = String(r.user_id || "");
  const name = String(r.user_name || "");
  const un = String(r.username || "");
  if (!uid && !name && !un) return "";
  let who = name || "";
  if (un) who = who ? (who + " @" + un) : ("@" + un);
  return '<span class="tgb-msg-user" title="用户 ID：' + tgbEsc(uid) + '">用户 ' +
    tgbEsc(who || uid) + (uid ? " (ID: " + tgbEsc(uid) + ")" : "") + "</span>";
}
function tgbMsgForwardHtml(r) {
  const f = String(r.forward_from || "").trim();
  if (!f) return "";
  return '<span class="tgb-msg-fwd" title="转发消息，来源：' + tgbEsc(f) + '">↪ 转发自：' +
    tgbEsc(f) + "</span>";
}
function tgbLoadMsgs(id) {
  const box = $("tgbMsgsPane");
  if (!box || !id) return;
  const params = "?bot_id=" + encodeURIComponent(id) + "&limit=150" +
    (TGB.msgDirection ? "&direction=" + encodeURIComponent(TGB.msgDirection) : "") +
    (TGB.msgQuery ? "&q=" + encodeURIComponent(TGB.msgQuery) : "");
  tgbApi("/api/tgbot/messages" + params).then(function (d) {
    if (!d || !d.ok) {
      box.innerHTML = '<div style="color:#fb7185">' + tgbEsc(tgbErr(d && d.error, "加载消息列表失败")) + "</div>";
      return;
    }
    const rows = d.messages || [];
    const bar = '<div class="tgb-msg-bar">' +
      '<span class="tgb-msg-count">共 <b>' + rows.length + "</b> 条消息</span>" +
      '<select id="tgbMsgDir" title="按收发方向筛选">' +
        '<option value="">全部方向</option>' +
        '<option value="in"' + (TGB.msgDirection === "in" ? " selected" : "") + ">⇦ 收到</option>" +
        '<option value="out"' + (TGB.msgDirection === "out" ? " selected" : "") + ">⇧ 发出</option>" +
      "</select>" +
      '<input id="tgbMsgQ" type="text" placeholder="搜索消息内容 / Chat ID…" value="' + tgbEsc(TGB.msgQuery) + '">' +
      '<button class="tgb-btn" id="tgbMsgRefresh" title="刷新消息列表"><i class="bi bi-arrow-clockwise"></i> 刷新</button>' +
      '<button class="tgb-btn danger" id="tgbMsgClear" title="仅清空收发消息，保留系统运行日志"><i class="bi bi-trash"></i> 清空消息</button>' +
      "</div>";
    tgbBindMsgMediaEvents();
    const phRe = /^\[(图片|视频|文件|音频|语音|表情)\]$/;
    const groups = tgbGroupMsgs(rows);
    const list = rows.length ? groups.map(function (g) {
      const r = g.head;
      const isIn = r.direction === "in";
      const mediaHtml = tgbMsgMediaBlock(g.rows);
      const albLabel = tgbMsgAlbumLabel(g.rows);
      const texts = [];
      g.rows.forEach(function (m) {
        const t = String(m.text || "").trim();
        if (!t) return;
        if (mediaHtml && phRe.test(t)) return;
        if (texts.indexOf(t) < 0) texts.push(t);
      });
      const bodyHtml = texts.length
        ? '<div class="tgb-msg-body">' + texts.map(function (t) { return tgbEsc(t); }).join("\n") + "</div>"
        : "";
      return '<div class="tgb-msg-item ' + (isIn ? "in" : "out") + '">' +
        '<div class="tgb-msg-hd">' +
          '<span class="dir">' + (isIn ? "⇦ 收到" : "⇧ 发出") + "</span>" +
          '<span class="tm">' + tgbTime(r.created_at) + "</span>" +
          tgbMsgChatHtml(r) +
          tgbMsgUserHtml(r) +
          tgbMsgForwardHtml(r) +
          (albLabel ? '<span class="tgb-msg-alb">' + tgbEsc(albLabel) + "</span>" : "") +
          '<span class="src">' + tgbEsc(r.detail || "") + "</span>" +
        "</div>" +
        mediaHtml + bodyHtml +
      "</div>";
    }).join("") : '<div class="tgb-msg-empty">暂无收发消息：启用 Bot 后通过 Telegram 对话，或在测试区点「真实发送」即可看到消息。</div>';
    box.innerHTML = bar + '<div class="tgb-msg-list">' + list + "</div>";
    // 正在看消息列表：以最新一条的时间点落「已读」，清掉右上角未读徽标
    if (TGB.bottomTab === "msgs" && TGB.currentId === id) {
      tgbMarkMsgsSeen(id, rows.length ? Number(rows[0].created_at) || 0 : Date.now() / 1000);
    }

    const sel = $("tgbMsgDir");
    if (sel) sel.addEventListener("change", function () {
      TGB.msgDirection = sel.value; tgbLoadMsgs(id);
    });
    const q = $("tgbMsgQ");
    if (q) {
      let tm = null;
      q.addEventListener("input", function () {
        clearTimeout(tm);
        tm = setTimeout(function () {
          TGB.msgQuery = q.value.trim();
          const pos = q.selectionStart;
          tgbLoadMsgs(id);
          const q2 = $("tgbMsgQ");
          if (q2) { q2.focus(); try { q2.setSelectionRange(pos, pos); } catch (_) {} }
        }, 320);
      });
    }
    const rf = $("tgbMsgRefresh");
    if (rf) rf.addEventListener("click", function () { tgbLoadMsgs(id); });
    const cl = $("tgbMsgClear");
    if (cl) cl.addEventListener("click", function () {
      const doClear = function () {
        tgbApi("/api/tgbot/messages?bot_id=" + encodeURIComponent(id), {}, "DELETE").then(function (res) {
          if (!res || !res.ok) { toast(tgbErr(res && res.error, "清空消息失败"), "err"); return; }
          toast("已清空 " + (res.deleted || 0) + " 条消息，系统运行日志已保留", "ok");
          tgbLoadMsgs(id);
          if (TGB.bottomTab === "logs") tgbLoadLogs(id);
        });
      };
      if (typeof uiConfirm === "function") {
        uiConfirm("清空消息列表", "仅清空当前 Bot 的收发消息，运行日志会保留。确定继续吗？", doClear);
      } else doClear();
    });
  });
}
function tgbLoadSaved(id) {
  const box = $("tgbSavedPane");
  if (!box || !id) return;
  tgbApi("/api/tgbot/saved?bot_id=" + encodeURIComponent(id) + "&limit=100").then(function (d) {
    if (!d || !d.ok) {
      box.innerHTML = '<div style="color:#fb7185">' + tgbEsc(tgbErr(d && d.error, "加载保存记录失败")) + "</div>";
      return;
    }
    const rows = d.saved || [];
    const kinds = {
      user_message: { name: "用户消息", color: "#38bdf8" },
      custom: { name: "自定义", color: "#a78bfa" },
      database: { name: "数据库", color: "#22d3ee" },
    };
    box.innerHTML = '<div style="display:flex;align-items:center;gap:8px;margin-bottom:6px">' +
      '<span style="color:#8bc6f5">共 ' + rows.length + " 条保存记录</span>" +
      '<button class="tgb-btn" id="tgbSavedRefresh" style="padding:1px 8px;font-size:11px"><i class="bi bi-arrow-clockwise"></i> 刷新</button></div>' +
      (rows.length ? rows.map(function (r) {
        const k = kinds[r.kind] || { name: r.kind || "记录", color: "#94a3b8" };
        let isDry = false;
        try { isDry = JSON.parse(r.extra || "{}").dry_run === true; } catch (_) {}
        return '<div class="tgb-log-line"><span class="tm">' + tgbTime(r.created_at) + "</span>" +
          '<span style="color:' + k.color + ';font-weight:600;min-width:56px">' + tgbEsc(k.name) + "</span>" +
          (isDry ? '<span class="tgb-saved-dry" title="推演产生（非真实 Telegram 消息）">推演</span>' : "") +
          '<span class="msg">' + (r.tag ? '<b style="color:#a5b4fc">[' + tgbEsc(r.tag) + "]</b> " : "") +
          tgbEsc(r.content || "") + (r.target ? ' <span style="color:#667180">→ ' + tgbEsc(r.target) + "</span>" : "") +
          (r.chat_id ? ' <span style="color:#667180">[' + tgbEsc(r.chat_id) + "]</span>" : "") +
          "</span></div>";
      }).join("") : '<span style="color:#838e9c">暂无保存记录：把「保存用户消息 / 自定义保存信息 / 数据库保存信息」卡片拖入画布并点「推演」或「真实发送」即可落库。</span>');
    const rf = $("tgbSavedRefresh");
    if (rf) rf.addEventListener("click", function () { tgbLoadSaved(id); });
  });
}

function tgbUsersTab() {
  if (!TGB.usersTab) TGB.usersTab = "users";
  return TGB.usersTab;
}
function tgbUserOpBtn(op, uid, fn, un, label, cls) {
  return '<button class="tgb-user-op' + (cls ? " " + cls : "") +
    '" data-uop="' + op + '" data-uid="' + tgbEsc(uid || "") +
    '" data-fn="' + tgbEsc(fn || "") + '" data-un="' + tgbEsc(un || "") +
    '" title="' + tgbEsc(label) + '">' + tgbEsc(label) + "</button>";
}
function tgbUserManage(botId, op, uid, fn, un, anchor) {
  const who = (fn || un || uid || "该用户") + "（ID: " + uid + "）";
  const cfgs = {
    set_admin:    { title: "设为管理员", msg: "确认将 " + who + " 设为本 Bot 管理员？将拥有管理员权限。", okText: "确认设置" },
    remove_admin: { title: "取消管理员", msg: "确认取消 " + who + " 的管理员权限？", okText: "确认取消" },
    set_block:    { title: "拉黑用户", msg: "确认将 " + who + " 加入黑名单？拉黑后其发送的消息会被忽略。", okText: "确认拉黑", danger: true },
    remove_block: { title: "解除拉黑", msg: "确认将 " + who + " 移出黑名单并恢复正常？", okText: "确认解封" }
  };
  const cfg = cfgs[op] || { title: "确认操作", msg: "确认对 " + who + " 执行该操作？", okText: "确定" };
  let ask;
  if (anchor && typeof window.uiConfirmPop === "function") {
    // 默认贴着触发按钮弹出（下方空间不足时自动改到按钮上方）
    ask = window.uiConfirmPop(anchor, cfg);
    // 抬高层级，避免被右下角桌宠悬浮球（#deskie，z-index 9600）遮挡
    const popEl = document.getElementById("uiPopConfirm");
    if (popEl) popEl.style.zIndex = "99999";
  } else {
    ask = Promise.resolve(true);
  }
  ask.then(function (yes) {
    if (!yes) return;
    tgbApi("/api/tgbot/users/manage", {
      bot_id: botId, op: op, user_id: uid, first_name: fn || "", username: un || ""
    }, "POST").then(function (d) {
      if (!d || !d.ok) { toast((d && d.error) || "操作失败", "err"); return; }
      toast("已更新", "ok");
      tgbLoadUsers(botId);
    });
  });
}
function tgbLoadUsers(id) {
  const box = $("tgbUsersPane");
  if (!box || !id) return;
  tgbApi("/api/tgbot/users?bot_id=" + encodeURIComponent(id) + "&limit=200").then(function (d) {
    if (!d || !d.ok) {
      box.innerHTML = '<div style="color:#fb7185">' + tgbEsc(tgbErr(d && d.error, "加载用户列表失败")) + "</div>";
      return;
    }
    const rows = d.users || [];
    const admins = d.admins || [];
    const blocks = d.blocks || [];
    const tab = tgbUsersTab();
    const adminSet = new Set(admins.map(function (a) { return String(a.user_id); }));
    const blockSet = new Set(blocks.map(function (b) { return String(b.user_id); }));
    const typeCn = { private: "私聊", group: "群聊", supergroup: "群聊", channel: "频道" };
    const tabs = '<div class="tgb-user-tabs">' +
      '<button class="tgb-user-tab' + (tab === "users" ? " active" : "") + '" data-ut="users">👥 全部用户 (' + (d.total || rows.length) + ')</button>' +
      '<button class="tgb-user-tab' + (tab === "admins" ? " active" : "") + '" data-ut="admins">🛡 管理员 (' + admins.length + ')</button>' +
      '<button class="tgb-user-tab' + (tab === "blocks" ? " active" : "") + '" data-ut="blocks">⛔ 黑名单 (' + blocks.length + ')</button>' +
      '<span class="sp"></span>' +
      '<button class="tgb-user-tab" id="tgbUsersRefresh"><i class="bi bi-arrow-clockwise"></i> 刷新</button></div>';
    let body = "";
    if (tab === "admins") {
      const hd = '<div class="tgb-user-row cols-adm tgb-user-hd">' +
        '<span>管理员</span><span>ID</span><span>用户名</span><span>添加时间</span><span>操作</span></div>';
      const list = admins.map(function (a) {
        const uu = String(a.user_id || "");
        const nm = a.first_name || a.username || uu;
        return '<div class="tgb-user-row cols-adm" title="ID ' + tgbEsc(uu) + '">' +
          '<span><b>🛡 ' + tgbEsc(nm) + "</b></span>" +
          '<span style="color:#667180">' + tgbEsc(uu) + "</span>" +
          '<span>' + (a.username ? "@" + tgbEsc(a.username) : "-") + "</span>" +
          '<span style="color:#667180">' + tgbTime(a.added_at) + "</span>" +
          '<span class="tgb-user-ops">' +
            tgbUserOpBtn("remove_admin", uu, a.first_name, a.username, "➖ 移除", "on") +
            (blockSet.has(uu) ? tgbUserOpBtn("remove_block", uu, a.first_name, a.username, "✅ 解封", "safe") :
              tgbUserOpBtn("set_block", uu, a.first_name, a.username, "⛔ 拉黑", "danger")) +
          "</span></div>";
      }).join("");
      body = admins.length ? hd + '<div class="tgb-user-list scroll-thin">' + list + "</div>"
        : '<span style="color:#838e9c">暂无管理员：在「全部用户」里点「⭐ 设管理员」即可添加。</span>';
    } else if (tab === "blocks") {
      const hd = '<div class="tgb-user-row cols-blk tgb-user-hd">' +
        '<span>黑名单用户</span><span>ID</span><span>用户名</span><span>原因</span><span>拉黑时间</span><span>操作</span></div>';
      const list = blocks.map(function (b) {
        const uu = String(b.user_id || "");
        const nm = b.first_name || b.username || uu;
        return '<div class="tgb-user-row cols-blk" title="ID ' + tgbEsc(uu) + '">' +
          '<span><b>⛔ ' + tgbEsc(nm) + "</b></span>" +
          '<span style="color:#667180">' + tgbEsc(uu) + "</span>" +
          '<span>' + (b.username ? "@" + tgbEsc(b.username) : "-") + "</span>" +
          '<span class="tgb-user-txt">' + tgbEsc(b.reason || "-") + "</span>" +
          '<span style="color:#667180">' + tgbTime(b.added_at) + "</span>" +
          '<span class="tgb-user-ops">' +
            tgbUserOpBtn("remove_block", uu, b.first_name, b.username, "✅ 解封", "safe") +
            (adminSet.has(uu) ? tgbUserOpBtn("remove_admin", uu, b.first_name, b.username, "➖ 取消管理员", "on") :
              tgbUserOpBtn("set_admin", uu, b.first_name, b.username, "⭐ 设管理员", "")) +
          "</span></div>";
      }).join("");
      body = blocks.length ? hd + '<div class="tgb-user-list scroll-thin">' + list + "</div>"
        : '<span style="color:#838e9c">暂无黑名单：在「全部用户」里点「⛔ 拉黑」即可拉黑。</span>';
    } else {
      const hd = '<div class="tgb-user-row cols-all tgb-user-hd">' +
        '<span>用户</span><span>ID</span><span>聊天</span><span>次数</span>' +
        '<span>最近操作</span><span>最近内容</span><span>最后活跃</span><span>操作</span></div>';
      const list = rows.map(function (u) {
        const uu = String(u.user_id || "");
        const nm = u.first_name || u.username || uu;
        const ct = typeCn[u.chat_type] || (u.chat_type || "");
        return '<div class="tgb-user-row cols-all" title="ID ' + tgbEsc(uu) +
          ' · 首次活跃 ' + tgbTime(u.first_seen) + '">' +
          '<span><b>' + tgbEsc(nm) + "</b>" + (u.username ? ' <i style="color:#667180">@' + tgbEsc(u.username) + "</i>" : "") + "</span>" +
          '<span style="color:#667180">' + tgbEsc(uu) + "</span>" +
          '<span>' + tgbEsc(ct) + ' <i style="color:#667180">' + tgbEsc(u.chat_id || "") + "</i></span>" +
          '<span style="color:#8bc6f5;font-weight:600">' + u.msg_count + "</span>" +
          '<span style="color:#34d399">' + tgbEsc(u.last_action || "") + "</span>" +
          '<span class="tgb-user-txt">' + tgbEsc(u.last_text || "") + "</span>" +
          '<span style="color:#667180;flex:none">' + tgbTime(u.last_seen) + "</span>" +
          '<span class="tgb-user-ops">' +
            (adminSet.has(uu) ? tgbUserOpBtn("remove_admin", uu, u.first_name, u.username, "🛡 取消", "on") :
              tgbUserOpBtn("set_admin", uu, u.first_name, u.username, "⭐ 管理员", "")) +
            (blockSet.has(uu) ? tgbUserOpBtn("remove_block", uu, u.first_name, u.username, "✅ 解封", "safe") :
              tgbUserOpBtn("set_block", uu, u.first_name, u.username, "⛔ 拉黑", "danger")) +
          "</span></div>";
      }).join("");
      body = rows.length ? hd +
        '<div class="tgb-user-list scroll-thin">' + list + "</div>" +
        (d.total > rows.length ? '<span style="color:#667180;font-size:11px">仅显示最近活跃的 ' + rows.length + " 位，共 " + d.total + " 位</span>" : "")
        : '<span style="color:#838e9c">暂无用户：重启服务后，真实用户向 Bot 发消息 / 点按钮即自动登记。</span>';
    }
    box.innerHTML = tabs + body;
    box.querySelectorAll("[data-ut]").forEach(function (b) {
      b.addEventListener("click", function () { TGB.usersTab = b.getAttribute("data-ut"); tgbLoadUsers(id); });
    });
    const rf = $("tgbUsersRefresh");
    if (rf) rf.addEventListener("click", function () { tgbLoadUsers(id); });
    box.querySelectorAll("[data-uop]").forEach(function (b) {
      b.addEventListener("click", function () {
        tgbUserManage(id, b.getAttribute("data-uop"), b.getAttribute("data-uid"),
                      b.getAttribute("data-fn"), b.getAttribute("data-un"), b);
      });
    });
  });
}

/* ---------------- Bot 独立库自定义数据表：表清单 / 表单选项 / 新建弹窗 ---------------- */
function tgbBotTableNames() {
  const out = ["tgbot_saved"];
  (TGB.botTables || []).forEach(function (t) {
    const n = String((t && t.name) || "");
    if (n && out.indexOf(n) < 0 && !/^(tgbot_|sqlite_)/i.test(n)) out.push(n);
  });
  return out;
}
function tgbBotTableInfo(name) {
  const n = String(name || "");
  return (TGB.botTables || []).filter(function (t) { return t && t.name === n; })[0] || null;
}
function tgbBotTableOptionsHtml(cur) {
  const list = tgbBotTableNames();
  const c = String(cur == null || cur === "" ? "tgbot_saved" : cur);
  const rowsOf = {};
  (TGB.botTables || []).forEach(function (t) { if (t && t.name) rowsOf[t.name] = t.rows; });
  let html = list.map(function (n) {
    const label = n === "tgbot_saved"
      ? "tgbot_saved（内置保存记录表）"
      : n + (rowsOf[n] != null ? "（" + rowsOf[n] + " 行）" : "");
    return '<option value="' + tgbEsc(n) + '"' + (n === c ? " selected" : "") + ">" + tgbEsc(label) + "</option>";
  }).join("");
  if (c && list.indexOf(c) < 0) {
    html += '<option value="' + tgbEsc(c) + '" selected>' + tgbEsc(c) + "（表不存在，请新建）</option>";
  }
  return html;
}
function tgbBotTableDatalistHtml() {
  return tgbBotTableNames().map(function (n) {
    return '<option value="' + tgbEsc(n) + '"></option>';
  }).join("");
}
function tgbLoadBotTables(botId, cb) {
  const bid = String(botId || "");
  if (!bid) {
    TGB.botTables = []; TGB.botTablesBot = "";
    if (cb) cb([]);
    return Promise.resolve([]);
  }
  return tgbApi("/api/tgbot/botdb/tables?bot_id=" + encodeURIComponent(bid)).then(function (d) {
    const curBot = TGB.currentId || (TGB.draft && TGB.draft.id) || "";
    if (curBot && curBot !== bid) return TGB.botTables || [];
    TGB.botTables = (d && d.ok && Array.isArray(d.tables)) ? d.tables : [];
    TGB.botTablesBot = bid;
    tgbRefreshBotTableControls();
    if (cb) cb(TGB.botTables);
    return TGB.botTables;
  }).catch(function () {
    if (cb) cb(TGB.botTables || []);
    return TGB.botTables || [];
  });
}
/* 刷新表单里的「目标数据表」下拉 / 数据表候选（新建数据表、删表、切 Bot 后调用，不重建整个表单） */
function tgbRefreshBotTableControls() {
  [$("tgbInspector"), $("tgbNodeFloat")].forEach(function (root) {
    if (!root) return;
    root.querySelectorAll('select[data-k="table"][data-bot-tables="1"]').forEach(function (sel) {
      const cur = sel.value;
      sel.innerHTML = tgbBotTableOptionsHtml(cur);
      if (cur) sel.value = cur;
    });
    root.querySelectorAll("datalist[data-bot-tables-dl]").forEach(function (dl) {
      dl.innerHTML = tgbBotTableDatalistHtml();
    });
  });
  tgbNfPreviewRefresh();
}
function tgbTblColRowHtml(name, type, pk, notnull) {
  const types = [["TEXT", "文本 TEXT"], ["INTEGER", "整数 INTEGER"], ["REAL", "小数 REAL"],
    ["BLOB", "二进制 BLOB"], ["NUMERIC", "数值 NUMERIC"]];
  const tp = String(type || "TEXT").toUpperCase();
  return '<div class="tgb-tbl-col">' +
    '<input class="tgb-tbl-c-nm" type="text" placeholder="字段名，如 content" value="' + tgbEsc(name || "") + '">' +
    '<select class="tgb-tbl-c-tp">' + types.map(function (x) {
      return '<option value="' + x[0] + '"' + (x[0] === tp ? " selected" : "") + ">" + x[1] + "</option>";
    }).join("") + "</select>" +
    '<label class="tgb-tbl-ck" title="主键"><input type="checkbox" class="tgb-tbl-c-pk"' + (pk ? " checked" : "") + "></label>" +
    '<label class="tgb-tbl-ck" title="非空"><input type="checkbox" class="tgb-tbl-c-nn"' + (notnull ? " checked" : "") + "></label>" +
    '<button type="button" class="tgb-tbl-c-del" title="移除字段"><i class="bi bi-x-lg"></i></button>' +
    "</div>";
}
/* 创建数据表卡片：字段定义解析（兼容 JSON 数组 / 对象与旧版每行「字段名 类型」文本） */
function tgbCtParseColumns(raw) {
  if (Array.isArray(raw)) {
    return raw.filter(function (x) { return x && typeof x === "object"; }).map(function (x) {
      return { name: String(x.name || ""), type: String(x.type || "TEXT").toUpperCase(),
               pk: !!x.pk, notnull: !!(x.notnull || x.not_null) };
    });
  }
  const s = String(raw == null ? "" : raw).trim();
  if (!s) return [];
  if (s.charAt(0) === "[" || s.charAt(0) === "{") {
    try {
      const o = JSON.parse(s);
      if (Array.isArray(o)) return tgbCtParseColumns(o);
      if (o && typeof o === "object") {
        return Object.keys(o).map(function (k) {
          const v = o[k];
          if (v && typeof v === "object") {
            return { name: String(k), type: String(v.type || "TEXT").toUpperCase(),
                     pk: !!v.pk, notnull: !!(v.notnull || v.not_null) };
          }
          return { name: String(k), type: String(v || "TEXT").toUpperCase(), pk: false, notnull: false };
        });
      }
    } catch (_) {}
  }
  const out = [];
  s.replace(/\r/g, "").split("\n").forEach(function (line) {
    line = line.trim();
    if (!line || line.charAt(0) === "#") return;
    const parts = line.split(/[\s,，:：]+/).filter(Boolean);
    if (!parts.length) return;
    let tp = "TEXT", pk = false, notnull = false;
    parts.slice(1).forEach(function (tok) {
      const up = tok.toUpperCase();
      if (/^(TEXT|INTEGER|REAL|BLOB|NUMERIC)$/.test(up)) tp = up;
      else if (/^(PK|PRIMARY|PRIMARYKEY|主键)$/.test(up)) pk = true;
      else if (/^(NOTNULL|NOT|NULL|NN|非空)$/.test(up)) notnull = true;
      else if (/^(INT|BIGINT|SMALLINT|TINYINT)/.test(up)) tp = "INTEGER";
      else if (/^(FLOAT|DOUBLE|DECIMAL|REAL|NUM)/.test(up)) tp = "REAL";
      else if (/^(BOOL|BIT)/.test(up)) tp = "INTEGER";
      else if (/^(BLOB|BINARY)/.test(up)) tp = "BLOB";
      else if (/^(VARCHAR|CHAR|TEXT|STR|DATE|TIME|JSON)/.test(up)) tp = "TEXT";
    });
    out.push({ name: parts[0], type: tp, pk: pk, notnull: notnull });
  });
  return out;
}
/* 从表单表格中读取字段行并序列化为 JSON 字符串 */
function tgbCtSerialize(root) {
  const rows = [];
  root.querySelectorAll("[data-ct-cols] [data-ct-rows] .tgb-tbl-col").forEach(function (r) {
    const nm = String((r.querySelector(".tgb-tbl-c-nm") || {}).value || "").trim();
    rows.push({
      name: nm,
      type: String((r.querySelector(".tgb-tbl-c-tp") || {}).value || "TEXT"),
      pk: !!((r.querySelector(".tgb-tbl-c-pk") || {}).checked),
      notnull: !!((r.querySelector(".tgb-tbl-c-nn") || {}).checked)
    });
  });
  return JSON.stringify(rows);
}
/* 把表格里的改动写回隐藏的 data-k="columns" 字段，复用节点表单的统一同步逻辑 */
function tgbCtApply(root, markDirty) {
  const hidden = root.querySelector('input[data-k="columns"]');
  if (!hidden) return;
  const next = tgbCtSerialize(root);
  if (hidden.value !== next) {
    hidden.value = next;
    hidden.dispatchEvent(new Event("input", { bubbles: true }));
  }
  if (markDirty) { tgbRenderCanvas(); tgbMarkDirty(); }
}
/* 悬浮框 / 侧栏属性面板双向同步时，按对方隐藏字段的 JSON 重建表格行 */
function tgbCtSyncPeer(peer) {
  if (!peer) return;
  peer.querySelectorAll("[data-ct-cols]").forEach(function (box) {
    const field = box.closest(".tgb-field") || peer;
    const hidden = field.querySelector('input[data-k="columns"]');
    const rowsBox = box.querySelector("[data-ct-rows]");
    if (!hidden || !rowsBox) return;
    let cols = tgbCtParseColumns(hidden.value);
    if (!cols.length) cols = [{ name: "", type: "TEXT", pk: false, notnull: false }];
    rowsBox.innerHTML = cols.map(function (c) {
      return tgbTblColRowHtml(c.name, c.type, c.pk, c.notnull);
    }).join("");
  });
}
/* 创建数据表卡片的「字段定义」表格控件（隐藏 input 作为 data-k 值载体） */
function tgbCtColsFieldHtml(n, f) {
  const p = n.params || {};
  const raw = p[f.key] == null || p[f.key] === "" ? (f.value || "") : p[f.key];
  let cols = tgbCtParseColumns(raw);
  if (!cols.length) cols = [{ name: "", type: "TEXT", pk: false, notnull: false }];
  return '<input type="hidden" data-k="' + tgbEsc(f.key) + '" value="' +
    tgbEsc(JSON.stringify(cols)) + '">' +
    '<div class="tgb-ct-cols" data-ct-cols="1">' +
      '<div class="tgb-tbl-cols-hd"><span>字段名</span><span>类型</span><span>主键</span><span>非空</span><span></span></div>' +
      '<div class="tgb-tbl-cols" data-ct-rows="1">' + cols.map(function (c) {
        return tgbTblColRowHtml(c.name, c.type, c.pk, c.notnull);
      }).join("") + "</div>" +
      '<button type="button" class="tgb-btn" data-ct-add="1"><i class="bi bi-plus-lg"></i> 添加字段</button>' +
    "</div>";
}
/* 弹窗打开期间：给 body 下其余顶层容器加 inert，禁止点击 / 聚焦 / 键盘操作后面的界面；返回恢复函数 */
function tgbOverlayInert(ov) {
  const list = [];
  const body = document.body;
  if (!body) return function () {};
  const kids = body.children;
  for (let i = 0; i < kids.length; i++) {
    const el = kids[i];
    if (el === ov || !el.tagName) continue;
    /* 自定义下拉菜单是全局挂 body 的懒加载浮层（首次打开后常驻），弹窗内还要用它，不能 inert */
    if (el.id === "cselectMenu") continue;
    const tag = el.tagName;
    if (tag === "SCRIPT" || tag === "STYLE" || tag === "LINK" || tag === "TEMPLATE") continue;
    if (el.hasAttribute("inert")) continue;
    el.setAttribute("inert", "");
    list.push(el);
  }
  return function () {
    for (let i = 0; i < list.length; i++) {
      try { list[i].removeAttribute("inert"); } catch (e) { /* 节点可能已移除 */ }
    }
  };
}
/* 弹窗关闭后短暂铺一层透明拦截层：吃掉紧随其后的点击 / 滚轮，
   避免「遮罩上按下 → 弹窗关闭 → 鼠标松开落在后面按钮上」的点击穿透 */
function tgbClickThroughGuard(ms) {
  const old = document.getElementById("tgbClickGuard");
  if (old && old.parentNode) old.parentNode.removeChild(old);
  const g = document.createElement("div");
  g.id = "tgbClickGuard";
  g.className = "tgb-click-guard";
  const eat = function (e) { e.preventDefault(); e.stopPropagation(); };
  g.addEventListener("mousedown", eat, true);
  g.addEventListener("mouseup", eat, true);
  g.addEventListener("click", eat, true);
  g.addEventListener("dblclick", eat, true);
  g.addEventListener("touchstart", eat, true);
  g.addEventListener("touchend", eat, true);
  g.addEventListener("wheel", eat, { capture: true, passive: false });
  (document.body || document.documentElement).appendChild(g);
  setTimeout(function () {
    if (g.parentNode) g.parentNode.removeChild(g);
  }, ms || 350);
}
/* 新建数据表弹窗：在 Bot 独立库创建固定字段表（数据库管理页与保存类节点表单共用） */
function tgbTableCreateModal(onDone) {
  const old = $("tgbTblModal");
  if (old) {
    if (typeof old._tgbClose === "function") old._tgbClose();
    else if (old.parentNode) old.parentNode.removeChild(old);
  }
  const staleGuard = document.getElementById("tgbClickGuard");
  if (staleGuard && staleGuard.parentNode) staleGuard.parentNode.removeChild(staleGuard);
  const openedAt = Date.now();
  const bid = TGB.currentId || (TGB.draft && TGB.draft.id) || "";
  if (!bid) { toast("请先选择 / 保存一个 Bot", "err"); return; }
  const ov = document.createElement("div");
  ov.id = "tgbTblModal";
  ov.className = "tgb-tbl-ov";
  ov.innerHTML =
    '<div class="tgb-tbl-dlg">' +
      '<div class="tgb-tbl-hd"><i class="bi bi-table"></i> 新建数据表' +
        '<span class="tgb-tbl-sub">本 Bot 独立数据库 · 固定字段</span>' +
        '<button type="button" class="tgb-tbl-x" id="tgbTblX" title="关闭"><i class="bi bi-x-lg"></i></button></div>' +
      '<div class="tgb-tbl-body">' +
        '<div class="tgb-tbl-name-row"><label for="tgbTblName">表名</label>' +
          '<input id="tgbTblName" type="text" placeholder="如 wish_records（字母 / 数字 / 下划线 / 中文，不能以 tgbot_ 开头）"></div>' +
        '<label class="tgb-tbl-auto"><input type="checkbox" id="tgbTblAutoId" checked> 自动添加自增主键 <code>id</code>（INTEGER PRIMARY KEY AUTOINCREMENT）</label>' +
        '<div class="tgb-tbl-cols-hd"><span>字段名</span><span>类型</span><span>主键</span><span>非空</span><span></span></div>' +
        '<div class="tgb-tbl-cols" id="tgbTblCols">' + tgbTblColRowHtml("", "TEXT", false, false) + "</div>" +
        '<button type="button" class="tgb-btn" id="tgbTblAddCol"><i class="bi bi-plus-lg"></i> 添加字段</button>' +
        '<div class="tgb-tbl-tip">保存类节点按字段名自动匹配取值：<code>content</code> / <code>text</code>（保存内容）、<code>tag</code>、<code>chat_id</code>、<code>first_name</code>、<code>username</code>、<code>created_at</code>（当前时间）、<code>bot_id</code>、<code>extra</code>，以及「附加字段」里的同名键（如 <code>uid</code>、<code>user</code>）。</div>' +
        '<div class="tgb-tbl-err" id="tgbTblErr" style="display:none"></div>' +
      "</div>" +
      '<div class="tgb-tbl-ft"><button type="button" class="tgb-btn" id="tgbTblCancel">取消</button>' +
        '<button type="button" class="tgb-btn primary" id="tgbTblOk"><i class="bi bi-check-lg"></i> 创建表</button></div>' +
    "</div>";
  (document.body || document.documentElement).appendChild(ov);
  let restoreInert = tgbOverlayInert(ov);
  const close = function () {
    if (!ov.parentNode) return;
    ov.parentNode.removeChild(ov);
    document.removeEventListener("keydown", onKey, true);
    ov._tgbClose = null;
    if (restoreInert) { restoreInert(); restoreInert = null; }
    tgbClickThroughGuard(350);
  };
  ov._tgbClose = close;
  const onKey = function (e) { if (e.key === "Escape") { e.preventDefault(); close(); } };
  document.addEventListener("keydown", onKey, true);
  const colsBox = ov.querySelector("#tgbTblCols");
  const errEl = ov.querySelector("#tgbTblErr");
  const showErr = function (msg) { errEl.style.display = "block"; errEl.textContent = msg; };
  ov.querySelector("#tgbTblAddCol").onclick = function () {
    const tmp = document.createElement("div");
    tmp.innerHTML = tgbTblColRowHtml("", "TEXT", false, false);
    colsBox.appendChild(tmp.firstChild);
    const ins = colsBox.querySelectorAll(".tgb-tbl-c-nm");
    if (ins.length) ins[ins.length - 1].focus();
  };
  colsBox.addEventListener("click", function (e) {
    const del = e.target.closest(".tgb-tbl-c-del");
    if (del) {
      const row = del.closest(".tgb-tbl-col");
      if (row) row.parentNode.removeChild(row);
    }
  });
  ov.querySelector("#tgbTblX").onclick = close;
  ov.querySelector("#tgbTblCancel").onclick = close;
  /* 遮罩空白处：按下时只阻止默认（防焦点/选择抢走），松开产生 click 后再关闭，
     不在 mousedown 就移除遮罩，否则后续 mouseup / click 会穿透落到后面的按钮上 */
  ov.addEventListener("mousedown", function (e) { if (e.target === ov) e.preventDefault(); });
  ov.addEventListener("click", function (e) {
    if (e.target !== ov) return;
    e.stopPropagation();
    if (Date.now() - openedAt > 120) close();
  });
  ov.onclick = null;
  ov.querySelector("#tgbTblOk").onclick = function () {
    const nameEl = ov.querySelector("#tgbTblName");
    const name = String((nameEl && nameEl.value) || "").trim();
    if (!name) { showErr("请填写表名"); if (nameEl) nameEl.focus(); return; }
    const cols = [];
    colsBox.querySelectorAll(".tgb-tbl-col").forEach(function (r) {
      const nmEl = r.querySelector(".tgb-tbl-c-nm");
      const nm = String((nmEl && nmEl.value) || "").trim();
      if (!nm) return;
      cols.push({
        name: nm,
        type: String((r.querySelector(".tgb-tbl-c-tp") || {}).value || "TEXT"),
        pk: !!((r.querySelector(".tgb-tbl-c-pk") || {}).checked),
        notnull: !!((r.querySelector(".tgb-tbl-c-nn") || {}).checked)
      });
    });
    if (!cols.length) { showErr("请至少填写一个字段名"); return; }
    errEl.style.display = "none";
    const btn = ov.querySelector("#tgbTblOk");
    btn.disabled = true;
    btn.innerHTML = '<i class="bi bi-hourglass-split"></i> 创建中…';
    tgbApi("/api/tgbot/botdb/table/create", {
      bot_id: bid, table: name, columns: cols,
      auto_id: !!((ov.querySelector("#tgbTblAutoId") || {}).checked)
    }, "POST").then(function (d) {
      if (!d || !d.ok) {
        btn.disabled = false;
        btn.innerHTML = '<i class="bi bi-check-lg"></i> 创建表';
        showErr((d && d.error) || "创建数据表失败");
        return;
      }
      toast("已创建数据表 " + name, "ok");
      close();
      tgbLoadBotTables(bid, function () { if (onDone) onDone(name); });
    });
  };
  setTimeout(function () { const n = ov.querySelector("#tgbTblName"); if (n) n.focus(); }, 0);
}

/* ---------------- 数据库管理（Bot 独立 sqlite + 已配置的外部连接，只读浏览） ---------------- */
function tgbDbState() {
  if (!TGB.db) TGB.db = { botId: "", conn: "", dbname: "", tables: [], table: "",
                          offset: 0, limit: 50, cols: [], rows: [], total: 0,
                          sql: "", view: "table", error: "", busy: false };
  return TGB.db;
}
function tgbDbSources(botId) {
  // 仅支持本 Bot 独立 sqlite，不展示任何外部数据库连接
  return Promise.resolve([{ id: "__tgbot__" + botId, name: "本 Bot 独立数据库",
                            sub: "data/tgbot/" + botId + ".db" }]);
}
/* ---------------- 变量管理：Bot 全局变量（模板 {{vars.名称}}） ---------------- */
/* 自动分析变量值的数据类型（与循环 / 数组处理引擎的解析规则保持一致） */
function tgbTryParseVarLiteral(t) {
  const s = String(t || "").trim();
  if (!s) return undefined;
  const first = s.charAt(0), last = s.charAt(s.length - 1);
  if (!((first === "[" && last === "]") || (first === "{" && last === "}"))) return undefined;
  try { return JSON.parse(s); } catch (e) { /* 继续尝试 Python 字面量 */ }
  if (s.indexOf('"') < 0) {
    try {
      const js = s.replace(/'/g, '"')
        .replace(/\bTrue\b/g, "true").replace(/\bFalse\b/g, "false").replace(/\bNone\b/g, "null");
      return JSON.parse(js);
    } catch (e2) { /* 解析失败按普通文本处理 */ }
  }
  return null;
}
function tgbVarAtomType(x) {
  if (x === null || x === undefined) return "空值";
  if (Array.isArray(x)) return "数组";
  if (typeof x === "object") return "对象";
  if (typeof x === "number") return "数字";
  if (typeof x === "boolean") return "布尔";
  return "文本";
}
function tgbVarTypeInfo(raw) {
  const s = String(raw === undefined || raw === null ? "" : raw);
  const t = s.trim();
  if (!t) return { kind: "empty", tag: "空值", short: "空值", detail: "未填写内容，保存后为空字符串", hint: "" };
  const lit = tgbTryParseVarLiteral(t);
  if (Array.isArray(lit)) {
    const kinds = {};
    lit.forEach(function (x) { kinds[tgbVarAtomType(x)] = 1; });
    const kk = Object.keys(kinds);
    const elem = kk.length > 1 ? "混合" : (kk[0] || "无元素");
    const sample = lit.length ? "，如 " + JSON.stringify(lit[0]).slice(0, 30) : "";
    return {
      kind: "array", tag: "列表（数组）", short: "列表 · " + lit.length + " 项",
      detail: "数组 · 共 " + lit.length + " 项 · 元素：" + elem + sample,
      hint: "可填到「循环」卡片列表内容 {{vars.变量名}} 逐项遍历；普通模板里引用会整体输出",
    };
  }
  if (lit && typeof lit === "object") {
    const ks = Object.keys(lit);
    return {
      kind: "object", tag: "对象（键值）", short: "对象 · " + ks.length + " 字段",
      detail: "对象 · 共 " + ks.length + " 个字段：" + (ks.slice(0, 6).join("、") || "（空对象）"),
      hint: "循环对象数组时用 {{vars.变量名.字段}} 取字段值",
    };
  }
  if (/^-?\d+(\.\d+)?$/.test(t)) {
    return {
      kind: "number", tag: "数字", short: "数字",
      detail: (/\./.test(t) ? "小数" : "整数") + " · 可参与条件比较 / 求和等数值运算", hint: "",
    };
  }
  if (/^(true|false)$/i.test(t)) {
    return { kind: "bool", tag: "布尔值", short: "布尔", detail: "真 / 假 · 可参与条件判断", hint: "" };
  }
  const lines = t.split(/\r?\n/);
  if (lines.length > 1) {
    const n = lines.filter(function (x) { return x.trim() !== ""; }).length;
    return {
      kind: "multiline", tag: "多行文本", short: "多行 · " + n + " 行",
      detail: "多行文本 · 共 " + n + " 个非空行",
      hint: "填到「循环」卡片列表内容时按每行一项解析",
    };
  }
  return { kind: "text", tag: "文本", short: "文本", detail: "单行文本 · 共 " + t.length + " 个字符", hint: "" };
}
function tgbVarTypeHtml(raw) {
  const info = tgbVarTypeInfo(raw);
  return '<span class="tgb-vm-type-tag tgb-vm-t-' + info.kind + '">' + tgbEsc(info.tag) + "</span>" +
    '<span class="tgb-vm-type-detail">' + tgbEsc(info.detail) + "</span>" +
    (info.hint ? '<span class="tgb-vm-type-hint"><i class="bi bi-info-circle"></i> ' +
      tgbEsc(info.hint) + "</span>" : "");
}
function tgbVarsFormHtml(v, editing) {
  v = v || {};
  return '<div class="tgb-vm-form">' +
    '<div class="tgb-vm-form-row"><label>变量名</label>' +
      '<input id="tgbVarName" type="text" placeholder="如 vip_level（字母 / 数字 / 下划线 / 点）" value="' +
      tgbEsc(v.name || "") + '"' + (editing ? " disabled" : "") + "></div>" +
    '<div class="tgb-vm-form-row"><label>变量值</label>' +
      '<textarea id="tgbVarValue" rows="2" placeholder="变量值，支持多行文本、数组如 [&quot;A&quot;,&quot;B&quot;]">' + tgbEsc(v.value || "") + "</textarea></div>" +
    '<div class="tgb-vm-form-row"><label>数据类型</label>' +
      '<div class="tgb-vm-type-box" id="tgbVarTypeBox">' + tgbVarTypeHtml(v.value || "") + "</div></div>" +
    '<div class="tgb-vm-form-row"><label>备注</label>' +
      '<input id="tgbVarNote" type="text" placeholder="可选，说明这个变量给哪个节点用" value="' +
      tgbEsc(v.note || "") + '"></div>' +
    '<div class="tgb-vm-form-ft">' +
      '<span class="tgb-vm-form-tip">' +
        (editing ? "变量名不可修改；改完值 / 备注点保存覆盖。" : "变量名仅支持字母、数字、下划线和点；保存后立刻生效。") +
      "</span>" +
      '<button class="tgb-btn" id="tgbVarSave"><i class="bi bi-check2"></i> 保存</button>' +
      '<button class="tgb-btn" id="tgbVarCancel">取消</button>' +
    "</div></div>";
}
function tgbSaveVar() {
  const box = $("tgbVarsPane");
  if (!box) return;
  const nameEl = box.querySelector("#tgbVarName");
  const valEl = box.querySelector("#tgbVarValue");
  const noteEl = box.querySelector("#tgbVarNote");
  const name = nameEl ? String(nameEl.value || "").trim() : "";
  if (!name) { toast("请填写变量名", "err"); if (nameEl) nameEl.focus(); return; }
  tgbApi("/api/tgbot/vars", {
    bot_id: TGB.varsBot, name: name,
    value: valEl ? String(valEl.value || "") : "",
    note: noteEl ? String(noteEl.value || "") : "",
  }, "POST").then(function (res) {
    if (!res || !res.ok) { toast((res && res.error) || "保存变量失败", "err"); return; }
    toast("已保存变量 " + name, "ok");
    TGB.varsAdd = false;
    TGB.varsEdit = "";
    tgbLoadVars(TGB.varsBot);
  });
}
function tgbPhVarChip(v, cardType, fieldKey) {
  const nm = "{{" + String(v.name || "") + "}}";
  return '<button type="button" class="tgb-vm-ph-var" data-copy="' + tgbEsc(nm) +
    '" data-var="' + tgbEsc(v.name || "") + '" data-desc="' + tgbEsc(v.desc || "") +
    '" data-type="' + tgbEsc(cardType || "") + '" data-field="' + tgbEsc(fieldKey || "") +
    '" title="点击查看字段真实内容"><code>' + tgbEsc(nm) + "</code>" +
    '<span class="tgb-vm-ph-desc">' + tgbEsc(v.desc || "") + "</span></button>";
}
function tgbCloseVarPop() {
  const old = document.getElementById("tgbVarPop");
  if (old && old.parentNode) old.parentNode.removeChild(old);
}
function tgbShowVarPreview(chip) {
  if (!chip) return;
  tgbCloseVarPop();
  const name = chip.getAttribute("data-copy") || "";
  const vname = chip.getAttribute("data-var") || "";
  const desc = chip.getAttribute("data-desc") || "";
  const ctype = chip.getAttribute("data-type") || "";
  const fkey = chip.getAttribute("data-field") || "";
  const pop = document.createElement("div");
  pop.id = "tgbVarPop";
  pop.className = "tgb-vm-pop";
  pop.innerHTML =
    '<div class="tgb-vm-pop-hd"><code>' + tgbEsc(name) + "</code>" +
      '<button type="button" class="tgb-vm-pop-x" title="关闭"><i class="bi bi-x-lg"></i></button></div>' +
    '<div class="tgb-vm-pop-desc">' + tgbEsc(desc) + "</div>" +
    '<div class="tgb-vm-pop-body"><span class="tgb-vm-pop-loading">正在获取真实内容…</span></div>' +
    '<div class="tgb-vm-pop-ft">' +
      '<span class="tgb-vm-pop-hint"></span>' +
      '<button type="button" class="tgb-vm-pop-copy"><i class="bi bi-clipboard"></i> 复制变量名</button>' +
    "</div>";
  document.body.appendChild(pop);
  // 定位：优先贴在变量下方，底部空间不足时翻到上方
  const rect = chip.getBoundingClientRect();
  const pw = Math.min(340, Math.max(200, window.innerWidth - 16));
  pop.style.width = pw + "px";
  pop.style.left = Math.min(Math.max(8, rect.left), Math.max(8, window.innerWidth - pw - 8)) + "px";
  pop.style.top = (rect.bottom + 6) + "px";
  const ph = pop.offsetHeight;
  let top = rect.bottom + 6;
  if (top + ph > window.innerHeight - 8 && rect.top - 6 - ph >= 8) top = rect.top - 6 - ph;
  pop.style.top = Math.max(8, Math.min(top, Math.max(8, window.innerHeight - ph - 8))) + "px";
  const closeBtn = pop.querySelector(".tgb-vm-pop-x");
  if (closeBtn) closeBtn.addEventListener("click", tgbCloseVarPop);
  const copyBtn = pop.querySelector(".tgb-vm-pop-copy");
  if (copyBtn) copyBtn.addEventListener("click", function () {
    const done = function () { toast("已复制 " + name, "ok"); };
    const fail = function () { toast("复制失败，请手动选中复制", "err"); };
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(name).then(done).catch(function () {
          if (tgbPhCopyFallback(name)) done(); else fail();
        });
      } else if (tgbPhCopyFallback(name)) done(); else fail();
    } catch (e) { fail(); }
  });
  const bodyEl = pop.querySelector(".tgb-vm-pop-body");
  const hintEl = pop.querySelector(".tgb-vm-pop-hint");
  const url = "/api/tgbot/var_preview?bot_id=" + encodeURIComponent(TGB.varsBot || "") +
    "&type=" + encodeURIComponent(ctype) + "&field=" + encodeURIComponent(fkey) +
    "&var=" + encodeURIComponent(vname);
  tgbApi(url).then(function (d) {
    if (!document.getElementById("tgbVarPop")) return; // 期间已被关闭
    if (!d || !d.ok) {
      bodyEl.innerHTML = '<div class="tgb-vm-pop-na">暂未获取</div>';
      if (hintEl) hintEl.textContent = tgbErr(d && d.error, "获取失败");
      return;
    }
    if (d.available && String(d.value || "") !== "") {
      bodyEl.innerHTML = '<pre class="tgb-vm-pop-pre">' + tgbEsc(String(d.value)) + "</pre>";
      if (hintEl) hintEl.textContent = d.hint || "当前真实内容";
    } else {
      bodyEl.innerHTML = '<div class="tgb-vm-pop-na">暂未获取</div>';
      if (hintEl) hintEl.textContent = d.hint || "暂未获取";
    }
  }).catch(function (e) {
    if (!document.getElementById("tgbVarPop")) return;
    bodyEl.innerHTML = '<div class="tgb-vm-pop-na">暂未获取</div>';
    if (hintEl) hintEl.textContent = tgbErr(e, "获取失败");
  });
}
function tgbPhExpanded(key) {
  if (TGB.varsPhOpen && Object.prototype.hasOwnProperty.call(TGB.varsPhOpen, key)) return !!TGB.varsPhOpen[key];
  return !!TGB.varsPhAll;
}
function tgbPhCopyFallback(txt) {
  try {
    const ta = document.createElement("textarea");
    ta.value = txt; ta.style.position = "fixed"; ta.style.opacity = "0";
    document.body.appendChild(ta); ta.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    return ok;
  } catch (e) { return false; }
}
function tgbRenderPhBody() {
  const body = $("tgbVarsPhBody");
  if (!body) return;
  tgbCloseVarPop();
  const meta = TGB.varsMeta || { common: [], cards: [] };
  const q = String(TGB.varsPhQ || "").trim().toLowerCase();
  const hit = function (s) { return String(s || "").toLowerCase().indexOf(q) >= 0; };
  let html = "";
  const common = (meta.common || []).filter(function (v) { return !q || hit(v.name) || hit(v.desc); });
  if (common.length) {
    const openC = q ? true : tgbPhExpanded("__common");
    html += '<div class="tgb-vm-ph-group' + (openC ? " open" : "") + '">' +
      '<button type="button" class="tgb-vm-ph-hd" data-ph="__common">' +
        '<i class="bi ' + (openC ? "bi-chevron-down" : "bi-chevron-right") + ' tgb-vm-ph-arrow"></i>' +
        '<i class="bi bi-asterisk"></i>' +
        '<span class="tgb-vm-ph-name">通用变量</span>' +
        '<span class="tgb-vm-ph-sub">所有卡片 / 触发器模板都能用</span>' +
        '<span class="tgb-vm-ph-cnt">' + common.length + " 个变量</span></button>";
    if (openC) html += '<div class="tgb-vm-ph-vars">' + common.map(function (v) {
      return tgbPhVarChip(v, "__common", "__common");
    }).join("") + "</div>";
    html += "</div>";
  }
  (meta.cards || []).forEach(function (c) {
    const cardHit = !q || hit(c.name) || hit(c.type);
    const fields = [];
    (c.fields || []).forEach(function (f) {
      const vs = (f.vars || []).filter(function (v) { return !q || cardHit || hit(v.name) || hit(v.desc); });
      if (vs.length) fields.push({ key: f.key, label: f.label || "消息模板", vars: vs });
    });
    if (!fields.length) return;
    const key = c.type || c.name || "";
    const open = q ? true : tgbPhExpanded(key);
    const total = fields.reduce(function (n, f) { return n + f.vars.length; }, 0);
    html += '<div class="tgb-vm-ph-group' + (open ? " open" : "") + '">' +
      '<button type="button" class="tgb-vm-ph-hd" data-ph="' + tgbEsc(key) + '">' +
        '<i class="bi ' + (open ? "bi-chevron-down" : "bi-chevron-right") + ' tgb-vm-ph-arrow"></i>' +
        '<i class="bi ' + tgbEsc(c.icon || "bi-braces") + '"></i>' +
        '<span class="tgb-vm-ph-name">' + tgbEsc(c.name || c.type) + "</span>" +
        '<code class="tgb-vm-ph-type">' + tgbEsc(c.type || "") + "</code>" +
        '<span class="tgb-vm-ph-cnt">' + total + " 个变量</span></button>";
    if (open) {
      html += '<div class="tgb-vm-ph-body">';
      fields.forEach(function (f) {
        if (fields.length > 1) html += '<div class="tgb-vm-ph-field">' + tgbEsc(f.label) + "</div>";
        const ctype = c.type || "";
        const fkey = f.key || "";
        html += '<div class="tgb-vm-ph-vars">' + f.vars.map(function (v) {
          return tgbPhVarChip(v, ctype, fkey);
        }).join("") + "</div>";
      });
      html += "</div>";
    }
    html += "</div>";
  });
  if (!html) {
    if (q) {
      html = '<div class="tgb-vm-empty">没有匹配的变量：换个关键词试试（可搜索卡片名或变量名）。</div>';
    } else {
      html = '<div class="tgb-vm-empty">当前画布上还没有带消息模板的卡片：先从左侧拖入需要的功能卡片（如发送消息、投票、抽奖、已加入群组列表等），这里会自动列出它的模板变量。</div>';
    }
  } else if (!q && !(meta.cards || []).length) {
    html += '<div class="tgb-vm-empty">当前画布上还没有带消息模板的卡片：先从左侧拖入需要的功能卡片，这里会自动列出它的模板变量。</div>';
  }
  body.innerHTML = html;
  body.querySelectorAll(".tgb-vm-ph-hd").forEach(function (b) {
    b.addEventListener("click", function () {
      const key = b.getAttribute("data-ph") || "";
      if (TGB.varsPhQ) {
        TGB.varsPhQ = "";
        const inp = $("tgbVarsPhSearch"); if (inp) inp.value = "";
      }
      TGB.varsPhOpen[key] = !tgbPhExpanded(key);
      tgbRenderPhBody();
    });
  });
  body.querySelectorAll(".tgb-vm-ph-var").forEach(function (b) {
    b.addEventListener("click", function () {
      tgbShowVarPreview(b);
    });
  });
}
function tgbRenderVars() {
  const box = $("tgbVarsPane");
  if (!box) return;
  tgbCloseVarPop();
  const rows = TGB.varsRows || [];
  const editName = TGB.varsEdit || "";
  const editRow = editName ? rows.find(function (r) { return r.name === editName; }) : null;
  const showForm = !!TGB.varsAdd || !!editRow;
  let html = '<div class="tgb-vm-bar">' +
    '<span class="tgb-vm-count">共 ' + rows.length + " 个变量</span>" +
    '<button class="tgb-btn" id="tgbVarsRefresh"><i class="bi bi-arrow-clockwise"></i> 刷新</button>' +
    '<button class="tgb-btn" id="tgbVarsAdd"><i class="bi bi-plus-lg"></i> 新增变量</button>' +
    '<span class="tgb-vm-hint">模板中用 <code>{{vars.变量名}}</code> 引用 · 每次触发自动注入，同名事件 / 节点变量优先</span>' +
    "</div>";
  if (showForm) html += tgbVarsFormHtml(editRow || {}, !!editRow);
  if (rows.length) {
    html += '<div class="tgb-vm-list">' + rows.map(function (r) {
      const isEd = r.name === editName;
      const val = String(r.value === undefined || r.value === null ? "" : r.value);
      const tinfo = tgbVarTypeInfo(val);
      return '<div class="tgb-vm-row' + (isEd ? " editing" : "") + '">' +
        '<div class="tgb-vm-hd">' +
          '<code class="tgb-vm-name">{{vars.' + tgbEsc(r.name) + "}}</code>" +
          '<span class="tgb-vm-type-badge tgb-vm-t-' + tinfo.kind + '" title="' + tgbEsc(tinfo.tag + " · " + tinfo.detail) + '">' +
            tgbEsc(tinfo.short) + "</span>" +
          (r.note ? '<span class="tgb-vm-note">' + tgbEsc(r.note) + "</span>" : "") +
          '<span class="tgb-vm-time">' + (r.updated_at ? tgbTime(r.updated_at) : "") + "</span>" +
          '<span class="tgb-vm-ops">' +
            '<button class="tgb-vm-op" data-vop="edit" data-name="' + tgbEsc(r.name) + '">编辑</button>' +
            '<button class="tgb-vm-op danger" data-vop="del" data-name="' + tgbEsc(r.name) + '">删除</button>' +
          "</span></div>" +
        '<div class="tgb-vm-val">' +
          (val === "" ? '<span class="tgb-vm-empty-val">（空值）</span>' : tgbEsc(val)) +
        "</div></div>";
    }).join("") + "</div>";
  } else {
    html += '<div class="tgb-vm-empty">暂无自定义变量：点击「新增变量」创建，例如 <code>vip_level</code>，' +
      "之后任何模板里写 <code>{{vars.vip_level}}</code> 即可使用（如发送消息、数据库保存、列表模板等）。</div>";
  }
  html += '<div class="tgb-vm-sec">' +
    '<div class="tgb-vm-sec-hd">' +
      '<span class="tgb-vm-sec-title"><i class="bi bi-braces-asterisk"></i> 卡片模板变量（内置占位符）</span>' +
      '<span class="tgb-vm-sec-sub">仅显示当前画布已放置的卡片（' +
        ((TGB.varsMeta && TGB.varsMeta.cards) ? TGB.varsMeta.cards.length : 0) + ' 张）；' +
        '模板里写 <code>{{变量}}</code> 运行时自动填充，点击查看真实内容</span>' +
      '<input id="tgbVarsPhSearch" class="tgb-vm-ph-search" type="text" placeholder="搜索卡片 / 变量…" value="' +
        tgbEsc(TGB.varsPhQ || "") + '">' +
      '<button type="button" class="tgb-vm-ph-toggle" id="tgbVarsPhToggle">' +
        (TGB.varsPhAll ? "全部收起" : "全部展开") + "</button>" +
    "</div>" +
    '<div class="tgb-vm-ph" id="tgbVarsPhBody"></div>' +
  "</div>";
  box.innerHTML = html;
  tgbRenderPhBody();
  const onEl = function (el, fn) { if (el) el.addEventListener("click", fn); };
  const phSearch = box.querySelector("#tgbVarsPhSearch");
  if (phSearch) phSearch.addEventListener("input", function () {
    TGB.varsPhQ = String(phSearch.value || "").trim();
    tgbRenderPhBody();
  });
  onEl(box.querySelector("#tgbVarsPhToggle"), function () {
    TGB.varsPhAll = !TGB.varsPhAll;
    TGB.varsPhOpen = {};
    TGB.varsPhQ = "";
    if (phSearch) phSearch.value = "";
    const tbtn = box.querySelector("#tgbVarsPhToggle");
    if (tbtn) tbtn.textContent = TGB.varsPhAll ? "全部收起" : "全部展开";
    tgbRenderPhBody();
  });
  onEl(box.querySelector("#tgbVarsRefresh"), function () { tgbLoadVars(TGB.varsBot); });
  /* 变量值实时输入时自动刷新「数据类型」分析结果 */
  const varValEl = box.querySelector("#tgbVarValue");
  const varTypeBox = box.querySelector("#tgbVarTypeBox");
  if (varValEl && varTypeBox) {
    varValEl.addEventListener("input", function () {
      varTypeBox.innerHTML = tgbVarTypeHtml(varValEl.value);
    });
  }
  onEl(box.querySelector("#tgbVarsAdd"), function () {
    TGB.varsAdd = true; TGB.varsEdit = ""; tgbRenderVars();
    const nm = box.querySelector("#tgbVarName"); if (nm) nm.focus();
  });
  onEl(box.querySelector("#tgbVarCancel"), function () {
    TGB.varsAdd = false; TGB.varsEdit = ""; tgbRenderVars();
  });
  onEl(box.querySelector("#tgbVarSave"), function () { tgbSaveVar(); });
  box.querySelectorAll(".tgb-vm-op").forEach(function (b) {
    b.addEventListener("click", function () {
      const nm = b.getAttribute("data-name") || "";
      if (b.getAttribute("data-vop") === "edit") {
        TGB.varsAdd = false; TGB.varsEdit = nm; tgbRenderVars();
        const valEl = box.querySelector("#tgbVarValue"); if (valEl) valEl.focus();
      } else {
        Promise.resolve(uiConfirm("删除变量", "确定删除变量 {{vars." + nm + "}} 吗？删除后模板将无法再读取它的值。",
          "确认删除", true)).then(function (yes) {
          if (!yes) return;
          tgbApi("/api/tgbot/vars/delete", { bot_id: TGB.varsBot, name: nm }, "POST").then(function (res) {
            if (!res || !res.ok) { toast((res && res.error) || "删除变量失败", "err"); return; }
            toast("已删除变量 " + nm, "ok");
            if (TGB.varsEdit === nm) { TGB.varsEdit = ""; TGB.varsAdd = false; }
            tgbLoadVars(TGB.varsBot);
          });
        });
      }
    });
  });
}
/* 切换 Bot 时就预取该 Bot 的自定义变量，保证输入框 {{ 提示里能直接看到 {{vars.名称}} */
function tgbVarsPrefetch(botId) {
  if (TGB.customVarsBot === botId) return;
  TGB.customVarsBot = botId || "";
  TGB.customVars = [];
  if (!botId) return;
  tgbApi("/api/tgbot/vars?bot_id=" + encodeURIComponent(botId)).then(function (d) {
    if (!d || !d.ok || TGB.customVarsBot !== botId) return;
    TGB.customVars = d.vars || [];
    if (TGB.varsBot === botId) TGB.varsRows = TGB.customVars;
    tgbVarHintRefreshOpen();
    tgbNfPreviewRefresh();
  }).catch(function () {});
}
function tgbLoadVars(botId) {
  const box = $("tgbVarsPane");
  if (!box || !botId) return;
  if (TGB.varsBot !== botId) {
    TGB.varsBot = botId;
    TGB.varsAdd = false;
    TGB.varsEdit = "";
    TGB.varsRows = [];
    TGB.varsMeta = null;
  }
  tgbApi("/api/tgbot/vars?bot_id=" + encodeURIComponent(botId)).then(function (d) {
    if (!d || !d.ok) {
      box.innerHTML = '<div style="color:#fb7185">' + tgbEsc(tgbErr(d && d.error, "加载变量失败")) + "</div>";
      return;
    }
    TGB.varsRows = d.vars || [];
    TGB.customVars = TGB.varsRows;
    TGB.customVarsBot = botId;
    if (d.template_vars) TGB.varsMeta = d.template_vars;
    tgbRenderVars();
    tgbVarHintRefreshOpen();
    tgbNfPreviewRefresh();
  }).catch(function (e) {
    box.innerHTML = '<div style="color:#fb7185">' + tgbEsc(tgbErr(e, "加载变量失败")) + "</div>";
  });
}
function tgbLoadDb(botId) {
  const box = $("tgbDbPane");
  if (!box || !botId) return;
  const st = tgbDbState();
  st.botId = botId;
  const virtual = "__tgbot__" + botId;
  // 切换 Bot 后默认回到该 Bot 的独立库
  if (!st.conn || (st.conn.indexOf("__tgbot__") === 0 && st.conn !== virtual)) {
    st.conn = virtual; st.table = ""; st.offset = 0; st.view = "table"; st.sql = "";
  }
  tgbDbSources(botId).then(function (sources) {
    st.sources = sources;
    if (!sources.some(function (s) { return s.id === st.conn; })) {
      st.conn = virtual; st.table = ""; st.offset = 0;
    }
    tgbDbRender();
    tgbLoadBotTables(botId);
    return tgbDbLoadSchema();
  });
}
function tgbDbRender() {
  const box = $("tgbDbPane");
  const st = tgbDbState();
  if (!box || !st.sources) return;
  const src = st.sources[0] || { name: "本 Bot 独立数据库", sub: "" };
  const srcText = src.name + (src.sub ? "（" + src.sub + "）" : "");
  const tblOpts = st.tables.map(function (t) {
    const nm = t.name + (t.rows !== null && t.rows !== undefined ? " (" + t.rows + ")" : "");
    return '<option value="' + tgbEsc(t.name) + '"' + (t.name === st.table ? " selected" : "") + ">" +
      tgbEsc(nm) + "</option>";
  }).join("");
  const isVirtual = st.conn.indexOf("__tgbot__") === 0;
  box.innerHTML = '<div class="tgb-db-bar">' +
    '<i class="bi bi-database"></i>' +
    '<span class="tgb-db-src" title="' + tgbEsc(srcText) + '">' + tgbEsc(srcText) + "</span>" +
    (isVirtual ? '<span class="tgb-db-tag">Bot 独立库</span>' : "") +
    '<select class="tgb-db-sel tgb-db-sel-tbl" id="tgbDbTable" title="选择数据表">' +
      (tblOpts || '<option value="">（无数据表）</option>') + "</select>" +
    '<button class="tgb-btn" id="tgbDbRefresh" title="刷新表结构"><i class="bi bi-arrow-clockwise"></i> 刷新</button>' +
    '<button class="tgb-btn" id="tgbDbSqlToggle" title="执行只读 SQL 查询"><i class="bi bi-code-square"></i> SQL</button>' +
    (isVirtual ? '<button class="tgb-btn danger" id="tgbDbDropTable" title="删除当前自定义数据表（系统表不可删）" style="display:none"><i class="bi bi-trash3"></i> 删除表</button>' : "") +
    '<span class="tgb-db-sp"></span>' +
    '<span class="tgb-db-hint">' + (isVirtual ? "运行数据存于本 Bot 独立 sqlite" : "只读浏览 · 运行数据存于本 Bot 独立 sqlite") + '</span>' +
    "</div>" +
    '<div class="tgb-db-sql" id="tgbDbSqlBox" style="display:' + (st.view === "sql" ? "flex" : "none") + '">' +
    '<input id="tgbDbSql" type="text" placeholder="只读 SQL，如 SELECT * FROM tgbot_saved ORDER BY created_at DESC LIMIT 50" value="' + tgbEsc(st.sql) + '">' +
    '<button class="tgb-btn" id="tgbDbRun"><i class="bi bi-play"></i> 执行</button>' +
    "</div>" +
    '<div class="tgb-db-err" id="tgbDbErr" style="display:' + (st.error ? "block" : "none") + '">' +
      tgbEsc(st.error) + "</div>" +
    '<div class="tgb-db-grid scroll-thin" id="tgbDbGrid">' + tgbDbGridHtml() + "</div>" +
    '<div class="tgb-db-foot" id="tgbDbFoot">' + tgbDbFootHtml() + "</div>";
  if (!box.dataset.bound) {
    box.dataset.bound = "1";
    box.addEventListener("change", function (e) {
      if (e.target.id === "tgbDbTable") {
        const st = tgbDbState();
        st.table = e.target.value; st.offset = 0; st.view = "table"; st.error = "";
        tgbDbLoadRows();
      }
    });
    box.addEventListener("click", function (e) {
      const b = e.target.closest("button");
      if (!b) return;
      const id = b.id;
      if (id === "tgbDbRefresh") { tgbDbLoadSchema(); }
      else if (id === "tgbDbDropTable") { tgbDbDropTable(b); }
      else if (id === "tgbDbSqlToggle") {
        const st = tgbDbState();
        st.view = st.view === "sql" ? "table" : "sql";
        $("tgbDbSqlBox").style.display = st.view === "sql" ? "flex" : "none";
        if (st.view === "sql") { const i = $("tgbDbSql"); if (i) i.focus(); }
        else { st.error = ""; tgbDbLoadRows(); }
      } else if (id === "tgbDbRun") { tgbDbRunSql(); }
      else if (b.dataset.page) {
        const st = tgbDbState();
        const p = Number(b.dataset.page);
        st.offset = Math.max(0, st.offset + p * st.limit);
        tgbDbLoadRows();
      }
    });
    box.addEventListener("keydown", function (e) {
      if (e.target.id === "tgbDbSql" && e.key === "Enter") { e.preventDefault(); tgbDbRunSql(); }
    });
  }
}
function tgbDbDropTable(anchor) {
  const st = tgbDbState();
  const tbl = String(st.table || "");
  if (!tbl || /^(tgbot_|sqlite_)/i.test(tbl)) return;
  const cfg = {
    title: "删除数据表",
    msg: "确定删除自定义数据表「" + tbl + "」及其全部 " + (st.total || 0) + " 行数据吗？此操作不可恢复。",
    okText: "删除数据表", danger: true
  };
  let ask;
  if (anchor && typeof window.uiConfirmPop === "function") {
    // 贴着触发按钮弹出（层级高于节点编辑大悬浮框 9999，避免被其遮挡）
    ask = window.uiConfirmPop(anchor, cfg);
    const popEl = document.getElementById("uiPopConfirm");
    if (popEl) popEl.style.zIndex = "99999";
  } else if (typeof uiConfirm === "function") {
    ask = uiConfirm(cfg.title, cfg.msg, cfg.okText, true);
  } else {
    ask = Promise.resolve(false);
  }
  Promise.resolve(ask).then(function (ok) {
    if (!ok) return;
    tgbApi("/api/tgbot/botdb/table/drop", { bot_id: st.botId, table: tbl }, "POST").then(function (d) {
      if (!d || !d.ok) { toast((d && d.error) || "删除数据表失败", "err"); return; }
      toast("已删除数据表 " + tbl, "ok");
      st.table = ""; st.offset = 0; st.view = "table"; st.error = "";
      tgbLoadBotTables(st.botId);
      tgbDbLoadSchema();
    }).catch(function (e) { toast(tgbErr(e, "删除数据表失败"), "err"); });
  });
}
function tgbDbGridHtml() {
  const st = tgbDbState();
  if (st.error) return "";
  if (st.busy) return '<div class="tgb-db-empty">加载中…</div>';
  if (!st.cols || !st.cols.length) {
    return '<div class="tgb-db-empty">加载中…或该库暂无数据表</div>';
  }
  return '<table class="tgb-db-table"><thead><tr>' +
    st.cols.map(function (c) { return "<th>" + tgbEsc(c) + "</th>"; }).join("") +
    "</tr></thead><tbody>" +
    (st.rows.length ? st.rows.map(function (r) {
      return "<tr>" + st.cols.map(function (c, i) {
        const v = r[i];
        const s = (v === null || v === undefined) ? "" : String(v);
        const full = s.length > 160 ? s.slice(0, 160) + "…" : s;
        return '<td title="' + tgbEsc(s) + '">' + tgbEsc(full) + "</td>";
      }).join("") + "</tr>";
    }).join("") : '<tr><td class="tgb-db-empty" colspan="' + st.cols.length + '">暂无数据</td></tr>') +
    "</tbody></table>";
}
function tgbDbFootHtml() {
  const st = tgbDbState();
  if (st.view === "sql") {
    return '<span>查询结果 ' + (st.rows ? st.rows.length : 0) + " 行" +
      (st.elapsed ? " · " + st.elapsed + " ms" : "") + "</span>";
  }
  if (!st.table) return "<span>选择数据表查看内容</span>";
  const from = st.total ? st.offset + 1 : 0;
  const to = Math.min(st.offset + st.rows.length, st.total || 0);
  return '<span>表 <b>' + tgbEsc(st.table) + "</b> · 共 " + (st.total || 0) +
    " 行" + (st.total ? " · 显示 " + from + "-" + to : "") + "</span>" +
    '<span class="tgb-db-sp"></span>' +
    '<button class="tgb-db-pg" data-page="-1"' + (st.offset <= 0 ? " disabled" : "") + '><i class="bi bi-chevron-left"></i> 上一页</button>' +
    '<button class="tgb-db-pg" data-page="1"' + (st.offset + st.limit >= (st.total || 0) ? " disabled" : "") + '>下一页 <i class="bi bi-chevron-right"></i></button>';
}
function tgbDbPaint() {
  const grid = $("tgbDbGrid"), foot = $("tgbDbFoot"), st = tgbDbState();
  if (grid) grid.innerHTML = tgbDbGridHtml();
  if (foot) foot.innerHTML = tgbDbFootHtml();
  const err = $("tgbDbErr");
  if (err) { err.style.display = st.error ? "block" : "none"; err.textContent = st.error || ""; }
  // 同步表下拉（含行数）
  const sel = $("tgbDbTable");
  if (sel) {
    const opts = st.tables.map(function (t) {
      const nm = t.name + (t.rows !== null && t.rows !== undefined ? " (" + t.rows + ")" : "");
      return '<option value="' + tgbEsc(t.name) + '"' + (t.name === st.table ? " selected" : "") + ">" +
        tgbEsc(nm) + "</option>";
    }).join("");
    sel.innerHTML = opts || '<option value="">（无数据表）</option>';
  }
  // 自定义表（非 tgbot_ 系统表）才允许删除
  const delBtn = $("tgbDbDropTable");
  if (delBtn) {
    const canDrop = st.conn.indexOf("__tgbot__") === 0 && !!st.table && !/^(tgbot_|sqlite_)/i.test(st.table);
    delBtn.style.display = canDrop ? "" : "none";
  }
}
function tgbDbLoadSchema() {
  const st = tgbDbState();
  st.error = ""; st.busy = true; tgbDbPaint();
  tgbApi("/api/db/schema?conn=" + encodeURIComponent(st.conn)).then(function (d) {
    st.busy = false;
    if (!d || d.error) { st.error = (d && d.error) || "读取数据库结构失败"; tgbDbPaint(); return; }
    st.tables = d.tables || []; st.dbname = d.dbname || "";
    if (!st.tables.some(function (t) { return t.name === st.table; })) {
      st.table = st.tables.length ? st.tables[0].name : "";
    }
    if (st.view === "sql") { tgbDbPaint(); return; }
    if (!st.table) { st.cols = []; st.rows = []; st.total = 0; tgbDbPaint(); return; }
    tgbDbLoadRows();
  }).catch(function (e) {
    st.busy = false; st.error = tgbErr(e, "读取数据库结构失败"); tgbDbPaint();
  });
}
function tgbDbLoadRows() {
  const st = tgbDbState();
  if (!st.table) { st.cols = []; st.rows = []; st.total = 0; tgbDbPaint(); return; }
  st.error = ""; st.busy = true; tgbDbPaint();
  tgbApi("/api/db/rows?conn=" + encodeURIComponent(st.conn) +
    "&table=" + encodeURIComponent(st.table) +
    "&limit=" + st.limit + "&offset=" + st.offset).then(function (d) {
    st.busy = false;
    if (!d || d.error) { st.error = (d && d.error) || "读取表数据失败"; tgbDbPaint(); return; }
    st.cols = d.columns || []; st.rows = d.rows || []; st.total = d.total || 0;
    tgbDbPaint();
  }).catch(function (e) {
    st.busy = false; st.error = tgbErr(e, "读取表数据失败"); tgbDbPaint();
  });
}
function tgbDbRunSql() {
  const st = tgbDbState();
  const inp = $("tgbDbSql");
  st.sql = inp ? inp.value.trim() : st.sql;
  if (!st.sql) { toast("请输入只读 SQL 查询语句", "err"); return; }
  st.error = ""; st.busy = true; st.view = "sql"; tgbDbPaint();
  tgbApi("/api/db/query", { conn: st.conn, sql: st.sql, limit: st.limit }, "POST").then(function (d) {
    st.busy = false;
    if (!d || d.error) { st.error = (d && d.error) || "SQL 执行失败"; tgbDbPaint(); return; }
    st.cols = d.columns || []; st.rows = d.rows || []; st.total = d.row_count || 0;
    st.elapsed = d.elapsed_ms || 0;
    tgbDbPaint();
  }).catch(function (e) {
    st.busy = false; st.error = tgbErr(e, "SQL 执行失败"); tgbDbPaint();
  });
}

/* ---------------- AI 改画布：对话式新增 / 修改当前画布 ---------------- */
const TGB_AI_OPEN_KEY = "ide.tgbot.aiChatOpen";
const TGB_AI_POS_KEY = "ide.tgbot.aiChatPos";
const TGB_AI_PERM_KEY = "ide.tgbot.aiChatPerm";
function tgbAiChatToggle(force, silent) {
  const want = force === true ? true : (force === false ? false : !TGB.aiChatOpen);
  TGB.aiChatOpen = want;
  try { localStorage.setItem(TGB_AI_OPEN_KEY, want ? "1" : "0"); } catch (_) {}
  const tb = $("tgbAiChat");
  if (tb) tb.classList.toggle("ai-on", want);   // 侧板打开时工具栏按钮高亮
  const p = $("tgbAiChatPanel");
  if (p) {
    p.style.display = want ? "" : "none";
    if (p._aiInTimer) { clearTimeout(p._aiInTimer); p._aiInTimer = null; }
    p.classList.remove("tgb-ai-in");
    if (want) {
      tgbAiChatMakeDraggable();
      tgbAiChatPosRestore();
      if (!silent) {
        // 入场动画只播一次，播完即移除 class；与拖动完全无关，松手不会重播抖动
        void p.offsetWidth;   // 强制回流，确保重开时动画可重新触发
        p.classList.add("tgb-ai-in");
        p._aiInTimer = setTimeout(function () {
          p.classList.remove("tgb-ai-in");
          p._aiInTimer = null;
        }, 260);
      }
      tgbAiChatRender();
      if (!silent) {
        const ta = $("tgbAiChatInput");
        if (ta) setTimeout(function () { ta.focus(); }, 0);
      }
    }
  }
}
// 恢复上次记住的位置 / 尺寸（仅当用户曾拖动过，且钳制在当前视口内）
function tgbAiChatPosRestore() {
  const panel = $("tgbAiChatPanel");
  if (!panel || panel.dataset.free === "1") return;
  let st = null;
  try { st = JSON.parse(localStorage.getItem(TGB_AI_POS_KEY) || "null"); } catch (_) {}
  if (!st || st.left === undefined || st.top === undefined) return;
  const VW = window.innerWidth, VH = window.innerHeight;
  const w = Math.max(280, Math.min(Number(st.width) || 330, VW));
  const h = Math.max(220, Math.min(Number(st.height) || 600, VH));
  const left = Math.max(0, Math.min(Number(st.left) || 0, Math.max(0, VW - w)));
  const top = Math.max(0, Math.min(Number(st.top) || 0, Math.max(0, VH - h)));
  panel.style.position = "fixed";
  panel.style.width = Math.round(w) + "px";
  panel.style.height = Math.round(h) + "px";
  panel.style.left = Math.round(left) + "px";
  panel.style.top = Math.round(top) + "px";
  panel.style.right = "auto";
  panel.style.bottom = "auto";
  panel.style.zIndex = "10010";   // 高于节点编辑大悬浮框(9999)，大悬浮框打开时 AI 面板仍可拖动 / 操作
  panel.dataset.free = "1";
}
// 工作台就绪后恢复 AI 侧板的打开状态 / 权限（刷新保持）
function tgbAiChatRestoreState() {
  try {
    const pm = localStorage.getItem(TGB_AI_PERM_KEY);
    if (pm === "readonly" || pm === "full") TGB.aiChatPerm = pm;
  } catch (_) {}
  let open = false;
  try { open = localStorage.getItem(TGB_AI_OPEN_KEY) === "1"; } catch (_) {}
  if (open) tgbAiChatToggle(true, true);
  tgbAiHistLoadForBot(tgbAiHistBotId());   // 启动恢复上次对话（真正的 Bot 会话在 tgbSelectBot 里再载入）
}
/* 侧板拖动：按住标题栏移动位置，左下角角标调整大小；
   首次拖动时把 right/bottom 锚定改成显式 left/top/width/height（自由浮动） */
function tgbAiChatMakeDraggable() {
  const panel = $("tgbAiChatPanel");
  if (!panel || panel.dataset.dragReady === "1") return;
  const hd = $("tgbAiChatHd"), grip = $("tgbAiChatRs");
  if (!hd || !grip) return;
  panel.dataset.dragReady = "1";
  const MIN_W = 280, MIN_H = 220;
  let mode = null, sx = 0, sy = 0, r0 = null;
  // 从工作台内锚定切换到 position:fixed——以浏览器窗口为参照系，
  // 从而可以在整个网页范围内自由拖动（不受工作台容器边界限制）
  const toFree = function () {
    if (panel.dataset.free === "1") return;   // 已是自由定位，保持用户拖过的位置
    const r = panel.getBoundingClientRect();
    panel.style.position = "fixed";
    panel.style.width = Math.round(r.width) + "px";
    panel.style.height = Math.round(r.height) + "px";
    panel.style.left = Math.round(r.left) + "px";
    panel.style.top = Math.round(r.top) + "px";
    panel.style.right = "auto";
    panel.style.bottom = "auto";
    panel.style.zIndex = "10010";   // 高于节点编辑大悬浮框(9999)，低于变量提示(10050)/按钮可视化(10060)
    panel.dataset.free = "1";
  };
  const clamp = function (v, lo, hi) { return Math.max(lo, Math.min(hi, v)); };
  const onMove = function (e) {
    if (!mode) return;
    const VW = window.innerWidth, VH = window.innerHeight;
    if (mode === "move") {
      const w = parseFloat(panel.style.width) || r0.w, h = parseFloat(panel.style.height) || r0.h;
      // 全网页可拖：钳制在浏览器窗口可视范围内
      panel.style.left = clamp(r0.left + (e.clientX - sx), 0, Math.max(0, VW - w)) + "px";
      panel.style.top = clamp(r0.top + (e.clientY - sy), 0, Math.max(0, VH - h)) + "px";
    } else {
      const L = parseFloat(panel.style.left) || 0, T = parseFloat(panel.style.top) || 0;
      // 右下角角标：往右拉变宽，往下拉变高（不出窗口右/下边）
      const w = clamp(r0.w + (e.clientX - sx), MIN_W, VW - L);
      const h = clamp(r0.h + (e.clientY - sy), MIN_H, VH - T);
      panel.style.width = Math.round(w) + "px";
      panel.style.height = Math.round(h) + "px";
    }
    e.preventDefault();
  };
  const onUp = function () {
    mode = null;
    panel.classList.remove("tgb-ai-drag");
    document.removeEventListener("mousemove", onMove);
    document.removeEventListener("mouseup", onUp);
    // 记住拖动 / 缩放后的位置与尺寸，刷新后原样恢复
    try {
      const r = panel.getBoundingClientRect();
      localStorage.setItem(TGB_AI_POS_KEY, JSON.stringify({
        left: Math.round(r.left), top: Math.round(r.top),
        width: Math.round(r.width), height: Math.round(r.height)
      }));
    } catch (_) {}
  };
  const down = function (e, m) {
    if (panel.style.display === "none" || e.button !== 0) return;
    // 拖动一开始就彻底结束入场动画，避免动画与拖动/松手相互干扰
    if (panel._aiInTimer) { clearTimeout(panel._aiInTimer); panel._aiInTimer = null; }
    panel.classList.remove("tgb-ai-in");
    toFree();
    const r = panel.getBoundingClientRect();
    r0 = { left: parseFloat(panel.style.left) || 0, top: parseFloat(panel.style.top) || 0,
           w: r.width, h: r.height };
    mode = m; sx = e.clientX; sy = e.clientY;
    panel.classList.add("tgb-ai-drag");
    document.addEventListener("mousemove", onMove);
    document.addEventListener("mouseup", onUp);
    e.preventDefault();
  };
  hd.addEventListener("mousedown", function (e) {
    if (e.target.closest && e.target.closest("button")) return; // 按钮保持可点
    down(e, "move");
  });
  grip.addEventListener("mousedown", function (e) { down(e, "resize"); });
}
function tgbAiChatSyncBot() {
  const el = $("tgbAiChatBotName");
  if (!el) return;
  const name = String((TGB.draft && TGB.draft.name) || "").trim();
  el.textContent = name || "未命名 Bot";
  el.title = el.textContent;
}
function tgbAiChatSetPerm(perm) {
  TGB.aiChatPerm = perm === "readonly" ? "readonly" : "full";
  try { localStorage.setItem(TGB_AI_PERM_KEY, TGB.aiChatPerm); } catch (_) {}
  tgbAiChatRender();
}
/* ---------- AI 对话记录保存 / 历史会话（按 Bot 分别存 localStorage，刷新不丢） ---------- */
const TGB_AI_HIST_KEY = "ide.tgbot.aiChatHist";   // { botId: { sessions:[{id,title,ts,msgs}], cur:"id" } }
const TGB_AI_HIST_MAX = 30;         // 每个 Bot 最多保留的历史会话数
const TGB_AI_HIST_MSGS_MAX = 120;   // 每个会话最多保留的消息条数
const TGB_AI_HIST_BYTES = 2000000;  // 单 Bot 序列化上限，超限先剥离旧消息附图再丢最旧消息
function tgbAiHistBotId() {
  return (TGB.draft && TGB.draft.id) || "_none";
}
function tgbAiHistAll() {
  try {
    const v = JSON.parse(localStorage.getItem(TGB_AI_HIST_KEY) || "{}");
    return (v && typeof v === "object" && !Array.isArray(v)) ? v : {};
  } catch (_) { return {}; }
}
function tgbAiHistSaveAll(all) {
  try { localStorage.setItem(TGB_AI_HIST_KEY, JSON.stringify(all)); }
  catch (_) {
    // 配额溢出：剔除占位最大的 Bot 历史再试一次，仍失败则放弃（不影响当前对话显示）
    try {
      let bigKey = "", bigLen = 0;
      Object.keys(all).forEach(function (k) {
        const l = JSON.stringify(all[k] || {}).length;
        if (l > bigLen) { bigLen = l; bigKey = k; }
      });
      if (bigKey) delete all[bigKey];
      localStorage.setItem(TGB_AI_HIST_KEY, JSON.stringify(all));
    } catch (_e) {}
  }
}
// 会话标题：第一条用户消息的首行
function tgbAiSessionTitle(msgs) {
  const u = (msgs || []).find(function (m) { return m.role === "user" && m.content; });
  const t = String((u && u.content) || "").split("\n")[0].trim();
  return t ? (t.length > 30 ? t.slice(0, 30) + "…" : t) : "新对话";
}
// 压缩会话消息：去掉 loading 气泡，超限先剥离旧消息附图，再丢最旧消息
function tgbAiHistShrink(msgs) {
  const list = (msgs || []).filter(function (m) { return m.kind !== "loading"; })
    .slice(-TGB_AI_HIST_MSGS_MAX)
    .map(function (m) { return { role: m.role, content: m.content, imgs: m.imgs, kind: m.kind }; });
  const size = function () { try { return JSON.stringify(list).length; } catch (_) { return 0; } };
  while (size() > TGB_AI_HIST_BYTES) {
    const idx = list.findIndex(function (m) { return Array.isArray(m.imgs) && m.imgs.length; });
    if (idx >= 0) delete list[idx].imgs;
    else if (list.length > 1) list.shift();
    else break;
  }
  return list;
}
// 把当前对话写进当前 Bot 的存储（空对话不入库，避免历史里出现空会话）
function tgbAiHistPersist() {
  const msgs = TGB.aiChatMsgs || [];
  const all = tgbAiHistAll();
  const bid = tgbAiHistBotId();
  const st = all[bid] || (all[bid] = { sessions: [], cur: "" });
  if (!TGB.aiChatSid) {
    TGB.aiChatSid = "s" + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
  }
  st.cur = TGB.aiChatSid;
  const i = st.sessions.findIndex(function (s) { return s.id === TGB.aiChatSid; });
  if (!msgs.length) {
    if (i >= 0) st.sessions.splice(i, 1);   // 清空后的会话不留在历史里
  } else {
    const rec = { id: TGB.aiChatSid, title: tgbAiSessionTitle(msgs), ts: Date.now(), msgs: tgbAiHistShrink(msgs) };
    if (i >= 0) st.sessions[i] = rec; else st.sessions.push(rec);
  }
  st.sessions.sort(function (a, b) { return b.ts - a.ts; });
  if (st.sessions.length > TGB_AI_HIST_MAX) st.sessions.length = TGB_AI_HIST_MAX;
  tgbAiHistSaveAll(all);
}
// 读取某个 Bot 的当前会话到内存（启动恢复 / 切 Bot 时调用）
function tgbAiHistLoadForBot(botId) {
  const st = tgbAiHistAll()[botId || "_none"];
  TGB.aiChatSid = (st && st.cur) || "";
  let msgs = [];
  if (st && st.cur) {
    const s = st.sessions.find(function (x) { return x.id === st.cur; });
    if (s) msgs = (s.msgs || []).slice();
  }
  TGB.aiChatMsgs = msgs;
  TGB.aiChatImgs = [];
  tgbAiChatRenderImgs();
  tgbAiChatRender();
}
// 新建对话：当前对话先入库，再切到空白会话（发首条消息时才真正入库）
function tgbAiHistNew() {
  if (TGB.aiChatBusy) { toast("AI 正在修改画布，请稍候…", "ok"); return; }
  tgbAiHistPersist();
  TGB.aiChatSid = "";
  TGB.aiChatMsgs = [];
  TGB.aiChatImgs = [];
  tgbAiChatRenderImgs();
  tgbAiHistRenderPop();
  tgbAiChatRender();
}
// 切到某个历史会话
function tgbAiHistOpen(sid) {
  if (TGB.aiChatBusy) { toast("AI 正在修改画布，请稍候…", "ok"); return; }
  tgbAiHistPersist();
  const st = tgbAiHistAll()[tgbAiHistBotId()];
  const s = st && st.sessions.find(function (x) { return x.id === sid; });
  TGB.aiChatSid = sid;
  TGB.aiChatMsgs = s ? (s.msgs || []).slice() : [];
  TGB.aiChatImgs = [];
  tgbAiChatRenderImgs();
  tgbAiChatRender();
}
// 删除某个历史会话（删到当前会话则清空画面）
function tgbAiHistDel(sid) {
  const all = tgbAiHistAll();
  const st = all[tgbAiHistBotId()];
  if (!st) return;
  const i = st.sessions.findIndex(function (x) { return x.id === sid; });
  if (i < 0) return;
  st.sessions.splice(i, 1);
  tgbAiHistSaveAll(all);
  if (TGB.aiChatSid === sid) {
    TGB.aiChatSid = "";
    TGB.aiChatMsgs = [];
    TGB.aiChatImgs = [];
    tgbAiChatRenderImgs();
    tgbAiChatRender();
  }
  tgbAiHistRenderPop();
}
function tgbAiHistRenderPop() {
  const pop = $("tgbAiChatHistPop");
  if (!pop) return;
  const st = tgbAiHistAll()[tgbAiHistBotId()];
  const sessions = (st && st.sessions) || [];
  if (!sessions.length) {
    pop.innerHTML = '<div class="tgb-ai-hist-empty"><i class="bi bi-clock-history"></i> 暂无历史对话<br><small>发送第一条消息后自动保存</small></div>';
    return;
  }
  const fmt = function (ts) {
    const d = new Date(ts);
    const p = function (n) { return (n < 10 ? "0" : "") + n; };
    return (d.getMonth() + 1) + "-" + p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes());
  };
  pop.innerHTML = sessions.map(function (s) {
    const cur = s.id === TGB.aiChatSid;
    return '<div class="tgb-ai-hist-item' + (cur ? " cur" : "") + '" data-sid="' + tgbEsc(s.id) + '" title="' + tgbEsc(s.title) + '">' +
      '<div class="tgb-ai-hist-main"><div class="tgb-ai-hist-t">' + tgbEsc(s.title) + "</div>" +
      '<div class="tgb-ai-hist-meta">' + fmt(s.ts) + " · " + ((s.msgs || []).length) + " 条</div></div>" +
      (cur ? '<i class="bi bi-check2 tgb-ai-hist-cur" title="当前对话"></i>' : "") +
      '<button type="button" class="tgb-ai-hist-del" data-del="' + tgbEsc(s.id) + '" title="删除该对话"><i class="bi bi-trash3"></i></button>' +
      "</div>";
  }).join("");
}
/* ---------- AI 聊天图片：选择 / 粘贴 / 拖入 / 预览 / 压缩 ---------- */
const TGB_AI_MAX_IMGS = 6;
function tgbAiChatDownscale(dataUrl) {
  return new Promise(function (resolve) {
    if (!dataUrl || dataUrl.length < 1600000) { resolve(dataUrl); return; }
    const im = new Image();
    im.onload = function () {
      const MAX = 2048;
      const k = Math.min(1, MAX / Math.max(im.width, im.height));
      const cv = document.createElement("canvas");
      cv.width = Math.max(1, Math.round(im.width * k));
      cv.height = Math.max(1, Math.round(im.height * k));
      cv.getContext("2d").drawImage(im, 0, 0, cv.width, cv.height);
      try { resolve(cv.toDataURL("image/jpeg", 0.92)); } catch (_) { resolve(dataUrl); }
    };
    im.onerror = function () { resolve(dataUrl); };
    im.src = dataUrl;
  });
}
function tgbAiChatAddImgs(fileList) {
  const files = Array.from(fileList || []).filter(function (f) {
    return (f.type || "").indexOf("image/") === 0;
  });
  if (!files.length) { toast("请选择图片文件（PNG / JPG / WEBP / GIF）", "warn"); return; }
  files.forEach(function (f) {
    if (TGB.aiChatImgs.length >= TGB_AI_MAX_IMGS) {
      toast("一次最多附带 " + TGB_AI_MAX_IMGS + " 张图片", "warn"); return;
    }
    const rd = new FileReader();
    rd.onload = function () {
      tgbAiChatDownscale(String(rd.result || "")).then(function (u) {
        if (!u || TGB.aiChatImgs.length >= TGB_AI_MAX_IMGS) return;
        TGB.aiChatImgs.push({ src: u, name: f.name || "Image.png" });
        tgbAiChatRenderImgs();
        const ta = $("tgbAiChatInput"); if (ta) ta.focus();
      });
    };
    rd.readAsDataURL(f);
  });
}
function tgbAiChatRenderImgs() {
  const box = $("tgbAiChatImgs");
  if (!box) return;
  box.style.display = TGB.aiChatImgs.length ? "" : "none";
  box.innerHTML = "";
  TGB.aiChatImgs.forEach(function (it, i) {
    const d = document.createElement("div");
    d.className = "tgb-ai-img-thumb";
    const im = document.createElement("img");
    im.src = it.src; im.alt = it.name || "图片";
    im.title = "点击查看大图";
    im.addEventListener("click", function () { tgbAiChatPreview(it.src); });
    const rm = document.createElement("button");
    rm.type = "button"; rm.className = "tgb-ai-img-rm"; rm.textContent = "×";
    rm.title = "移除图片";
    rm.addEventListener("click", function () {
      TGB.aiChatImgs.splice(i, 1);
      tgbAiChatRenderImgs();
    });
    d.appendChild(im); d.appendChild(rm); box.appendChild(d);
  });
}
function tgbAiChatPreview(src) {
  if (!src) return;
  const old = document.getElementById("tgbAiChatLb");
  if (old) old.remove();
  const lb = document.createElement("div");
  lb.id = "tgbAiChatLb"; lb.className = "tgb-ai-lb";
  const im = document.createElement("img");
  im.src = src; im.alt = "图片预览";
  const closeBtn = document.createElement("button");
  closeBtn.type = "button";
  closeBtn.className = "tgb-ai-lb-close";
  closeBtn.title = "关闭预览";
  closeBtn.setAttribute("aria-label", "关闭预览");
  closeBtn.innerHTML = '<i class="bi bi-x-lg"></i>';
  const tip = document.createElement("div");
  tip.className = "tgb-ai-lb-tip";
  tip.textContent = "点右上角 ×、空白处或按 Esc 关闭";
  lb.appendChild(im); lb.appendChild(closeBtn); lb.appendChild(tip);
  const close = function () {
    lb.remove();
    document.removeEventListener("keydown", onKey);
  };
  const onKey = function (e) { if (e.key === "Escape") close(); };
  closeBtn.addEventListener("click", function (e) { e.stopPropagation(); close(); });
  lb.addEventListener("click", close);
  document.addEventListener("keydown", onKey);
  document.body.appendChild(lb);
}
function tgbAiChatRender() {
  tgbAiChatSyncBot();
  const ro = TGB.aiChatPerm === "readonly";
  const roBtn = $("tgbAiChatPermRo"), fullBtn = $("tgbAiChatPermFull");
  if (roBtn) roBtn.classList.toggle("on", ro);
  if (fullBtn) fullBtn.classList.toggle("on", !ro);
  const ta = $("tgbAiChatInput");
  if (ta && !TGB.aiChatBusy) {
    ta.placeholder = ro ? "询问当前画布或获取建议（可附图，只读不动画布）…" : "描述要新增或修改的功能…（可附图片）";
  }
  const box = $("tgbAiMsgs");
  if (!box) return;
  if (!TGB.aiChatMsgs.length) {
    box.innerHTML = '<div class="tgb-ai-empty"><i class="bi bi-stars"></i>' +
      "用一句话让 AI 帮你改画布，例如：<br>「加一个 /help 命令回复帮助菜单」<br>「把欢迎语改成包含用户名字」<br>「新增一个抽奖功能」<br>" +
      '<small>AI 会结合当前画布节点输出修改后的完整画布，可 Ctrl+Z 撤销</small></div>';
  } else {
    box.innerHTML = TGB.aiChatMsgs.map(function (m) {
      if (m.kind === "loading") {
        return '<div class="tgb-ai-bubble bot loading"><span class="tgb-wiz-spin"></span> AI 正在修改画布…</div>';
      }
      if (m.kind === "err") {
        return '<div class="tgb-ai-bubble bot err"><i class="bi bi-exclamation-triangle"></i> ' + tgbEsc(m.content) + "</div>";
      }
      const cls = m.role === "user" ? "me" : "bot";
      let html = tgbEsc(m.content).replace(/\n/g, "<br>");
      const imgs = Array.isArray(m.imgs) ? m.imgs : [];
      if (imgs.length) {
        html += '<div class="tgb-ai-b-imgs">' + imgs.map(function (u, i) {
          return '<img class="tgb-ai-b-img" src="' + tgbEsc(u) + '" alt="图片' + (i + 1) + '">';
        }).join("") + "</div>";
      }
      return '<div class="tgb-ai-bubble ' + cls + '">' + html + "</div>";
    }).join("");
    box.onclick = function (e) {
      const im = e.target.closest && e.target.closest(".tgb-ai-b-img");
      if (im) tgbAiChatPreview(im.src);
    };
  }
  box.scrollTop = box.scrollHeight;
  tgbAiHistPersist();   // 每次消息变化都落盘，刷新 / 切 Bot 不丢
}
function tgbAiChatApply(graph) {
  const _cid = (tgbCanvasCurrent() || {}).id || "main";
  tgbSetGraph(tgbCanvasRekey(graph, _cid));
  TGB.selectedId = ""; TGB.selectedIds = []; TGB.selectedEdge = "";
  TGB.linkFrom = null; TGB.tmpWire = null;
  TGB.panX = 0; TGB.panY = 0; TGB.scale = 1;
  tgbRenderApp();
  tgbMarkDirty();
}
function tgbAiChatSend() {
  const ta = $("tgbAiChatInput");
  const desc = ((ta && ta.value) || "").trim();
  const imgs = TGB.aiChatImgs.slice();
  const imgUrls = imgs.map(function (x) { return x.src; });
  const ro = TGB.aiChatPerm === "readonly";
  if (TGB.aiChatBusy) { toast(ro ? "AI 正在分析画布，请稍候…" : "AI 正在修改画布，请稍候…", "ok"); return; }
  if (!desc && !imgs.length) {
    toast(ro ? "请输入要咨询的问题，或附上一张图片" : "请先描述要新增或修改的功能，或附上一张图片", "err");
    if (ta) ta.focus(); return;
  }
  if (!TGB.draft) { toast("请先打开或新建一个 Bot", "err"); return; }
  const aiDesc = desc || (ro ? "请参考所附图片分析当前画布" : "请参考所附图片修改当前画布");
  const hist = TGB.aiChatMsgs.filter(function (m) { return !m.kind && m.content; }).slice(-6)
    .map(function (m) { return { role: m.role, content: m.content }; });
  TGB.aiChatMsgs.push({ role: "user", content: desc || "（见图）", imgs: imgs.length ? imgUrls : undefined });
  TGB.aiChatMsgs.push({ role: "assistant", content: "", kind: "loading" });
  TGB.aiChatBusy = true;
  const sendBtn = $("tgbAiChatSend");
  if (sendBtn) { sendBtn.disabled = true; sendBtn.innerHTML = '<span class="tgb-wiz-spin"></span>'; }
  if (ta) ta.value = "";
  TGB.aiChatImgs = [];
  tgbAiChatRenderImgs();
  tgbAiChatRender();
  const body = { graph: tgbGraph(), desc: aiDesc, history: hist, images: imgUrls,
    bot_name: TGB.draft.name || "", bot_type: TGB.draft.bot_type || "" };
  const path = ro ? "/api/tgbot/ai_consult" : "/api/tgbot/ai_edit";
  tgbApi(path, body, "POST")
    .then(function (d) {
      TGB.aiChatBusy = false;
      if (sendBtn) { sendBtn.disabled = false; sendBtn.innerHTML = '<i class="bi bi-arrow-up"></i>'; }
      TGB.aiChatMsgs.pop();                      // 移除 loading 气泡
      if (!d || !d.ok) {
        TGB.aiChatMsgs.pop();                    // 本次请求未生效，用户消息也不留在上下文
        let errMsg = (d && d.error) || (ro ? "AI 咨询失败，请稍后重试" : "AI 修改失败，请稍后重试");
        // 只读接口 404 → 后端未重启，明确提示，绝不误走可改画布的 ai_edit
        if (ro && /服务请求失败|HTTP 404|404/.test(errMsg)) {
          errMsg = "只读咨询接口未生效，请重启 5001 服务后重试（当前不会改动画布）";
        }
        TGB.aiChatMsgs.push({ role: "assistant", kind: "err", content: errMsg });
        tgbAiChatRender();
        return;
      }
      if (ro) {
        // 只读：仅展示 AI 的回答 / 建议，绝不套用画布、不标记脏数据
        TGB.aiChatMsgs.push({ role: "assistant", content: (d.answer || "（无回答）") +
          "\n（只读模式 · 未改动画布；如需 AI 直接修改，可切到「全部权限」）" });
        tgbAiChatRender();
        return;
      }
      const draft = d.draft || {};
      tgbAiChatApply(draft.graph || { nodes: [], edges: [] });
      const warns = String(d.warning || "").trim();
      const txt = (draft.summary || "已按要求修改画布") +
        "\n" + (draft.node_count || 0) + " 个节点 · " + (draft.edge_count || 0) + " 条连线" +
        (warns ? "\n⚠ " + warns : "") +
        "\n（可 Ctrl+Z 撤销，点「保存」后生效）";
      TGB.aiChatMsgs.push({ role: "assistant", content: txt });
      tgbAiChatRender();
      toast("AI 已修改画布，可 Ctrl+Z 撤销，记得保存", "ok");
    });
}

/* ---------------- 侧栏初始化 ---------------- */
function tgbBindSidebar() {
  const on = function (id, ev, fn) { const e = $(id); if (e) e.addEventListener(ev, fn); };
  on("tgbNewBtn", "click", function () {
    tgbLoadMeta().then(tgbWizard);
  });
  on("tgbWorkbenchBtn", "click", function () { tgbOpenWorkbench(); });
  on("tgbRefresh", "click", function () {
    tgbLoadMeta(); tgbLoadBots();
  });
  on("tgbSearch", "input", function (e) { TGB.keyword = e.target.value; tgbRenderSide(); });
  const tabs = $("tgbFilterTabs");
  if (tabs && tabs.dataset.bound !== "1") {
    tabs.dataset.bound = "1";
    tabs.addEventListener("click", function (e) {
      const b = e.target.closest("button[data-f]");
      if (!b) return;
      TGB.filter = b.dataset.f;
      tabs.querySelectorAll("button").forEach(function (x) { x.classList.toggle("active", x === b); });
      tgbRenderSide();
    });
  }
  const list = $("tgbBotList");
  if (list && list.dataset.bound !== "1") {
    list.dataset.bound = "1";
    // 侧栏按钮不参与文本选中 / 原生拖拽，避免按住拖动时锁死浏览器
    list.addEventListener("mousedown", function (e) {
      if (e.target.closest && e.target.closest("button")) { e.preventDefault(); tgbDragStateClean(); }
    });
    list.addEventListener("click", function (e) {
      const op = e.target.closest("button[data-op]");
      const card = e.target.closest(".tgb-card");
      if (!card) return;
      const id = card.dataset.id, bot = tgbBotById(id);
      if (op) {
        e.stopPropagation();
        const kind = op.dataset.op;
        if (kind === "open") { tgbOpenWorkbench(id); return; }
        if (kind === "admin") { window.open("/tgbot-admin/" + encodeURIComponent(id), "_blank", "noopener"); return; }
        if (kind === "toggle") {
          const want = !bot.enabled;
          tgbApi("/api/tgbot/bots/" + encodeURIComponent(id) + "/toggle",
            { enabled: want }, "POST").then(function (res) {
            if (!res || !res.ok) { toast(tgbErr(res && res.error, "操作失败，请稍后重试"), "err"); return; }
            toast(want ? "已启用" : "已停用", "ok");
            if (res && res.bot) {
              const b = res.bot;
              const cur = tgbBotById(b.id);
              if (cur) { cur.enabled = !!b.enabled; cur.last_error = b.last_error || ""; }
              if (TGB.draft && TGB.draft.id === id) { TGB.draft.enabled = !!b.enabled; tgbSyncTopToggle(); }
            }
            tgbLoadBots(true);
            if (TGB.currentId === id && TGB.bottomTab === "logs") tgbLoadLogs(id);
          });
          return;
        }
        if (kind === "copy") {
          tgbApi("/api/tgbot/bots/" + encodeURIComponent(id) + "/duplicate", {}, "POST").then(function (res) {
            if (!res || !res.ok) { toast(tgbErr(res && res.error, "复制失败，请稍后重试"), "err"); return; }
            toast("已复制 Bot", "ok"); tgbLoadBots(true);
          });
          return;
        }
        if (kind === "export") {
          tgbExportModal(bot);
          return;
        }
        if (kind === "del") {
          Promise.resolve(uiConfirm("删除 Bot", "确定删除「" + bot.name + "」及其全部运行日志吗？此操作不可恢复。",
            "删除", true)).then(function (ok) {
            if (!ok) return;
            return tgbApi("/api/tgbot/bots/" + encodeURIComponent(id), {}, "DELETE").then(function (res) {
              if (!res || !res.ok) { toast(tgbErr(res && res.error, "删除失败，请稍后重试"), "err"); return; }
              toast("已删除 Bot", "ok");
              if (TGB.currentId === id) TGB.currentId = "";
              tgbLoadBots(true);
            });
          });
          return;
        }
      }
      tgbOpenWorkbench(id);
    });
  }
  // 打开面板时静默刷新（确保后台状态与多端改动同步）
  const act = $("actTgBot");
  if (act && act.dataset.bound !== "1") {
    act.dataset.bound = "1";
    act.addEventListener("click", function () { tgbLoadMeta(); tgbLoadBots(true); });
  }
}

(function tgbInit() {
  tgbBindResizer();
  tgbBindSidebar();
  tgbLoadMeta();
  tgbLoadBots(true);
  window.openTgBotWorkbench = tgbOpenWorkbench;
  window.tgbOpenBotById = tgbOpenWorkbench;
  window.tgbSideRefresh = function () { tgbLoadMeta(); tgbLoadBots(true); };
  // 变量管理：占位符真实内容浮层 —— Esc / 点击外部 / 滚动列表时关闭
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" || e.key === "Esc") tgbCloseVarPop();
  });
  document.addEventListener("click", function (e) {
    const pop = document.getElementById("tgbVarPop");
    if (!pop) return;
    if (pop.contains(e.target)) return;
    if (e.target && e.target.closest && e.target.closest(".tgb-vm-ph-var")) return;
    tgbCloseVarPop();
  });
  const _tgbVarsPane = document.getElementById("tgbVarsPane");
  if (_tgbVarsPane) {
    // 仅变量管理面板自身滚动时关闭浮层；页面/其他区域滚动（含点击按钮时的自动滚动）不误关
    _tgbVarsPane.addEventListener("scroll", function () { tgbCloseVarPop(); }, true);
  }
  // 后台轮询状态（运行中 / 连接异常 / 启停）会随心跳变化，轻量定时同步右上角按钮与侧栏状态
  setInterval(function () {
    try {
      if (document.hidden || TGB.pointerDown) return;
      if (!document.querySelector(".tgb-host.active")) return;
      tgbLoadBots(true, { statusOnly: true }).then(function () {
        if (TGB.bottomTab === "logs") tgbUpdateLogStat();
        // 消息列表不随心跳整表重渲染：避免每 8 秒重新请求图片 / 视频等媒体资源
        tgbRefreshMsgBadge();
      });
    } catch (_) {}
  }, 8000);
  // 启用时长按秒实时跳动（仅运行日志面板可见时更新）
  setInterval(function () {
    try {
      if (document.hidden || TGB.bottomTab !== "logs") return;
      if (!document.querySelector(".tgb-host.active")) return;
      tgbUpdateLogStat();
    } catch (_) {}
  }, 1000);
})();
