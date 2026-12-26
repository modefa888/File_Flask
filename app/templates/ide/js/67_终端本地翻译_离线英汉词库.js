  /* ============================================================================
     67_ 终端本地翻译：纯离线英汉词库（不联网 / 不调用 AI / 零外部依赖）
       · 选中终端里的英文（如 ls --help / man 手册 / 报错信息）→ 右键或悬浮「译」按钮
       · 先按长短语、再按单词替换；保护 -a / --all 等选项名、[FILE] 占位与引号字面量
       · 词库可在 window.LT_DICT 上直接扩充（phrase / words 两个对象），或写进本地文件
     须放在 16_（关闭大 IIFE）之前，才能复用闭包内的 esc / toast / copyText 等。
     ========================================================================== */

  /* ---------- 本地英汉短语库（长短语优先匹配） ---------- */
  const LT_PHRASES = {
    "list information about": "列出关于…的信息",
    "the current directory by default": "默认为当前目录",
    "sort entries alphabetically": "按字母顺序排序条目",
    "mandatory arguments to long options are mandatory for short options too": "长选项的必填参数对短选项同样必填",
    "do not ignore entries starting with": "不忽略以…开头的条目",
    "do not list implied": "不列出隐含的",
    "with -l print": "与 -l 一起时打印",
    "print c-style escapes for nongraphic characters": "以 C 风格转义打印不可显示字符",
    "do not list implied entries ending with": "不列出以…结尾的隐含条目",
    "sort by and show": "按…排序并显示",
    "time of last modification of file status information": "文件状态信息最后一次修改时间",
    "sort by name": "按名称排序",
    "newest first": "最新的排在前面",
    "oldest first": "最旧的排在前面",
    "list entries by columns": "按列列出条目",
    "colorize the output": "为输出着色",
    "default if omitted": "省略时的默认值",
    "more info below": "更多说明见下文",
    "list directories themselves not their contents": "只列出目录本身而不列出其内容",
    "generate output designed for": "生成专用于…的输出",
    "do not sort": "不排序",
    "append indicator": "追加指示符",
    "except do not append": "但不追加",
    "like -l but do not list owner": "与 -l 类似但不列出所有者",
    "group directories before files": "目录排在文件之前",
    "with -lt": "与 -lt 一起时",
    "with -l": "与 -l 一起时",
    "with -c": "与 -c 一起时",
    "with -f": "与 -f 一起时",
    "see size format below": "尺寸格式见下文",
    "see when format below": "时机格式见下文",
    "like -l": "与 -l 类似",
    "do not follow symbolic links": "不跟随符号链接",
    "follow symbolic links": "跟随符号链接",
    "list all entries except": "列出除…外的所有条目",
    "show help": "显示帮助",
    "display this help and exit": "显示此帮助并退出",
    "output version information and exit": "输出版本信息并退出",
    "display version": "显示版本",
    "report bugs to": "将错误报告发送至",
    "usage": "用法",
    "options": "选项",
    "examples": "示例",
    "description": "描述",
    "synopsis": "概要",
    "exit status": "退出状态",
    "exit code": "退出码",
    "see also": "另见",
    "author": "作者",
    "written by": "作者",
    "copyright": "版权所有",
    "license": "许可证",
    "generic program information": "通用程序信息",
    "in human readable format": "以人类可读格式",
    "print sizes in human readable format": "以人类可读格式打印大小",
    "list directories themselves, not their contents": "只列出目录本身，不列出其内容",
    "use a long listing format": "使用长格式列表",
    "is specified": "被指定",
    "by default": "默认",
    "e.g.": "例如",
    "the current directory": "当前目录",
    "human readable": "人类可读",
    "human-readable": "人类可读",
    "print the size": "打印大小",
    "print sizes": "打印大小",
    "in human readable form": "以人类可读的形式",
    "in powers of": "以…的幂为单位",
    "append a size letter": "追加尺寸字母",
    "round up to": "向上取整到",
    "one block": "一个块",
    "block size": "块大小",
    "the number of": "…的数量",
    "the name of": "…的名称",
    "the current": "当前的",
    "the first": "第一个",
    "the last": "最后一个",
    "the end of": "…的末尾",
    "the beginning of": "…的开头",
    "starting with": "以…开头",
    "ending with": "以…结尾",
    "one of": "其中之一",
    "default": "默认",
    "by default": "默认",
    "if omitted": "若省略",
    "if specified": "若指定",
    "if none of": "若未指定",
    "unless otherwise": "除非另有说明",
    "in addition to": "除…之外",
    "instead of": "代替",
    "rather than": "而不是",
    "regardless of": "不论",
    "according to": "根据",
    "based on": "基于",
    "used to": "用于",
    "used for": "用于",
    "used by": "被…使用",
    "in order to": "为了",
    "so that": "以便",
    "such as": "例如",
    "for example": "例如",
    "and so on": "等等",
    "etc": "等等",
    "see below": "见下文",
    "see above": "见上文",
    "see the man page": "参见手册页",
    "for more information": "更多信息",
    "for more details": "更多详情",
    "try": "尝试",
    "unknown option": "未知选项",
    "invalid option": "无效选项",
    "missing argument": "缺少参数",
    "option requires an argument": "选项需要一个参数",
    "too many arguments": "参数过多",
    "no such file or directory": "没有那个文件或目录",
    "permission denied": "权限被拒绝",
    "command not found": "未找到命令",
    "cannot open": "无法打开",
    "cannot create": "无法创建",
    "cannot remove": "无法删除",
    "file exists": "文件已存在",
    "is a directory": "是一个目录",
    "not a directory": "不是目录",
    "connection refused": "连接被拒绝",
    "connection timed out": "连接超时",
    "no route to host": "无法路由到主机",
    "operation not permitted": "操作不允许",
    "out of memory": "内存不足",
    "read-only file system": "只读文件系统",
    "broken pipe": "管道已断开",
    "segmentation fault": "段错误",
    "core dumped": "已转储核心",
    "last login": "上次登录",
    /* ---- 常见 Linux / Shell / 网络报错（补充） ---- */
    "no space left on device": "设备上没有剩余空间（磁盘已满）",
    "too many open files": "打开的文件描述符过多",
    "cannot allocate memory": "无法分配内存",
    "directory not empty": "目录非空",
    "device or resource busy": "设备或资源正被占用",
    "text file busy": "文本文件正被占用（可执行文件运行中）",
    "file too large": "文件过大（超出文件系统限制）",
    "invalid argument": "无效参数",
    "bad file descriptor": "错误的文件描述符",
    "interrupted system call": "系统调用被中断",
    "no such process": "没有该进程",
    "no such device": "没有该设备",
    "no such user": "没有该用户",
    "user already exists": "用户已存在",
    "group already exists": "组已存在",
    "connection reset by peer": "连接被对端重置",
    "address already in use": "地址（端口）已被占用",
    "cannot assign requested address": "无法分配请求的地址",
    "network is unreachable": "网络不可达",
    "no buffer space available": "无可用缓冲区空间",
    "name or service not known": "无法解析主机名或服务（DNS 失败）",
    "temporary failure in name resolution": "域名解析临时失败",
    "authentication failure": "认证失败",
    "authentication failed": "认证失败",
    "permission denied (publickey)": "权限被拒绝（SSH 公钥认证失败）",
    "too many authentication failures": "认证失败次数过多",
    "host key verification failed": "主机密钥校验失败（远端主机指纹变化）",
    "remote host identification has changed": "远程主机标识已变更",
    "connection closed by": "连接被…关闭",
    "software caused connection abort": "软件导致连接中止",
    "is not in the sudoers file": "不在 sudoers 文件中（无 sudo 权限）",
    "this incident will be reported": "此事件将被记录并上报",
    "must be run as root": "必须以 root 身份运行",
    "you need to be root": "需要 root 权限",
    "login incorrect": "登录名或密码错误",
    "access denied": "访问被拒绝",
    "account is locked": "账户已锁定",
    "session expired": "会话已过期",
    "cannot execute binary file": "无法执行该二进制文件（架构或格式不匹配）",
    "exec format error": "可执行文件格式错误",
    "syntax error": "语法错误",
    "unexpected token": "意外的符号（语法错误）",
    "unbound variable": "引用了未定义的变量",
    "unterminated quoted string": "引号字符串未闭合",
    "cannot stat": "无法获取文件状态（文件不存在或无权访问）",
    "cannot access": "无法访问",
    "cannot read": "无法读取",
    "cannot write": "无法写入",
    "cannot find": "无法找到",
    "failed to open": "打开失败",
    "near": "接近",
    "internal error": "内部错误",
    "try again": "请重试",
    "press any key to continue": "按任意键继续",
    "are you sure": "确定要继续吗",
    "killed": "已终止",
    "done": "完成",
    "failed": "失败",
    "success": "成功",
    "error": "错误",
    "warning": "警告",
    "notice": "提示",
    "fatal": "致命错误",
    "running": "运行中",
    "stopped": "已停止",
    "started": "已启动",
    "enabled": "已启用",
    "disabled": "已禁用",
    "active": "活动",
    "inactive": "非活动",
    "list all": "列出全部",
    "list only": "仅列出",
    "show all": "显示全部",
    "show only": "仅显示",
    "do not print": "不打印",
    "do not show": "不显示",
    "do not display": "不显示",
    "print only": "仅打印",
    "print the": "打印",
    "display the": "显示",
    "write to": "写入",
    "read from": "从…读取",
    "send to": "发送至",
    "output to": "输出到",
    "redirect": "重定向",
    "standard output": "标准输出",
    "standard input": "标准输入",
    "standard error": "标准错误",
    "file name": "文件名",
    "file size": "文件大小",
    "file type": "文件类型",
    "owner": "所有者",
    "group": "组",
    "permissions": "权限",
    "symbolic link": "符号链接",
    "hard link": "硬链接",
    "directory": "目录",
    "regular file": "普通文件",
    "hidden files": "隐藏文件",
    "time stamp": "时间戳",
    "last modified": "最后修改",
    "last accessed": "最后访问",
    "status change": "状态变更",
    "recursive": "递归",
    "force": "强制",
    "quiet": "静默",
    "silent": "静默",
    "verbose": "详细",
    "interactive": "交互",
    "reverse order": "逆序",
    "sort by": "按…排序",
    "by size": "按大小",
    "by time": "按时间",
    "by name": "按名称",
    "by extension": "按扩展名",
    "newest": "最新",
    "oldest": "最旧",
    "full path": "完整路径",
    "full time": "完整时间",
    "long format": "长格式",
    "short format": "短格式",
    "single column": "单列",
    "multiple columns": "多列",
    "no color": "不着色",
    "always": "总是",
    "never": "从不",
    "auto": "自动",
    "when": "何时",
    "format": "格式",
    "size": "尺寸",
    "bytes": "字节",
    "kilobytes": "千字节",
    "megabytes": "兆字节",
    "gigabytes": "吉字节",
    "process": "进程",
    "processes": "进程",
    "thread": "线程",
    "threads": "线程",
    "memory": "内存",
    "cpu": "CPU",
    "disk": "磁盘",
    "network": "网络",
    "port": "端口",
    "host": "主机",
    "address": "地址",
    "server": "服务器",
    "client": "客户端",
    "user": "用户",
    "password": "密码",
    "remote": "远程",
    "local": "本地",
    "package": "软件包",
    "repository": "仓库",
    "install": "安装",
    "uninstall": "卸载",
    "update": "更新",
    "upgrade": "升级",
    "remove": "删除移除",
    "delete": "删除",
    "create": "创建",
    "copy": "复制",
    "move": "移动",
    "rename": "重命名",
    "modify": "修改",
    "change": "更改",
    "compare": "比较",
    "search": "搜索",
    "find": "查找",
    "match": "匹配",
    "pattern": "模式",
    "regular expression": "正则表达式",
    "command": "命令",
    "commands": "命令",
    "script": "脚本",
    "argument": "参数",
    "arguments": "参数",
    "option": "选项",
    "options": "选项",
    "input": "输入",
    "output": "输出",
    "file": "文件",
    "files": "文件",
    "path": "路径",
    "line": "行",
    "lines": "行",
    "text": "文本",
    "data": "数据",
    "buffer": "缓冲区",
    "stream": "流",
    "count": "计数",
    "number": "数字",
    "limit": "限制",
    "timeout": "超时",
    "interval": "间隔",
    "delay": "延迟",
    "duration": "时长",
    "status": "状态",
    "state": "状态",
    "mode": "模式",
    "level": "级别",
    "type": "类型",
    "list": "列表",
    "show": "显示",
    "display": "显示",
    "print": "打印",
    "read": "读取",
    "write": "写入",
    "open": "打开",
    "close": "关闭",
    "start": "启动",
    "stop": "停止",
    "restart": "重启",
    "reload": "重新加载",
    "run": "运行",
    "execute": "执行",
    "check": "检查",
    "test": "测试",
    "verify": "验证",
    "enable": "启用",
    "disable": "禁用",
    "allow": "允许",
    "deny": "拒绝",
    "block": "阻止",
    "ignore": "忽略",
    "include": "包含",
    "exclude": "排除",
    "skip": "跳过",
    "only": "仅",
    "all": "全部",
    "none": "无",
    "both": "两者",
    "each": "每个",
    "every": "每个",
    "any": "任意",
    "no": "不",
    "not": "不",
    "yes": "是",
    "true": "真",
    "false": "假",
    "with": "带",
    "without": "不带",
    "from": "从",
    "to": "到",
    "into": "进入",
    "onto": "到…上",
    "for": "用于",
    "of": "的",
    "in": "在…中",
    "on": "在…上",
    "at": "在",
    "by": "按",
    "as": "作为",
    "or": "或",
    "and": "和",
    "then": "然后",
    "when": "当…时",
    "if": "如果",
    "else": "否则",
    "unless": "除非",
    "while": "当…时",
    "until": "直到",
    "after": "之后",
    "before": "之前",
    "during": "在…期间",
    "between": "在…之间",
    "through": "通过",
    "over": "超过",
    "under": "低于",
    "above": "以上",
    "below": "以下",
    "first": "第一",
    "second": "第二",
    "next": "下一个",
    "previous": "上一个",
    "last": "最后",
    "new": "新",
    "old": "旧",
    "before": "之前",
    "again": "再次",
    "still": "仍然",
    "also": "也",
    "too": "也",
    "just": "仅",
    "more": "更多",
    "less": "更少",
    "most": "最多",
    "least": "最少",
    "other": "其他",
    "another": "另一个",
    "same": "相同",
    "different": "不同",
    "equal": "相等",
    "total": "总计",
    "number of": "…的数量",
    "set": "设置",
    "get": "获取",
    "add": "添加",
    "put": "放入",
    "give": "给出",
    "take": "取",
    "make": "生成",
    "build": "构建",
    "use": "使用",
    "using": "使用",
    "allow": "允许",
    "require": "需要",
    "need": "需要",
    "support": "支持",
    "provide": "提供",
    "contain": "包含",
    "hold": "保存",
    "keep": "保留",
    "save": "保存",
    "load": "加载",
    "clear": "清除",
    "clean": "清理",
    "reset": "重置",
    "refresh": "刷新",
    "wait": "等待",
    "sleep": "休眠",
    "exit": "退出",
    "return": "返回",
    "send": "发送",
    "receive": "接收",
    "connect": "连接",
    "disconnect": "断开连接",
    "bind": "绑定",
    "listen": "监听",
    "accept": "接受",
    "request": "请求",
    "response": "响应",
    "header": "头",
    "body": "主体",
    "url": "链接",
    "uri": "地址",
    "http": "HTTP",
    "https": "HTTPS",
    "ssh": "SSH",
    "tcp": "TCP",
    "udp": "UDP",
    "dns": "DNS",
    "ip": "IP",
    "socket": "套接字",
    "interface": "接口",
    "device": "设备",
    "volume": "卷",
    "partition": "分区",
    "mount": "挂载",
    "unmount": "卸载挂载",
    "boot": "启动引导",
    "kernel": "内核",
    "system": "系统",
    "service": "服务",
    "daemon": "守护进程",
    "job": "任务",
    "task": "任务",
    "schedule": "调度",
    "cron": "定时任务",
    "log": "日志",
    "record": "记录",
    "entry": "条目",
    "entries": "条目",
    "column": "列",
    "row": "行",
    "field": "字段",
    "value": "值",
    "key": "键",
    "index": "索引",
    "table": "表",
    "database": "数据库",
    "query": "查询",
    "result": "结果",
    "report": "报告",
    "message": "消息",
    "code": "代码",
    "source": "源代码",
    "target": "目标",
    "destination": "目标",
    "origin": "来源",
    "prefix": "前缀",
    "suffix": "后缀",
    "extension": "扩展名",
    "wildcard": "通配符",
    "quote": "引号",
    "space": "空格",
    "tab": "制表符",
    "separator": "分隔符",
    "delimiter": "定界符",
    "escape": "转义",
    "encode": "编码",
    "decode": "解码",
    "compress": "压缩",
    "decompress": "解压",
    "encrypt": "加密",
    "decrypt": "解密",
    "hash": "哈希",
    "sign": "签名",
    "verify": "校验",
    "certificate": "证书",
    "token": "令牌",
    "secret": "密钥",
    "public": "公开",
    "private": "私有",
    "anonymous": "匿名",
    "authentication": "认证",
    "authorization": "授权",
    "session": "会话",
    "channel": "通道",
    "tunnel": "隧道",
    "proxy": "代理",
    "forward": "转发",
    "thread": "线程",
    "parallel": "并行",
    "sequential": "顺序",
    "atomic": "原子",
    "sync": "同步",
    "async": "异步",
    "background": "后台",
    "foreground": "前台",
    "current": "当前",
    "active": "活动",
    "available": "可用",
    "enabled": "已启用",
    "disabled": "已禁用",
    "empty": "空",
    "full": "满",
    "free": "空闲",
    "used": "已用",
    "total": "总量",
    "remaining": "剩余",
    "maximum": "最大",
    "minimum": "最小",
    "default": "默认",
    "custom": "自定义",
    "global": "全局",
    "local": "本地",
    "temporary": "临时",
    "permanent": "永久",
    "persistent": "持久",
    "volatile": "易失",
    "manual": "手动",
    "automatic": "自动",
    "direct": "直接",
    "indirect": "间接",
    "explicit": "显式",
    "implicit": "隐式",
    "strict": "严格",
    "loose": "宽松",
    "safe": "安全",
    "unsafe": "不安全",
    "dry": "预演",
    "real": "真实",
    "simulate": "模拟",
    "preview": "预览",
    "detail": "详情",
    "details": "详情",
    "summary": "摘要",
    "brief": "简要",
    "short": "短",
    "long": "长",
    "wide": "宽",
    "narrow": "窄",
    "deep": "深",
    "shallow": "浅",
    "recursively": "递归地",
    "silently": "静默地",
    "automatically": "自动地",
    "manually": "手动地",
    "explicitly": "显式地",
    "implicitly": "隐式地",
    "normally": "通常",
    "usually": "通常",
    "typically": "通常",
    "always": "总是",
    "never": "从不",
    "sometimes": "有时",
    "rarely": "很少",
    "often": "经常",
    "quickly": "快速",
    "slowly": "缓慢",
    "exactly": "恰好",
    "approximately": "大约",
    "about": "关于",
    "over": "超过",
    "under": "低于",
    "above": "以上",
    "below": "以下",
    "between": "在…之间",
    "through": "穿过",
    "across": "跨越",
    "along": "沿着",
    "around": "围绕",
    "near": "接近",
    "far": "远",
    "inside": "内部",
    "outside": "外部",
    "within": "在…之内",
    "beyond": "超出",
    "without": "没有",
    "with": "带有",
  };

  /* ---------- 本地英汉单词库（兜底，短词最后匹配） ---------- */
  const LT_WORDS = {
    usage: "用法", options: "选项", option: "选项", help: "帮助", version: "版本",
    list: "列出", show: "显示", display: "显示", print: "打印", output: "输出",
    input: "输入", read: "读取", write: "写入", open: "打开", close: "关闭",
    file: "文件", files: "文件", dir: "目录", directory: "目录", directories: "目录",
    path: "路径", name: "名称", names: "名称", size: "大小", type: "类型",
    time: "时间", date: "日期", owner: "所有者", group: "组", link: "链接",
    links: "链接", entries: "条目", entry: "条目", column: "列", columns: "列",
    line: "行", lines: "行", word: "词", words: "词", char: "字符", chars: "字符",
    sort: "排序", order: "顺序", reverse: "倒序", recursive: "递归",
    force: "强制", quiet: "静默", silent: "静默", verbose: "详细",
    all: "全部", almost: "几乎", ignore: "忽略", hidden: "隐藏",
    color: "颜色", colour: "颜色", always: "总是", never: "从不", auto: "自动",
    default: "默认", format: "格式", mode: "模式", level: "级别",
    number: "编号", count: "计数", total: "总计", human: "人类", readable: "可读",
    bytes: "字节", block: "块", blocks: "块", full: "完整", long: "长",
    short: "短", current: "当前", first: "首个", last: "最后", newest: "最新",
    oldest: "最旧", start: "起始", end: "末尾", begin: "开始",
    header: "标题", body: "主体", head: "头部", tail: "尾部",
    follow: "跟随", follow: "跟随", symbolic: "符号", status: "状态",
    modification: "修改", modified: "已修改", access: "访问", change: "变更",
    author: "作者", info: "信息", information: "信息", details: "详情", login: "登录",
    more: "更多", less: "更少", only: "仅", except: "除外", and: "与", or: "或",
    not: "不", no: "无", do: "执行", the: "", a: "", an: "", to: "到",
    from: "从", by: "按", with: "带", without: "不带", for: "用于", of: "的",
    nor: "也不", themselves: "本身", their: "其", contents: "内容",
    listing: "列表", implied: "隐含的", alphabetically: "按字母顺序",
    specified: "指定的", form: "形式", below: "见下文", above: "见上文",
    in: "在", on: "在", at: "在", as: "作为", is: "是", are: "是", be: "是",
    if: "如果", then: "则", when: "当", while: "当", unless: "除非",
    exit: "退出", return: "返回", run: "运行", execute: "执行", start: "启动",
    stop: "停止", restart: "重启", check: "检查", test: "测试", set: "设置",
    get: "获取", add: "添加", remove: "移除", delete: "删除", create: "创建",
    copy: "复制", move: "移动", find: "查找", search: "搜索", match: "匹配",
    replace: "替换", print: "打印", send: "发送", receive: "接收",
    process: "进程", processes: "进程", user: "用户", users: "用户",
    system: "系统", service: "服务", server: "服务器", client: "客户端",
    host: "主机", port: "端口", address: "地址", network: "网络",
    connection: "连接", connect: "连接", timeout: "超时", error: "错误",
    errors: "错误", warning: "警告", failed: "失败", success: "成功",
    permission: "权限", allowed: "允许", denied: "拒绝", refused: "拒绝",
    found: "找到", missing: "缺失", invalid: "无效", unknown: "未知",
    required: "必需", optional: "可选", mandatory: "必填", specify: "指定",
    specified: "指定的", given: "给定的", provided: "提供的",
    separate: "分隔", separator: "分隔符", space: "空格", tab: "制表符",
    argument: "参数", arguments: "参数", value: "值", values: "值",
    key: "键", pattern: "模式", expression: "表达式", regular: "正则",
    text: "文本", data: "数据", raw: "原始", binary: "二进制",
    yes: "是", no: "否", true: "真", false: "假", on: "开启", off: "关闭",
    up: "上", down: "下", left: "左", right: "右", top: "顶部", bottom: "底部",
    up: "向上", down: "向下", before: "之前", after: "之后",
  };

  /* 暴露可自定义词库：window.LT_DICT.phrase / window.LT_DICT.words */
  window.LT_DICT = { phrase: LT_PHRASES, words: LT_WORDS };

  /* 预编译成「单条大正则 + 查表」，一次扫描完成全部词条替换：
     旧实现按词条逐条 replace（693 轮/段），拖选大块文本会线性放大导致卡死；
     长短语优先（按长度降序排入 alternation），并保护英文边界避免 in 命中 inside。 */
  let ltBigRe = null, ltBigMap = null, ltCompiledSig = "";
  function ltCompile() {
    const sig = Object.keys(LT_PHRASES).length + ":" + Object.keys(LT_WORDS).length;
    if (ltBigRe && ltCompiledSig === sig) return [ltBigRe, ltBigMap];
    const map = Object.assign({}, LT_WORDS, LT_PHRASES);   // 短语覆盖同名词
    const norm = {};
    Object.keys(map).forEach(k => { if (k && typeof map[k] === "string") norm[k.toLowerCase()] = map[k]; });
    const keys = Object.keys(norm).sort((a, b) => b.length - a.length)
      .map(k => k.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
    ltBigRe = new RegExp("(?<![A-Za-z])(" + keys.join("|") + ")(?![A-Za-z])", "gi");
    ltBigMap = norm;
    ltCompiledSig = sig;
    return [ltBigRe, ltBigMap];
  }
  /* 判断文本是否值得翻译（含一定量英文字母） */
  function ltHasEnglish(text) {
    const s = String(text || "");
    return (s.match(/[A-Za-z]{2,}/g) || []).length >= 2;
  }
  /* 找出并保护：命令行选项 -a / --all、方括号占位 [FILE]、引号字面量 'always' */
  const LT_PROTECT_RE = /((?:~?\/[A-Za-z0-9_.~+\-]+)+|--?[A-Za-z0-9][A-Za-z0-9_-]*(?:=[A-Za-z0-9_.-]+)?|\[[^\]]+\]|'[^']*'|"[^"]*"|\b[A-Z][A-Z0-9_]{2,}\b)/g;
  function ltTranslateChunk(str) {
    const [re, map] = ltCompile();
    return str.replace(re, m => {
      const zh = map[m.toLowerCase()];
      return zh == null ? m : zh;
    });
  }
  function ltTranslateLine(line) {
    if (!line || !/[A-Za-z]/.test(line)) return line;
    // 按受保护 token 分段，只翻译普通文字段
    let out = "", pos = 0, m;
    LT_PROTECT_RE.lastIndex = 0;
    while ((m = LT_PROTECT_RE.exec(line))) {
      out += ltTranslateChunk(line.slice(pos, m.index)) + m[0];
      pos = m.index + m[0].length;
    }
    out += ltTranslateChunk(line.slice(pos));
    return out;
  }
  function ltTranslate(text) {
    const s = String(text == null ? "" : text).replace(/\r\n?/g, "\n");
    return s.split("\n").map(ltTranslateLine).join("\n");
  }

  /* ---------- 悬浮框通用拖动：全页面任意非控件处按住即可拖动 ----------
     用 Pointer Events + setPointerCapture，鼠标移出浮框仍跟手；
     只改 left/top，不影响浮框内按钮与译文滚动，且全程禁止文本选中。 */
  window.wbPopDrag = function wbPopDrag(pop, opts) {
    opts = opts || {};
    const exclude = opts.exclude || "button, a, input, select, textarea, label";
    const allow = opts.allow ? (typeof opts.allow === "string" ? [opts.allow] : opts.allow) : null;
    const onChange = opts.onChange || null;
    const minX = opts.minX == null ? 8 : opts.minX;
    const minY = opts.minY == null ? 8 : opts.minY;
    let dragging = false, moved = false, sx = 0, sy = 0, ox = 0, oy = 0, pid = null;
    pop.addEventListener("pointerdown", e => {
      if (e.button !== 0) return;
      const t = e.target;
      if (allow && !(t.closest && t.closest(allow.join(",")))) return;
      if (t.closest && t.closest(exclude)) return;
      const pr = pop.getBoundingClientRect();
      // 右侧滚动条留给滚动，不拦截
      if (pr.right - e.clientX < 16 && t.closest && t.closest(opts.scrollArea || ".lt-body")) return;
      dragging = true; moved = false;
      sx = e.clientX; sy = e.clientY;
      ox = parseFloat(pop.style.left) || pr.left;
      oy = parseFloat(pop.style.top) || pr.top;
      pid = e.pointerId;
      try { pop.setPointerCapture(pid); } catch (_) {}
      e.preventDefault();
    });
    pop.addEventListener("pointermove", e => {
      if (!dragging || (pid != null && e.pointerId !== pid)) return;
      const dx = e.clientX - sx, dy = e.clientY - sy;
      if (!moved && Math.abs(dx) + Math.abs(dy) < 3) return;
      moved = true;
      pop.classList.add("dragging");
      const pr = pop.getBoundingClientRect();
      const maxX = Math.max(minX, window.innerWidth - pr.width - minX);
      const maxY = Math.max(minY, window.innerHeight - pr.height - minY);
      const left = Math.max(minX, Math.min(ox + dx, maxX));
      const top = Math.max(minY, Math.min(oy + dy, maxY));
      pop.style.left = left + "px";
      pop.style.top = top + "px";
      if (onChange) onChange(left, top);
    });
    function end(e) {
      if (!dragging || (pid != null && e && e.pointerId != null && e.pointerId !== pid)) return;
      dragging = false;
      pop.classList.remove("dragging");
      try { if (pid != null) pop.releasePointerCapture(pid); } catch (_) {}
      pid = null;
    }
    pop.addEventListener("pointerup", end);
    pop.addEventListener("pointercancel", end);
    pop.addEventListener("lostpointercapture", end);
  };

  /* ---------- 翻译结果悬浮框 ---------- */
  let ltPop = null, ltPopMode = "both", ltPopPos = null;
  function ltPopClose() {
    if (ltPop) { ltPop.remove(); ltPop = null; }
  }
  function ltPopClamp(pop, x, y) {
    const pr = pop.getBoundingClientRect();
    const w = pr.width || 520, h = pr.height || 320;
    let left, top;
    if (ltPopPos) {
      // 保持用户拖动后的位置；切换引擎/模式或窗口缩放时只做视口边界修正
      left = ltPopPos.left; top = ltPopPos.top;
    } else {
      left = x + 12; top = y + 8;
      if (left + w > window.innerWidth - 8) left = Math.max(8, x - w - 12);
      if (top + h > window.innerHeight - 8) top = Math.max(8, window.innerHeight - h - 8);
    }
    left = Math.max(8, Math.min(left, Math.max(8, window.innerWidth - w - 8)));
    top = Math.max(8, Math.min(top, Math.max(8, window.innerHeight - h - 8)));
    pop.style.left = left + "px";
    pop.style.top = top + "px";
    ltPopPos = { left, top };
  }
  window.addEventListener("resize", () => { if (ltPop) ltPopClamp(ltPop, 0, 0); });
  const LT_POP_MAX_LINES = 300, LT_POP_MAX_CHARS = 12000;
  const ltOnlineCache = new Map();              // 原文 -> 在线译文，避免重复请求
  let ltOnlineAbort = null;
  function ltPopShow(raw, x, y) {
    ltPopClose();
    let src = String(raw || "").trim();
    if (!src) { toast("请先选中要翻译的英文内容", "warn"); return; }
    if (!ltHasEnglish(src.slice(0, 4000))) { toast("选中的内容是中文，无需翻译", "info"); return; }
    // 限制处理规模：拖选整屏/大段滚动历史时，避免翻译与对照 DOM 爆炸卡死网页
    let clipped = false, lines = src.split("\n");
    if (lines.length > LT_POP_MAX_LINES) { lines = lines.slice(0, LT_POP_MAX_LINES); clipped = true; }
    src = lines.join("\n");
    if (src.length > LT_POP_MAX_CHARS) { src = src.slice(0, LT_POP_MAX_CHARS); clipped = true; }
    const localDst = ltTranslate(src);
    let engine = "local";                       // local（离线词库） / online（在线翻译）
    let dst = localDst;                         // 当前展示的译文
    let onlineDst = ltOnlineCache.has(src) ? ltOnlineCache.get(src) : null;
    const pop = document.createElement("div");
    pop.className = "lt-pop";
    pop.innerHTML =
      '<div class="lt-hd"><i class="bi bi-translate"></i><span>翻译</span>' +
        '<div class="lt-tabs lt-eng"><button data-e="local" class="on">离线词库</button>' +
          '<button data-e="online">在线翻译</button></div>' +
        '<div class="lt-tabs"><button data-m="both" class="on">对照</button><button data-m="dst">仅译文</button></div>' +
        '<button class="lt-x" title="关闭"><i class="bi bi-x-lg"></i></button></div>' +
      '<div class="lt-body"></div>' +
      '<div class="lt-ft"><span class="lt-tip"></span>' +
        '<button class="lt-copy"><i class="bi bi-clipboard"></i> 复制译文</button></div>';
    document.body.appendChild(pop);
    ltPop = pop;
    if (typeof window.wbPopDrag === "function") {
      window.wbPopDrag(pop, {
        scrollArea: ".lt-body",
        onChange: (left, top) => { ltPopPos = { left, top }; },
      });
    }
    const body = pop.querySelector(".lt-body");
    const tip = pop.querySelector(".lt-tip");
    function tipSet() {
      const base = engine === "local"
        ? '纯本地词库 · 不联网 · 可在 <code>window.LT_DICT</code> 扩充词条'
        : '在线翻译 · 公开翻译接口 · 结果已缓存';
      tip.innerHTML = (clipped ? '内容过长，仅翻译开头部分 · ' : '') + base + ' · 可拖动浮框';
    }
    function render() {
      tipSet();
      if (ltPopMode === "dst") {
        body.innerHTML = '<pre class="lt-dst">' + esc(dst) + '</pre>';
      } else {
        const a = src.split("\n"), b = dst.split("\n");
        // 在线翻译行结构可能与原文不一致，行数不同则直接逐行展示译文，避免错位
        if (engine === "online" && a.length !== b.length) {
          body.innerHTML = b.map(l => '<div class="lt-row"><div class="lt-dst">' + esc(l) + '</div></div>').join("");
        } else {
          body.innerHTML = a.map((l, i) =>
            '<div class="lt-row"><div class="lt-src">' + esc(l) + '</div>' +
            '<div class="lt-dst">' + esc(b[i] == null ? "" : b[i]) + '</div></div>').join("");
        }
      }
    }
    function setEngine(e) {
      engine = e;
      pop.querySelectorAll(".lt-eng button").forEach(b => b.classList.toggle("on", b.dataset.e === e));
      if (e === "local") {
        if (ltOnlineAbort) { try { ltOnlineAbort.abort(); } catch (_) {} ltOnlineAbort = null; }
        dst = localDst; render(); ltPopClamp(pop, x, y);
        return;
      }
      if (onlineDst != null) {
        dst = onlineDst; render(); ltPopClamp(pop, x, y);
        return;
      }
      dst = "";
      body.innerHTML = '<div class="lt-wait"><i class="wb-ring"></i> 正在请求在线翻译…</div>';
      tipSet();
      ltPopClamp(pop, x, y);
      const ac = typeof AbortController !== "undefined" ? new AbortController() : null;
      ltOnlineAbort = ac;
      fetch("/api/ssh/translate", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: src, from: "auto", to: "zh-CN" }),
        signal: ac ? ac.signal : undefined,
      }).then(async r => {
        let d = {};
        try { d = await r.json(); } catch (_) { /* 404 等非 JSON 响应 */ }
        return { ok: r.ok, status: r.status, d };
      }).then(({ ok, status, d }) => {
        if (ltOnlineAbort === ac) ltOnlineAbort = null;
        if (ltPop !== pop) return;
        if (!ok || d.error) throw new Error(
          (d && d.error) ||
          (status === 404 ? "在线翻译接口未启用，请重启后端服务" :
           ("在线翻译接口不可用（HTTP " + status + "，请重启后端服务）")));
        onlineDst = d.translated || "";
        ltOnlineCache.set(src, onlineDst);
        if (ltOnlineCache.size > 100) ltOnlineCache.delete(ltOnlineCache.keys().next().value);
        dst = onlineDst; render(); ltPopClamp(pop, x, y);
      }).catch(err => {
        if (ltOnlineAbort === ac) ltOnlineAbort = null;
        if (err && err.name === "AbortError" || ltPop !== pop) return;
        body.innerHTML = '<div class="lt-err"><i class="bi bi-exclamation-circle"></i> ' +
          esc((err && err.message) || "在线翻译失败") +
          ' · <a href="javascript:void(0)" class="lt-back">切回离线词库</a></div>';
        const back = body.querySelector(".lt-back");
        if (back) back.onclick = () => {
          pop.querySelectorAll(".lt-eng button").forEach(b => b.classList.toggle("on", b.dataset.e === "local"));
          engine = "local"; dst = localDst; render(); ltPopClamp(pop, x, y);
        };
      });
    }
    render();
    pop.querySelectorAll(".lt-eng button").forEach(btn => { btn.onclick = () => setEngine(btn.dataset.e); });
    pop.querySelectorAll(".lt-tabs:not(.lt-eng) button").forEach(btn => {
      btn.onclick = () => {
        ltPopMode = btn.dataset.m;
        pop.querySelectorAll(".lt-tabs:not(.lt-eng) button").forEach(b => b.classList.toggle("on", b === btn));
        render(); ltPopClamp(pop, x, y);
      };
    });
    pop.querySelector(".lt-x").onclick = () => { if (ltOnlineAbort) { try { ltOnlineAbort.abort(); } catch (_) {} ltOnlineAbort = null; } ltPopClose(); };
    pop.querySelector(".lt-copy").onclick = () => { copyText(dst); toast("已复制译文", "ok"); };
    ltPopClamp(pop, x, y);
  }
  document.addEventListener("mousedown", e => {
    if (ltPop && e.target && !(e.target.closest && e.target.closest(".lt-pop"))) ltPopClose();
  }, true);
  document.addEventListener("keydown", e => { if (e.key === "Escape" && ltPop) ltPopClose(); });

  /* ---------- 通用「译」小按钮：输出 / 运行日志 / 调试输出等只读文本区选中英文即浮出 ----------
     SSH xterm 自带独立的「译」按钮（38_...js），这里排除 .xterm 避免重复；
     编辑器右键菜单已有「本地翻译」，这里也排除 .CodeMirror / 输入框 / 按钮。 */
  let ltSelBtn = null, ltSelTimer = null;
  function ltSelBtnHide() {
    if (ltSelTimer) { clearTimeout(ltSelTimer); ltSelTimer = null; }
    if (ltSelBtn) { ltSelBtn.remove(); ltSelBtn = null; }
  }
  const LT_SEL_EXCLUDE =
    ".lt-pop, .lt-sel-btn, .xterm, .CodeMirror, input, textarea, select, button, [contenteditable='true']";
  document.addEventListener("mouseup", e => {
    // 点在「译」按钮上时不要移除它，否则后续 click 事件无法派发
    if (e.target && e.target.closest && e.target.closest(".lt-sel-btn")) return;
    ltSelBtnHide();
    if (e.button !== 0 || typeof ltHasEnglish !== "function" || typeof ltPopShow !== "function") return;
    if (e.target && e.target.closest && e.target.closest(LT_SEL_EXCLUDE)) return;
    ltSelTimer = setTimeout(() => {
      ltSelTimer = null;
      const sel = (window.getSelection() || "").toString().trim();
      if (!sel || sel.length > 12000 || !ltHasEnglish(sel.slice(0, 4000))) return;
      let x = e.clientX, y = e.clientY;
      try {
        const r = window.getSelection().getRangeAt(0).getBoundingClientRect();
        if (r && (r.width || r.height)) { x = r.right; y = r.bottom; }
      } catch (_) {}
      const b = document.createElement("button");
      b.className = "lt-sel-btn";
      b.innerHTML = '<i class="bi bi-translate"></i> 译';
      b.style.left = Math.max(6, Math.min(x + 10, window.innerWidth - 56)) + "px";
      b.style.top = Math.max(6, y - 34) + "px";
      b.onmousedown = ev => { ev.preventDefault(); ev.stopPropagation(); };
      b.onclick = ev => { ev.stopPropagation(); ltSelBtnHide(); ltPopShow(sel, x, y); };
      document.body.appendChild(b);
      ltSelBtn = b;
    }, 10);
  });
  document.addEventListener("mousedown", e => {
    if (e.target && e.target.closest && e.target.closest(".lt-sel-btn")) return;
    ltSelBtnHide();
  }, true);
  document.addEventListener("contextmenu", ltSelBtnHide);
  document.addEventListener("keydown", e => { if (e.key === "Escape") ltSelBtnHide(); });

  /* ---------- 底部面板标题栏「翻译」按钮：一键翻译当前可见输出（优先选中文本） ---------- */
  function ltBindBottomTranslate() {
    const btn = document.getElementById("bpTrBtn");
    if (!btn || btn.dataset.ltBound) return;
    btn.dataset.ltBound = "1";
    btn.onclick = () => {
      let text = (window.getSelection() || "").toString().trim();
      if (!text) {
        const pane = document.querySelector("#bottomPanel .bp-pane.active");
        if (pane) text = (pane.innerText || pane.textContent || "").trim();
      }
      if (!text) { toast("当前输出面板没有可翻译的内容", "warn"); return; }
      ltSelBtnHide();
      const r = btn.getBoundingClientRect();
      ltPopShow(text, r.left, r.bottom);
    };
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", ltBindBottomTranslate);
  else ltBindBottomTranslate();
