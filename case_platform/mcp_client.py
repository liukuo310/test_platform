"""
Playwright MCP 客户端（stdio 传输 / JSON-RPC 2.0）

网页用例执行不再由本项目直接驱动 Playwright，而是把浏览器交给官方
Playwright MCP 服务进程，本模块只负责和它说话：

    Django 执行器  --每行一条 JSON-->  npx @playwright/mcp  -->  Chromium

为什么要自己写这一层，而不是装官方 mcp SDK：
  1. 官方 SDK 要求 Python 3.11+，本项目跑在 3.10；
  2. SDK 是 asyncio 的，本项目执行器是同步的，硬接要多包一层事件循环；
  3. stdio 传输本身就是「每行一条 JSON 的 JSON-RPC 2.0」，百来行足够，
     而且出问题能自己定位，不用去翻 SDK 内部。

换来的是 MCP 自带的可访问性快照与 ref 定位：模型直接照着快照里的
[ref=e12] 说要操作哪个元素，本项目不再自己写元素扫描和定位兜底。

对外只用三个方法：
    with PlaywrightMcp() as mcp:
        tools = mcp.openai_tools(extra_local_tools)   # 交给模型的声明
        page_text = mcp.snapshot()                    # 当前页面快照（带 ref）
        result = mcp.call("browser_click", {...})     # 执行一个动作
"""

import json
import logging
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

# MCP 协议版本（与实测可用的 server 对齐）
PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "test-platform", "title": "Test Platform", "version": "1.0"}

# 请求默认超时：动作类要给浏览器留够时间
CALL_TIMEOUT = 90
LIST_TIMEOUT = 30

# 快照送进模型前的长度上限。整页可访问性树可能很长，截断比撑爆上下文安全。
SNAPSHOT_LIMIT = 6000

# 服务端参数：
#   --snapshot-mode none  关掉「每个动作自动带一份快照」，改由每轮显式取一次。
#                         实测一轮连发两个动作时，自动快照会把两份可访问性树堆进
#                         同一条消息，token 直接翻倍，所以必须关掉。
#   --no-webmcp           不让被测页面自己注册的工具混进工具清单
#   --allowed-hosts '*'   被测系统可能是任意地址，不能用默认的「仅本机」
#   --file-paths absolute 返回的文件路径给绝对路径，省掉再拼工作区
BASE_ARGS = [
    "-y", "@playwright/mcp@latest",
    "--snapshot-mode", "none",
    "--no-webmcp",
    "--allowed-hosts", "*",
    "--file-paths", "absolute",
    "--timeout-action", "15000",
]


class McpError(Exception):
    """MCP 服务不可用或调用失败，message 可直接展示给用户"""


class _CallResult:
    """一次 tools/call 的结果，拆成上层各取所需的几块"""

    __slots__ = ("text", "code", "failed", "raw")

    def __init__(self, text, code, failed, raw):
        self.text = text      # 给模型看的正文
        self.code = code      # server 回显的 Playwright 代码，只用于展示
        self.failed = failed  # 动作是否报错
        self.raw = raw

    def brief(self, limit=200):
        return (self.text or "").replace("\n", " ")[:limit]


# Node 找不到是这台机器最常见的故障：npx 不一定在 PATH 里（比如 Node 装在非默认
# 目录，或者启动 Django 的终端没刷新环境变量）。按「显式配置 > PATH > 常见安装目录」
# 三级找，都找不到就把怎么修写清楚，别只甩一句「未安装」。
# 顺序很重要：Node 目录里同时有 npx（给 git-bash 用的 shell 脚本）和 npx.cmd，
# Windows 直接执行前者会报 WinError 193，必须先挑 .cmd。
NPX_NAMES = ("npx.cmd", "npx")

# 环境变量 / .env 里可用 PLAYWRIGHT_MCP_NPX 指定 npx 的完整路径
NPX_PATH_CONFIG_KEY = "PLAYWRIGHT_MCP_NPX"

_NPX_HINT = ("网页自动化需要本机安装 Node.js，现在找不到 npx。"
             "两种修法任选其一，改完重启服务生效："
             "① 到 nodejs.org 装 Node.js LTS；"
             "② 已在别处装过 Node，在项目根 .env 加一行 "
             "PLAYWRIGHT_MCP_NPX=npx 的完整路径（如 D:\\nodejs\\npx.cmd）。")


def _usable_npx(path):
    """把指向 npx 的路径校正成 Windows 能直接执行的那一份"""
    path = os.path.abspath(path)
    if not path.lower().endswith(".cmd"):
        sibling = path + ".cmd"
        if os.path.isfile(sibling):
            return sibling
    return path


def _configured_npx():
    """读 .env / 环境变量里显式指定的 npx 路径；用了但路径无效要明确报出来"""
    try:
        from ai_core.env import get_env
        raw = (get_env(NPX_PATH_CONFIG_KEY, "") or "").strip().strip('"').strip("'")
    except Exception:
        return ""
    if not raw:
        return ""
    if os.path.isfile(raw):
        return _usable_npx(raw)
    raise McpError(f"{NPX_PATH_CONFIG_KEY} 指向的文件不存在：{raw}。"
                   f"请填写 npx 的完整路径，或删掉这行改用自动查找。")


def _npx_in_common_dirs():
    """PATH 没刷新时的兜底：直接探几个默认安装位置"""
    roots = [
        os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "nodejs"),
        os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "nodejs"),
        os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "node.js"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "nodejs"),          # 免安装版
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "nodejs"),
        os.path.join(os.environ.get("APPDATA", ""), "npm"),
        os.path.join(os.environ.get("NVM_SYMLINK", ""), ""),   # nvm 装的当前版本
    ]
    for root in roots:
        if not root:
            continue
        for name in NPX_NAMES:
            cand = os.path.join(root, name)
            if os.path.isfile(cand):
                return cand
    return ""


def _child_env(npx):
    """
    给 MCP 子进程补一份 PATH。

    npx.cmd 自己能用 %~dp0 找到同目录的 node.exe，但它往下拉起 Playwright、
    Playwright 再拉浏览器时仍会按 PATH 找 node。用户用免安装版 Node 时系统 PATH
    里是没有 node 的，所以这里把 npx 所在目录顶到最前，保证整条链都能找到。
    """
    env = os.environ.copy()
    home = os.path.dirname(os.path.abspath(npx))
    path_key = "PATH" if "PATH" in env else next((k for k in env if k.upper() == "PATH"), "PATH")
    parts = [p for p in (env.get(path_key) or "").split(os.pathsep) if p]
    if home.lower() not in [p.lower() for p in parts]:
        parts.insert(0, home)
    env[path_key] = os.pathsep.join(parts)
    return env


def find_npx():
    """拿到 npx 的绝对路径（Windows 上必须是 .cmd，不能只给个名字）"""
    npx = _configured_npx()
    if npx:
        logger.info("使用配置的 npx: %s", npx)
        return npx
    for name in NPX_NAMES:
        npx = shutil.which(name)
        if npx:
            return _usable_npx(npx)
    npx = _npx_in_common_dirs()
    if npx:
        logger.info("PATH 里没有 npx，已在默认安装目录找到: %s", npx)
        return _usable_npx(npx)
    raise McpError(_NPX_HINT)


class PlaywrightMcp:
    """
    一个实例 = 一个 MCP 服务子进程 = 一个浏览器会话。

    生命周期建议跟一批用例一致：启动开销集中在首次 npx 调用，
    每条用例用 browser_navigate 重置页面即可，不必反复起进程。
    """

    def __init__(self, headless=True, isolated=True, extra_args=None):
        self._next_id = 0
        self._pending = {}
        self._lines = queue.Queue()
        self._stderr_tail = []
        self._closed = False

        npx = find_npx()
        self._env = _child_env(npx)
        self._out_dir = Path(tempfile.gettempdir()) / "qwen_mcp_out" / str(os.getpid())
        self._out_dir.mkdir(parents=True, exist_ok=True)

        cmd = [npx, *BASE_ARGS, "--output-dir", str(self._out_dir)]
        if headless:
            cmd.append("--headless")
        if isolated:
            cmd.append("--isolated")
        if extra_args:
            cmd.extend(extra_args)

        logger.info("启动 Playwright MCP: %s", " ".join(cmd))
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=self._env,
            )
        except OSError as exc:
            raise McpError(f"Playwright MCP 启动失败：{exc}")

        threading.Thread(target=self._pump_stdout, daemon=True).start()
        threading.Thread(target=self._pump_stderr, daemon=True).start()
        self._handshake()

    # ------------------------------------------------------------ 进程通信

    def _pump_stdout(self):
        """读线程：把 stdout 逐行丢进队列，进程退出时投毒丸"""
        try:
            for line in self._proc.stdout:
                line = line.strip()
                if line:
                    self._lines.put(line)
        except Exception as exc:  # noqa: BLE001
            self._lines.put(f"__ERR__ {exc!r}")
        self._lines.put(None)

    def _pump_stderr(self):
        """stderr 必须持续读走，否则管道塞满会把 server 卡死"""
        try:
            for line in self._proc.stderr:
                self._stderr_tail.append(line.rstrip())
                del self._stderr_tail[:-50]
        except Exception:  # noqa: BLE001
            pass

    def _write(self, payload):
        if self._closed or self._proc.poll() is not None:
            raise McpError("Playwright MCP 进程已退出，请重新启动执行")
        try:
            # NDJSON：一条消息一行，ensure_ascii 顺带规避 Windows 编码问题
            self._proc.stdin.write(json.dumps(payload, ensure_ascii=True) + "\n")
            self._proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as exc:
            raise McpError(f"与 Playwright MCP 通信中断：{exc}")

    def _next_message(self, timeout):
        try:
            line = self._lines.get(timeout=timeout)
        except queue.Empty:
            raise McpError(f"Playwright MCP 在 {timeout} 秒内没有响应")
        if line is None:
            raise McpError("Playwright MCP 进程已退出：" + self.stderr_tail())
        if line.startswith("__ERR__"):
            raise McpError(f"读取 Playwright MCP 输出失败：{line[7:]}")
        try:
            return json.loads(line)
        except ValueError:
            logger.warning("忽略 MCP 非 JSON 输出: %s", line[:200])
            return None

    def request(self, method, params=None, timeout=CALL_TIMEOUT):
        """发一个请求并按 id 等它的响应，途中收到的其他 id 先存着"""
        self._next_id += 1
        rid = self._next_id
        payload = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            payload["params"] = params
        self._write(payload)
        deadline = time.time() + timeout
        while True:
            if rid in self._pending:
                return self._pending.pop(rid)
            remain = deadline - time.time()
            if remain <= 0:
                raise McpError(f"调用 {method} 超时（{timeout} 秒）")
            msg = self._next_message(remain)
            if msg is None:
                continue
            mid = msg.get("id")
            if mid is None:
                continue  # 服务端通知，本执行器不消费
            if mid == rid:
                return msg
            self._pending[mid] = msg

    def notify(self, method, params=None):
        payload = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        self._write(payload)

    def _handshake(self):
        msg = self.request(
            "initialize",
            {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": CLIENT_INFO},
            timeout=240,  # 首次运行要联网拉 npm 包，给足时间
        )
        if "error" in msg:
            raise McpError(f"Playwright MCP 初始化被拒绝：{msg['error']}")
        info = (msg.get("result") or {}).get("serverInfo") or {}
        logger.info("Playwright MCP 已连接：%s %s", info.get("name"), info.get("version"))
        self.notify("notifications/initialized")

    # ------------------------------------------------------------ 工具

    def list_tools(self):
        msg = self.request("tools/list", {}, timeout=LIST_TIMEOUT)
        if "error" in msg:
            raise McpError(f"获取 Playwright MCP 工具清单失败：{msg['error']}")
        tools = (msg.get("result") or {}).get("tools") or []
        return [t for t in tools if isinstance(t, dict) and t.get("name")]

    def openai_tools(self, local_tools=None):
        """
        转成 OpenAI function calling 声明：MCP 工具 + 本地收尾工具

        MCP 没有「这条用例做完了」的语义，所以 case_done / case_fail 两个
        结束工具由本项目自己定义，不进 MCP。
        """
        specs = []
        for tool in self.list_tools():
            schema = tool.get("inputSchema")
            if not isinstance(schema, dict) or schema.get("type") != "object":
                schema = {"type": "object", "properties": {}}
            specs.append({
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": (tool.get("description") or tool["name"])[:1000],
                    # 只保留模型真正需要遵守的关键字，避免百炼对复杂 schema 挑剔
                    "parameters": {
                        "type": "object",
                        "properties": schema.get("properties") or {},
                        "required": schema.get("required") or [],
                    },
                },
            })
        specs.extend(local_tools or [])
        return specs

    def call(self, name, arguments=None, timeout=CALL_TIMEOUT):
        """
        调一个 MCP 工具

        工具内部报错（元素找不到、点击超时等）不以异常抛出，而是标成
        failed 并把原文返回——这类信息要喂回模型，它才知道该换思路。
        """
        msg = self.request("tools/call", {"name": name, "arguments": arguments or {}}, timeout=timeout)
        if "error" in msg:
            err = msg["error"]
            text = err.get("message") if isinstance(err, dict) else str(err)
            return _CallResult(f"### Error\n{text}", "", True, msg)
        result = msg.get("result") or {}
        parts = result.get("content") or []
        texts = [p.get("text", "") for p in parts if isinstance(p, dict) and p.get("type") == "text"]
        text = "\n".join(t for t in texts if t)
        if not text:
            text = json.dumps(result, ensure_ascii=False)[:500] or "（该操作无文本返回）"
        return _CallResult(
            text=text,
            code=_extract_code(text),
            failed=text.lstrip().startswith("### Error") or bool(result.get("isError")),
            raw=result,
        )

    # ------------------------------------------------------------ 页面快照

    def snapshot(self, limit=SNAPSHOT_LIMIT):
        """
        取当前页面的可访问性快照（带 [ref=eN] 编号）

        server 有两种给法：直接内联在返回里，或写成文件只回一个引用。
        两种都在这里收拢成纯文本，上层不用关心差异。
        """
        result = self.call("browser_snapshot", {}, timeout=CALL_TIMEOUT)
        text = _inline_yaml(result.text)
        if text is None:
            path = _snapshot_path(result.text)
            text = _read_file(path) if path else ""
        text = (text or "").strip()
        if not text:
            logger.warning("browser_snapshot 未取到页面快照，原始返回：%s", result.text[:300])
            return ""
        if len(text) > limit:
            text = text[:limit] + f"\n…[快照已截断，共 {len(text)} 字符]"
        return text

    def goto(self, url, timeout=CALL_TIMEOUT + 60):
        """导航到目标地址。返回正文里没有快照（配置成 none），只有地址和标题。"""
        result = self.call("browser_navigate", {"url": url}, timeout=timeout)
        if result.failed:
            raise McpError(f"打开页面失败：{result.brief(150)}")
        return result

    def stderr_tail(self, lines=8):
        return " | ".join(self._stderr_tail[-lines:])

    # ------------------------------------------------------------ 收尾

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self._proc.stdin.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._proc.wait(timeout=8)
        except Exception:  # noqa: BLE001
            try:
                self._proc.terminate()
                self._proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                try:
                    self._proc.kill()
                except Exception:  # noqa: BLE001
                    pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


# ---------------------------------------------------------------- 返回文本拆解

_CODE_RE = re.compile(r"```(?:js|javascript|python|ts|typescript)?\s*\n(.*?)```", re.S)
_SNAPSHOT_REF_RE = re.compile(r"\[Snapshot\]\(([^)]+\.ya?ml)\)")
_YAML_BLOCK_RE = re.compile(r"```yaml\s*\n(.*?)```", re.S)


def _extract_code(text):
    """server 会把这次动作等价的 Playwright 代码回显出来，拿来做执行记录"""
    m = _CODE_RE.search(text or "")
    if not m:
        return ""
    return " ".join(line.strip() for line in m.group(1).splitlines() if line.strip())[:300]


def _snapshot_path(text):
    """从『- [Snapshot](xxx.yml)』里取出快照文件路径"""
    m = _SNAPSHOT_REF_RE.search(text or "")
    if not m:
        return None
    return m.group(1).replace("\\\\", "\\")


def _inline_yaml(text):
    """browser_snapshot 有时把快照直接内联成 yaml 代码块"""
    m = _YAML_BLOCK_RE.search(text or "")
    return m.group(1) if m else None


def _read_file(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        logger.warning("读取 MCP 快照文件失败 %s: %s", path, exc)
        return ""
