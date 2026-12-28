"""网页自动化用例执行引擎（Playwright MCP + 大模型规划）

与 run_case_service（接口执行器）并列：接口执行器只认「POST /a/b/」这类步骤，
本引擎处理自然语言 UI 步骤（「在账号框输入…」「点击【登录】按钮」）。

浏览器不由本项目直接驱动，而是交给官方 Playwright MCP 服务进程（见 mcp_client）。
一条用例的流转（决策循环）：
  打开目标页 → 取一份页面可访问性快照（带 [ref=eN] 编号）→ 连同用例交给模型
  → 模型直接调用 MCP 工具说出接下来要做的动作（一次最多两个互不依赖的动作）
  → 本地把每个动作转给 MCP 执行 → 动作结果原文回填给模型 → 再取快照下一轮
  → 模型调用 case_done 收尾 → 本地再取一次快照交模型判定预期结果

与上一版（自写 Playwright 直连 + 自写元素扫描）的差别：
  * 动作不再由本项目定义白名单，工具清单直接来自 MCP；
  * 元素定位改用快照里的 ref 编号，本项目不再扫 DOM、不再做定位兜底；
  * 断言不再单开一个动作，模型直接读快照判断（MCP 没有 expect 语义）。

每一步都由模型现场决定，本地只负责搬运动作和页面状态，不预规划脚本。
代价是模型调用次数随步骤数增长，因此有轮次、动作数、时间三重上限。
"""

import json
import logging
import os
import re
import time
from itertools import count
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout

from django.conf import settings

from ai_core.client import chat, chat_with_tools
from ai_core.errors import AIServiceError
from ai_core.jsonx import extract_json_object
from case_platform.mcp_client import McpError, PlaywrightMcp

logger = logging.getLogger(__name__)

MAX_TURNS_PER_CASE = 15       # 单条用例最多问模型几次（每次最多带两个互不依赖的动作）
TURN_TIMEOUT = 60             # 单轮决策调用的看门狗
VERIFY_TIMEOUT = 90           # 判定调用整体看门狗
MAX_CONSECUTIVE_FAILS = 3     # 连续几步失败就停手，别让模型一直瞎试烧额度
_MAX_CALLS_PER_TURN = 2       # 一轮最多采纳几个动作。实测一轮连发两个动作时，
                              # 若每个动作都触发取页面状态，token 会翻倍，故收紧到 2
MAX_STEPS_PER_CASE = 25       # 单条用例累计执行动作上限，配合轮次上限双重兜住跑飞的用例
SNAPSHOT_TURNS_KEEP = 2       # 会话里逐字保留最近几轮的页面快照，更早的折叠掉（控 token）

# MCP 只管浏览器，没有「这条用例做完了」的语义，结束信号由本项目自己定义
_LOCAL_TOOLS = [
    {"type": "function", "function": {
        "name": "case_done",
        "description": "用例步骤已全部做完且页面表现符合预期，结束执行",
        "parameters": {"type": "object",
                       "properties": {"thought": {"type": "string",
                                                  "description": "一句话说明做了什么、页面上看到了什么"}},
                       "required": ["thought"]}}},
    {"type": "function", "function": {
        "name": "case_fail",
        "description": "页面上找不到用例要求的入口，或需要接口/数据库/mock 等界面做不到的事，放弃执行",
        "parameters": {"type": "object",
                       "properties": {"thought": {"type": "string",
                                                  "description": "一句话说明放弃的原因"}},
                       "required": ["thought"]}}},
]

# 模型偶尔会调这些和本地浏览器执行无关的工具，直接拒掉并告知，别真发出去
_DENIED_TOOLS = {"browser_run_code_unsafe"}

_VERDICT_MAP = {"passed": True, "failed": False, "blocked": None, "unknown": None}


class PlanError(Exception):
    """规划/判定阶段无法继续，message 可直接展示给用户"""


def _brief(obj, limit=180):
    """把异常或报错正文压成一行短文案：浏览器报错常带多行日志，直接展示会撑坏结果页"""
    text = str(obj).strip()
    first_line = text.splitlines()[0] if text else ""
    name = type(obj).__name__ if isinstance(obj, BaseException) else ""
    return f"{name + ': ' if name else ''}{first_line[:limit]}"


def _dump(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


# ---------------------------------------------------------------- 提示词

_SYSTEM = (
    "你是 Web UI 自动化执行器，通过调用工具操作一个真实浏览器。\n"
    "每轮会给你【当前页面快照】，它是页面的可访问性树，每个节点后可能带一个 [ref=eN] 编号。\n"
    "规则：\n"
    "1 操作元素时，target 一律照抄快照里该节点的 ref 编号（如 e12），禁止编造或沿用记忆里的编号。\n"
    "2 ref 只对当前这份快照有效。页面一变化，编号可能整体重排，必须看新快照重新取。\n"
    "3 一次回复最多调用 2 个工具，且只能彼此不依赖（例如同时填账号框和密码框）；"
    "后一步依赖前一步的结果时，这次只调前一个，等下一轮看到新快照再决定。\n"
    "4 断言自己读快照判断：快照里能看到就说明成立，看不到就是没发生，不要反复用同一种方式确认。\n"
    "5 动作失败时，失败原文会在工具结果里给你。同一个动作失败过就不要重复它，"
    "换元素或换入口；同一目标连续两次不成，调用 case_fail 说明原因。\n"
    "6 用例步骤全部做完且页面表现符合预期时调用 case_done；"
    "找不到用例要求的入口、或需要接口/数据库/mock 等界面做不到的事调用 case_fail。\n"
    "7 不要点击与用例无关的东西；快照里没有的入口不要硬猜。\n"
    "8 需要等待页面加载时，用 browser_wait_for 或直接进入下一轮看新快照，不要用 browser_evaluate 自己写等待逻辑。\n"
    "9 快照是页面可访问性树，不含视觉样式：字体图标（眼睛一类的图标按钮）在快照里名称通常为空，"
    "密码框的掩码圆点也不会出现。这类特征变化看不出来是正常的，"
    "不要因此认定功能失效，也不要在结果描述里写「图标未变化」「密码框显示明文」这类快照给不出的结论；"
    "确需确认这类特征时，用 browser_evaluate 读元素真实属性再下结论"
    "（function 形如 () => ({type: document.querySelector('#password').type})，只读属性、不写等待逻辑），"
    "照实写你做了什么操作、读到了什么，把判断留给结论判定。"
)


def _case_message(case, target):
    steps = [{"step": i, "text": (s.get("text") or "")[:300],
              "expect": (s.get("expect") or "")[:200]}
             for i, s in enumerate(case.get("steps") or [], start=1)]
    return (
        f"【用例名称】{case.get('name')}\n"
        f"【目标页面】{target}（已打开）\n"
        f"【用例总预期】{_dump(case.get('asserts') or [])}\n"
        f"【用例步骤】{_dump(steps)}\n"
        "请从当前页面开始，按步骤操作，完成后调用 case_done。"
    )


def _snapshot_message(snap, turn):
    return (f"【第 {turn} 轮 · 当前页面快照】\n"
            f"{snap if snap.strip() else '（快照为空，页面可能还在加载，可先 browser_wait_for 再试）'}\n"
            "请依据这份快照决定下一步操作。")


_SNAPSHOT_MARK = "【第 "


def _prune_snapshots(messages):
    """
    只逐字保留最近几轮的快照，更早的折叠成一行。

    可访问性快照是这条链路上最大的一块 token，一条用例十几轮下来如果不折叠，
    上下文体量会直接顶到模型上限。历史动作本身已作为工具结果留在会话里，
    折叠快照不丢执行轨迹。
    """
    idx = [i for i, m in enumerate(messages)
           if m.get("role") == "user" and str(m.get("content") or "").startswith(_SNAPSHOT_MARK)]
    for i in idx[:-SNAPSHOT_TURNS_KEEP]:
        head = str(messages[i]["content"]).splitlines()[0]
        messages[i] = {"role": "user", "content": f"{head.rstrip('】')}·快照已折叠，请以下面最新快照为准】"}


# ---------------------------------------------------------------- 模型调用

def _ask_json(messages, timeout, label, model_id=None):
    """调模型并解析 JSON，整体带看门狗超时"""
    with ThreadPoolExecutor(max_workers=1) as ex:
        fut = ex.submit(chat, messages, model_id, 0.2)
        try:
            text, truncated = fut.result(timeout=timeout)
        except FutureTimeout:
            raise PlanError(f"{label}超时（超过 {timeout} 秒未返回），请重试或换更快的模型")
    if truncated:
        raise PlanError(f"{label}失败：模型输出超过长度上限被截断，请减少步骤数量后重试")
    data = extract_json_object(text)
    if not isinstance(data, dict):
        logger.warning(f"{label}返回内容无法解析为 JSON: {str(text)[:300]}")
        raise PlanError(f"{label}失败：模型返回内容不是有效 JSON，请重试")
    return data


def _ask_tools(messages, tools, timeout, label, model_id=None):
    """
    带工具调模型，整体带看门狗超时；返回模型给出的 message

    看门狗只套在模型调用上（网络阻塞点）。浏览器动作走 MCP 子进程，
    本身有 CALL_TIMEOUT 兜底，不进这个线程池。
    """
    with ThreadPoolExecutor(max_workers=1) as ex:
        fut = ex.submit(chat_with_tools, messages, tools, model_id, 0.2)
        try:
            message, truncated = fut.result(timeout=timeout)
        except FutureTimeout:
            raise PlanError(f"{label}超时（超过 {timeout} 秒未返回），请重试或换更快的模型")
    if truncated:
        raise PlanError(f"{label}失败：模型输出超过长度上限被截断，请减少步骤数量后重试")
    return message


def _assistant_message(message):
    """把模型返回的 message 规整成能回填会话的形式（保留 tool_calls）"""
    msg = {"role": "assistant", "content": str(message.get("content") or "")[:1000]}
    calls = message.get("tool_calls")
    if isinstance(calls, list) and calls:
        msg["tool_calls"] = calls
    return msg


def _tool_message(call_id, text):
    return {"role": "tool", "tool_call_id": call_id or "", "content": text[:3000]}


def _parse_args(raw):
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        data = extract_json_object(raw)
        if isinstance(data, dict):
            return data
    return None


def _describe(name, args):
    """把一次工具调用压成一行中文说明，供执行记录展示"""
    hint = str(args.get("element") or args.get("target") or args.get("url")
               or args.get("text") or args.get("key") or "").strip()
    return f"{name}｜{hint[:60]}" if hint else name


# ---------------------------------------------------------------- 单条用例

def _nav_evidence(text):
    """导航结果正文里挑对用户有意义的信息，别把 Playwright 代码原文糊到结果上"""
    title = re.search(r"Page Title:\s*(.+)", text or "")
    if title and title.group(1).strip():
        return f"页面标题：{title.group(1).strip()[:60]}"
    return "页面已打开"


# ---------------------------------------------------------------- 执行留证图
# 截图只交给 MCP 落盘，我们拿回它写的绝对路径，再把文件挪进项目媒体目录。
# 两个坑实测踩过：
#   1) filename 给相对路径时，落点取决于 MCP 子进程的工作目录（往往就是项目根），
#      会把一堆 png 甩在工程里；所以必须传绝对路径。
#   2) MCP 在 Windows 上回显路径时把分隔符写成单反斜杠，正则要按单反斜杠取。
# 只有真失败才截图：截图本身要驱动浏览器、又占磁盘，全量留证没必要。
SCREENSHOT_DIR_NAME = "web_case_shots"
SCREENSHOT_URL_PREFIX = "/test_case/web_case_shot/"
_MAX_SCREENSHOTS_PER_CASE = 5   # 单条用例最多留几张，防跑飞用例刷爆磁盘
_MAX_SHOT_BYTES = 3 * 1024 * 1024   # 超过这个体积不展示，免得前端拉图卡住
_SHOT_PATH_RE = re.compile(r"\[Screenshot[^\]]*\]\(([^)]+\.(?:png|jpe?g|webp))\)")
_SHOT_SEQ = count()


def _shot_dir():
    return Path(settings.BASE_DIR) / "media" / SCREENSHOT_DIR_NAME


def _screenshot(mcp, case_id):
    """给当前页面拍一张留证图，返回 (media 下的相对路径, 绝对路径)；失败返回 ("", "")

    取证是附加信息，任何环节出问题都不该影响用例本身的结果，一律吞掉。
    """
    try:
        out_dir = _shot_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        safe_id = re.sub(r"[^0-9A-Za-z_.-]", "_", str(case_id or "case"))[:40]
        dest = out_dir / f"{safe_id}_{int(time.time())}_{next(_SHOT_SEQ)}.png"
        res = mcp.call("browser_take_screenshot",
                       {"scale": "css", "type": "png", "filename": str(dest)})
        if res.failed:
            logger.info("执行留证图未拍到: %s", res.brief(120))
            return "", ""
        path = next((p.strip() for p in _SHOT_PATH_RE.findall(res.text or "")
                     if os.path.isfile(p)), None)
        if not path:
            path = str(dest) if dest.is_file() else None
        if not path:
            return "", ""
        if os.path.abspath(path) != os.path.abspath(dest):
            os.replace(path, dest)
        if dest.stat().st_size > _MAX_SHOT_BYTES:
            logger.info("执行留证图过大，不展示: %s", dest)
            return "", ""
        return f"{SCREENSHOT_DIR_NAME}/{dest.name}", str(dest)
    except Exception as exc:   # noqa: BLE001 取证失败不影响执行结果
        logger.info("执行留证图处理异常：%s", exc)
        return "", ""


def _cleanup_shot_dirs(keep_hours=72):
    """删掉超时未读的留证图：结果只存在于本次响应里，旧图没人会再看"""
    try:
        root = _shot_dir()
        if not root.is_dir():
            return
        deadline = time.time() - keep_hours * 3600
        for item in root.iterdir():
            try:
                if item.is_file() and item.stat().st_mtime < deadline:
                    item.unlink()
            except OSError:
                pass
    except Exception as exc:   # noqa: BLE001 清理失败无所谓
        logger.info("清理执行留证图失败：%s", exc)


def _screenshot_response(rel_path):
    """按相对路径回一张留证图；路径越界或文件没了都只回 404"""
    from django.http import FileResponse, Http404
    name = str(rel_path or "").strip().lstrip("/")
    if name.startswith(SCREENSHOT_DIR_NAME + "/"):
        name = name[len(SCREENSHOT_DIR_NAME) + 1:]
    root = _shot_dir().resolve()
    target = (root / name).resolve()
    try:
        target.relative_to(root)   # 前缀比对会放过同级同名目录，用 relative_to 才严
    except ValueError:
        raise Http404("截图不存在或已清理")
    if not target.is_file():
        raise Http404("截图不存在或已清理")
    return FileResponse(open(target, "rb"), content_type="image/png")


def serve_screenshot(request, shot_name=""):
    """留证图访问入口：只回本功能自己生成的图片，不开放任意文件读取"""
    return _screenshot_response(shot_name)


def _normalize_base_url(url):
    text = str(url or "").strip()
    if not text:
        return "http://127.0.0.1:8000/"
    if not re.match(r"^https?://", text):
        text = "http://" + text
    return text if text.endswith("/") else text + "/"


def _normalize_target(url, base_url):
    """目标地址允许写相对路径（如 /test_plat/login/）"""
    text = str(url or "").strip()
    if not text:
        return _normalize_base_url(base_url)
    if re.match(r"^https?://", text):
        return text
    return _normalize_base_url(base_url) + text.lstrip("/")


def run_web_case(mcp, case, base_url, model_id=None, tools=None):
    """
    通过 Playwright MCP 执行一条网页用例。

    Args:
        mcp: 已建立的 PlaywrightMcp 会话（一批用例共用一个）
        tools: 交给模型的工具声明，由批量入口取一次复用

    Returns:
        tuple: (结果字典, 统计字典)
    """
    started = time.perf_counter()
    steps_result = []
    passed_cnt = failed_cnt = 0
    target = _normalize_target(case.get("target_url"), base_url)
    result = {
        "case_id": case.get("case_id", ""), "name": case.get("name", ""),
        "model": case.get("model", "未分类"), "source": case.get("source", ""),
        "db_id": case.get("db_id"),
        "mode": "web", "engine": "AI + Playwright MCP",
        "passed": None, "summary": "", "duration_ms": 0, "steps": steps_result,
        "screenshot": "", "executed": True,
    }
    if not target:
        result["executed"] = False
        result["summary"] = "未填写目标页面地址，无法执行"
        return result, {"passed": 0, "failed": 0, "skipped": 1}

    def ms(t0):
        return round((time.perf_counter() - t0) * 1000)

    shot_cnt = 0

    def take_shot():
        """拍一张失败现场图，返回前端可直接展示的地址；拍不到或超张数上限返回空串"""
        nonlocal shot_cnt
        if shot_cnt >= _MAX_SCREENSHOTS_PER_CASE:
            return ""
        rel, _ = _screenshot(mcp, case.get("db_id") or case.get("case_id") or "case")
        if not rel:
            return ""
        shot_cnt += 1
        return SCREENSHOT_URL_PREFIX + rel

    def add_step(idx, text, action, ok, error="", assert_result="", dur=0, shot=""):
        steps_result.append({
            "step": idx, "text": text[:300], "action": action, "passed": ok,
            "assert_result": assert_result, "error": error, "duration_ms": dur,
            "screenshot": shot,
        })

    probe_state = {"last": None, "events": []}   # 页面真值变化点，判定的关键证据

    nav_started = time.perf_counter()
    try:
        nav = mcp.goto(target)
    except McpError as exc:
        logger.error("网页用例打开页面失败: %s | %s", case.get("name"), exc)
        result["summary"] = f"页面打开失败：{_brief(exc, 150)}"
        result["executed"] = False
        add_step(1, f"打开页面 {target}", "goto", None, result["summary"], dur=ms(nav_started))
        result["duration_ms"] = ms(nav_started)
        return result, {"passed": 0, "failed": 0, "skipped": 1}
    add_step(1, f"打开页面 {target}", "goto", True, "", _nav_evidence(nav.text), ms(nav_started))

    messages = [{"role": "system", "content": _SYSTEM},
                {"role": "user", "content": _case_message(case, target)}]
    executed = []          # 给判定用的紧凑执行轨迹
    stop = None
    consecutive_bad = 0

    for turn in range(1, MAX_TURNS_PER_CASE + 1):
        if len(steps_result) >= MAX_STEPS_PER_CASE:
            stop = {"kind": "turns", "reason": f"累计操作达到 {MAX_STEPS_PER_CASE} 步上限仍未完成"}
            break

        turn_started = time.perf_counter()
        try:
            snap = mcp.snapshot()
        except McpError as exc:
            stop = {"kind": "stuck", "reason": f"第 {turn} 轮取页面快照失败：{_brief(exc, 150)}"}
            add_step(len(steps_result) + 1, "读取当前页面快照", "snapshot", None, stop["reason"])
            break
        _prune_snapshots(messages)
        messages.append({"role": "user", "content": _snapshot_message(snap, turn)})

        try:
            message = _ask_tools(messages, tools, TURN_TIMEOUT, f"第 {turn} 轮操作决策", model_id)
        except PlanError as exc:
            # 决策调用超时：已执行的动作是有价值的，带着现有轨迹继续走判定给出结论
            stop = {"kind": "stuck", "reason": f"第 {turn} 轮操作决策失败：{exc}"}
            add_step(len(steps_result) + 1, "询问模型下一步操作", "plan", None, str(exc))
            break
        except AIServiceError as exc:
            # 额度不足等账号类问题，再判一次也是同样报错，直接停
            result["summary"] = f"操作决策失败：{exc.message}"
            add_step(len(steps_result) + 1, "询问模型下一步操作", "plan", None, exc.message)
            result["duration_ms"] = round((time.perf_counter() - started) * 1000)
            return result, {"passed": 0, "failed": 1 if failed_cnt else 0,
                            "skipped": 0 if failed_cnt else 1}
        except Exception as exc:
            logger.exception("网页用例决策轮次异常: %s", case.get("name"))
            stop = {"kind": "stuck", "reason": f"第 {turn} 轮操作决策异常：{_brief(exc, 150)}"}
            add_step(len(steps_result) + 1, "询问模型下一步操作", "plan", None, stop["reason"])
            break

        messages.append(_assistant_message(message))
        calls = message.get("tool_calls")
        calls = calls if isinstance(calls, list) else []
        if not calls:
            # 模型只回文本没调工具：多半是在解释或反问，带一句提醒继续，别整条用例中断
            consecutive_bad += 1
            text = str(message.get("content") or "").strip()[:120]
            messages.append({"role": "user",
                             "content": f"请直接调用工具给出操作（上次只回了文本：{text}）"})
            if consecutive_bad >= MAX_CONSECUTIVE_FAILS:
                stop = {"kind": "stuck", "reason": f"连续 {consecutive_bad} 次没能给出有效操作，已停止"}
                break
            continue

        consecutive_bad = 0
        for call in calls[:_MAX_CALLS_PER_TURN]:
            fn = call.get("function") or {}
            name = str(fn.get("name") or "").strip()
            call_id = call.get("id")
            args = _parse_args(fn.get("arguments"))

            if name in ("case_done", "case_fail"):
                messages.append(_tool_message(call_id, "已收到，执行结束"))
                stop = {"kind": "done" if name == "case_done" else "fail",
                        "reason": str((args or {}).get("thought") or "")}
                break
            if args is None:
                consecutive_bad += 1
                messages.append(_tool_message(call_id, "参数不是有效 JSON，请重新给出"))
                continue
            if name in _DENIED_TOOLS or not name.startswith("browser_"):
                consecutive_bad += 1
                messages.append(_tool_message(call_id, f"工具 {name} 不在本次执行允许范围内"))
                continue

            idx = len(steps_result) + 1
            act_started = time.perf_counter()
            try:
                call_result = mcp.call(name, args)
            except McpError as exc:
                # 进程级故障（子进程退出等）继续下去也没有意义
                stop = {"kind": "stuck", "reason": f"浏览器通信中断：{_brief(exc, 150)}"}
                add_step(idx, _describe(name, args), name, None, stop["reason"],
                         dur=ms(act_started))
                break

            messages.append(_tool_message(call_id, call_result.text))
            thought = str(message.get("content") or "").strip()[:120]
            if call_result.failed:
                failed_cnt += 1
                consecutive_bad += 1
                detail = call_result.brief(150)
                shot = take_shot()
                executed.append({"passed": False, "step": idx, "action": name,
                                 "target": _describe(name, args), "thought": thought,
                                 "error": detail})
                add_step(idx, _describe(name, args), name, False, detail,
                         dur=ms(act_started), shot=shot)
                # 这一步没成，后面的动作可能建立在它上面，先停下来让模型看新快照
                break
            passed_cnt += 1
            consecutive_bad = 0
            # 动作可能改了页面内在状态（type/class），快照看不出来，这里单独测一次真值
            truth = _note_probe(mcp, name, idx, probe_state)
            detail = call_result.code[:200]
            row = {"passed": True, "step": idx, "action": name,
                   "target": _describe(name, args), "thought": thought,
                   "code": call_result.code}
            if truth:
                detail = f"{detail} ‖ 页面真值 {truth}"[:400]
                row["truth"] = truth
            add_step(idx, _describe(name, args), name, True, "", detail, dur=ms(act_started))
            executed.append(row)

        if stop:
            break
        if consecutive_bad >= MAX_CONSECUTIVE_FAILS:
            stop = {"kind": "stuck", "reason": f"连续 {consecutive_bad} 步没能推进，已停止"}
            break
        logger.info("网页用例第 %s 轮完成，累计 %s 步，耗时 %s 秒",
                    turn, len(steps_result), round(time.perf_counter() - turn_started, 1))
    else:
        stop = {"kind": "turns", "reason": f"达到 {MAX_TURNS_PER_CASE} 轮上限仍未完成"}

    if stop and stop["kind"] == "fail":
        result["summary"] = f"无法自动执行：{stop['reason'] or '当前页面无法完成该用例'}"
        result["screenshot"] = take_shot()
        result["duration_ms"] = round((time.perf_counter() - started) * 1000)
        return result, {"passed": 0, "failed": 1 if failed_cnt else 0,
                        "skipped": 0 if failed_cnt else 1}

    if stop and stop["kind"] == "done" and not executed:
        # 模型一个动作都没做就说完成，等于这条用例没验过任何东西，不该进判定
        result["summary"] = f"模型未执行任何操作即结束：{stop['reason'] or '未说明原因'}"
        result["duration_ms"] = round((time.perf_counter() - started) * 1000)
        return result, {"passed": 0, "failed": 0, "skipped": 1}

    verdict, summary, evidence = _judge(mcp, case, executed, model_id, probe_state)
    if evidence and steps_result:
        last = steps_result[-1]
        last["assert_result"] = (str(last.get("assert_result") or "") + " | " + evidence)[:400]

    # 用本地执行结果兜住「模型说通过但其实有动作失败」
    if verdict is True and failed_cnt:
        verdict, summary = False, f"结论判定为通过，但有 {failed_cnt} 步操作失败：{summary}"
    elif verdict is False and failed_cnt:
        summary = f"{failed_cnt} 步操作失败；{summary}"
    elif verdict is None and failed_cnt:
        verdict, summary = False, f"{failed_cnt} 步操作失败：{summary}"

    if stop and stop["kind"] not in ("done", "fail"):
        # 没跑完就中断的用例，不能显示成"通过"，操作没走完结论也无从谈起
        if verdict is True:
            verdict = False
        summary = f"{summary}（用例未执行完：{stop['reason']}）"[:400]

    if verdict in (False, None) and not result["screenshot"] and not any(
            s.get("screenshot") for s in steps_result):
        # 判失败要图；判「无从验证」更要图——结论让人工确认，图就是给人看的那一眼
        result["screenshot"] = take_shot()

    result["passed"] = verdict
    result["summary"] = summary[:400]
    result["duration_ms"] = round((time.perf_counter() - started) * 1000)
    return result, {"passed": 1 if verdict is True else 0,
                    "failed": 1 if verdict is False else 0,
                    "skipped": 1 if verdict is None else 0}


# ---------------------------------------------------------------- 页面真值探针
# 快照（可访问性树）里没有 input.type、不画掩码圆点、字体图标名称恒为空，
# 于是「密码明密文切换」「图标切换」这类预期从快照上永远取不到证据。
# 实测（直连真页面，零额度）证明用 browser_evaluate 读 DOM 属性可以精确测出：
#   初始 type=password / -webkit-text-security=disc / class 含 fa-eye
#   点一次 type=text / sec=none / class 变 fa-eye-slash
#   再点一次回到初始值
# 探针脚本固定由我们发出，不让模型自己写 JS，一次调用不额外烧额度。
# browser_evaluate 的取值在返回正文的 "### Result" 段里，偶尔会被二次 JSON 编码，剥两层。
_PROBE_JS = """() => {
  const inputs = Array.from(document.querySelectorAll('input')).slice(0, 10).map(el => {
    const cs = getComputedStyle(el);
    const hint = ((el.id || '') + ' ' + (el.placeholder || '') + ' ' + (el.name || ''));
    return {id: el.id || '', type: el.type || '', hint: hint.slice(0, 20),
            len: (el.value || '').length, mask: cs.webkitTextSecurity || ''};
  });
  const icons = Array.from(document.querySelectorAll('i,span,button,a'))
    .filter(e => /fa-eye|toggle|eye/i.test(String(e.className || '')) || e.title)
    .slice(0, 8)
    .map(e => ({tag: e.tagName.toLowerCase(), title: e.title || '',
                cls: String(e.className || '').trim().slice(0, 60)}));
  return {inputs, icons};
}"""
_RESULT_SEG_RE = re.compile(r"###\s*Result\s*\n(.*?)(?=###|\Z)", re.S)


def _probe_truth(mcp):
    """读页面真值（输入框 type/掩码、图标 class），压成一行短文本；取不到就返回空串"""
    try:
        res = mcp.call("browser_evaluate", {"function": _PROBE_JS}, timeout=30)
    except Exception as exc:  # noqa: BLE001 探针是附加证据，失败不该影响判定
        logger.info("页面真值探针未取到：%s", exc)
        return ""
    if res.failed:
        logger.info("页面真值探针报错：%s", res.brief(120))
        return ""
    seg = _RESULT_SEG_RE.search(res.text or "")
    if not seg:
        return ""
    body = seg.group(1).strip()
    data = None
    for _ in range(2):  # 兼容一层或两层 JSON 编码
        try:
            data = json.loads(body)
        except ValueError:
            break
        if not isinstance(data, str):
            break
        body = data
    if not isinstance(data, dict):
        return ""
    rows = []
    for it in data.get("inputs") or []:
        if not isinstance(it, dict):
            continue
        tag = it.get("id") or it.get("hint") or "input"
        rows.append(f"{tag}: type={it.get('type') or '?'}, 掩码={it.get('mask') or 'none'}, "
                    f"长度={it.get('len', 0)}")
    icon_rows = [f"{i.get('tag')}[{i.get('cls') or i.get('title') or ''}]"
                 for i in (data.get("icons") or []) if isinstance(i, dict)][:6]
    out = "输入框: " + " | ".join(rows)
    if icon_rows:
        out += f" ‖ 图标: {' | '.join(icon_rows)}"
    return out.replace("\n", " ")[:800]


# 有些动作不会改动页面状态，读真值纯属浪费一次往返
_PROBE_SKIP_ACTIONS = {"browser_wait_for", "browser_take_screenshot", "browser_console_messages",
                       "browser_network_requests", "browser_tab_list"}
_MAX_PROBE_EVENTS = 6


def _note_probe(mcp, name, idx, state):
    """
    动作成功后读一次页面真值，只在和上次不同时记一笔。

    必须逐步记，不能只在最后读一次：像「点眼睛切明文，再点切回掩码」这类用例，
    终态和初态是一样的，只看最后一眼会误判成"从没切换过"。变化点才是证据。
    """
    if name in _PROBE_SKIP_ACTIONS:
        return ""
    truth = _probe_truth(mcp)
    if not truth or truth == state.get("last"):
        return ""
    state["last"] = truth
    if len(state["events"]) < _MAX_PROBE_EVENTS:
        state["events"].append({"step": idx, "action": name, "truth": truth})
    return truth


def _format_probe(events, final_truth):
    """把变化点串成给判定器看的文本"""
    lines = [f"第{ev.get('step')}步 {ev.get('action')} 后：{ev.get('truth')}"
             for ev in (events or []) if isinstance(ev, dict)]
    if final_truth:
        lines.append(f"操作全部结束后：{final_truth}")
    return "\n".join(lines)


def _build_verify_messages(case, snap, executed, probe=""):
    sys = (
        "你是 Web UI 测试结论判定器。依据【操作后页面快照】和【各步骤执行结果】，"
        "对照【预期结果】给出结论。\n"
        "只输出严格 JSON："
        "{\"verdict\":\"passed|failed|blocked\",\"reason\":\"一句话中文结论\","
        "\"evidence\":[\"关键证据1\",\"证据2\"]}\n"
        "passed=预期确实满足；failed=页面行为与预期不符（包括该被拦截却没拦截、"
        "该截断却没截断）；blocked=前提无法构造或页面缺少完成用例所需的入口，"
        "导致无从验证。\n"
        "不要因为步骤执行没报错就判 passed，必须在快照里看到预期真实出现。\n"
        "不要因为页面没有对应功能就判 failed，那种情况判 blocked。\n"
        "取证铁律（违反即误判，务必遵守）：\n"
        "1. 证据只能来自【操作后页面快照】原文与【页面真值探针】数据。你在前面步骤里"
        "往输入框填过什么文本，不代表页面上此刻就显示着那段文本，禁止拿填过的值当作页面现状。\n"
        "2. 快照是页面可访问性树，不呈现视觉样式：图标按钮名称通常为空、掩码圆点不会出现、"
        "也不提供输入框的 type 属性。所以「快照里看不出来」既不是证据也不是反证，"
        "禁止用「图标没变」「没看到掩码圆点」「密码框显示明文」作为失败依据。\n"
        "3. 上述这类特征改用【页面真值探针】判定：type=password 或 掩码=disc 即掩码态，"
        "type=text 且 掩码=none 即明文态，图标 class 在 fa-eye 与 fa-eye-slash 之间变化即图标已切换。"
        "预期要求的切换在探针数据里确实发生了就判 passed，明确没发生（点完仍是原值）判 failed，"
        "并在 evidence 里引用探针原值。\n"
        "4. 只有快照和探针都提供不了该特征时（如颜色、字号、动画这类不落在属性上的效果），"
        "才判 blocked，并在 reason 里写明「该预期无法从页面快照与真值探针取证，需人工确认」。\n"
        "只输出 JSON。"
    )
    user = (
        f"【预期结果】{_dump(case.get('asserts') or [])}\n"
        f"【用例步骤与预期】{_dump([{'t': s.get('text'), 'e': s.get('expect')} for s in (case.get('steps') or [])])}\n"
        f"【各步骤执行结果】{_dump(executed)}\n"
        f"【页面真值探针】{probe or '（未取到，仅可用快照）'}\n"
        f"【操作后页面快照】\n{snap or '（快照为空）'}\n"
    )
    return [{"role": "system", "content": sys}, {"role": "user", "content": user}]


def _judge(mcp, case, executed, model_id=None, probe_state=None):
    """
    取最终页面快照与真值变化点交模型判定。

    Returns:
        tuple: (是否通过 None/True/False, 一句话结论, 页面原文证据)
    """
    state = probe_state or {}
    probe = _format_probe(state.get("events"), _probe_truth(mcp))
    try:
        snap = mcp.snapshot()
        raw = _ask_json(_build_verify_messages(case, snap, executed, probe), VERIFY_TIMEOUT,
                        "执行结果判定", model_id)
    except PlanError as exc:
        return None, f"操作已执行，但结论判定失败：{exc}", ""
    except AIServiceError as exc:
        return None, f"操作已执行，但结论判定失败：{exc.message}", ""
    except McpError as exc:
        return None, f"操作已执行，但判定前取页面快照失败：{_brief(exc, 150)}", ""
    except Exception:
        logger.exception("网页用例判定阶段失败: %s", case.get("name"))
        return None, "操作已执行，但结论判定出现异常", ""

    v = _VERDICT_MAP.get(str(raw.get("verdict") or "").strip().lower())
    reason = str(raw.get("reason") or "").strip()[:200]

    evidence = ""
    evid = raw.get("evidence")
    if isinstance(evid, list) and evid:
        evidence = "；".join(str(x)[:80] for x in evid[:3])
        if snap:
            # 证据里若引用了快照内容，帮用户截一段原文佐证，避免只剩模型的一面之词
            quote = next((line.strip()[:80] for line in snap.splitlines()
                          if any(str(x)[:12] in line for x in evid)), "")
            if quote:
                evidence = f"{evidence}｜快照原文：{quote}"

    if v is True:
        return True, reason or "预期结果已满足", evidence
    if v is False:
        return False, reason or "页面行为与预期不符", evidence
    return None, reason or "无法构造该场景，无从验证", evidence


MAX_WEB_CASES = 20            # 单次批量执行的网页用例上限
WEB_TOTAL_BUDGET = 600        # 整批用例的时间预算（秒），超出的标为未执行


def _skipped_result(case, reason):
    """未真正执行的用例占位结果，保证前端每条用例都有行可渲染"""
    return {
        "case_id": case.get("case_id", ""), "name": case.get("name", ""),
        "model": case.get("model", "未分类"), "source": case.get("source", ""),
        "db_id": case.get("db_id"),
        "mode": "web", "engine": "AI + Playwright MCP",
        "passed": None, "summary": reason, "duration_ms": 0, "screenshot": "",
        "executed": False,
        "steps": [{"step": 1, "text": "未执行", "action": "-", "passed": None,
                   "assert_result": "", "error": reason, "duration_ms": 0,
                   "screenshot": ""}],
    }


def run_web_cases(cases, base_url, model_id=None, target_url="", total_budget=WEB_TOTAL_BUDGET):
    """
    批量执行网页用例：全程只起一个 Playwright MCP 进程，逐条串行（同浏览器并行会互相干扰）。

    Args:
        cases: 已归一化的用例列表，元素需含 name/case_steps/case_asserts，
               可选 target_url（缺省用 target_url 参数，再缺省用 base_url）
        total_budget: 整批时间预算，超出后剩余用例标为未执行

    Returns:
        tuple: (results, stat, note)
    """
    started = time.perf_counter()
    results = []
    note = ""  # 全程可能一次都不被赋值，先建空串，否则收尾取用会未定义
    _cleanup_shot_dirs()
    if len(cases) > MAX_WEB_CASES:
        note = f"网页自动化单次最多执行 {MAX_WEB_CASES} 条，已按顺序取前 {MAX_WEB_CASES} 条"
        cases = cases[:MAX_WEB_CASES]
    stat = {"total": len(cases), "passed": 0, "failed": 0, "skipped": 0, "duration_ms": 0}

    if not cases:
        return results, stat, note or "没有需要执行的用例"

    default_target = _normalize_target(target_url, base_url)
    try:
        with PlaywrightMcp() as mcp:
            tools = mcp.openai_tools(_LOCAL_TOOLS)
            logger.info("Playwright MCP 工具清单就绪，共 %s 个", len(tools))
            for index, case in enumerate(cases):
                if time.perf_counter() - started > total_budget:
                    rest = cases[index:]
                    for item in rest:
                        results.append(_skipped_result(
                            item, f"整批执行超过 {int(total_budget)} 秒预算，未执行"))
                        stat["skipped"] += 1
                    note = (f"本批共 {len(cases)} 条，已执行 {index} 条"
                            f"后达到时间预算，其余 {len(rest)} 条标为未执行")
                    break
                if not case.get("target_url"):
                    case["target_url"] = default_target
                try:
                    one_result, one_stat = run_web_case(
                        mcp, case, base_url, model_id=model_id, tools=tools)
                except Exception as exc:
                    logger.exception("网页用例执行异常: %s", case.get("name"))
                    one_result = _skipped_result(case, f"执行异常：{_brief(exc, 150)}")
                    one_stat = {"passed": 0, "failed": 0, "skipped": 1}
                results.append(one_result)
                for key in ("passed", "failed", "skipped"):
                    stat[key] += one_stat.get(key, 0)
    except McpError as exc:
        # 环境类问题（没装 Node、npm 拉包失败、子进程退出）：整批都跑不了，说清楚原因
        note = str(exc)
        logger.error("Playwright MCP 不可用: %s", note)
        if not results:
            for case in cases:
                results.append(_skipped_result(case, note))
                stat["skipped"] += 1
    except PlanError as exc:
        note = str(exc)
        if not results:
            for case in cases:
                results.append(_skipped_result(case, note))
                stat["skipped"] += 1
    except Exception as exc:
        logger.exception("网页自动化批量执行失败")
        note = f"浏览器执行失败：{_brief(exc, 150)}"
        if not results:
            for case in cases:
                results.append(_skipped_result(case, note))
                stat["skipped"] += 1

    stat["duration_ms"] = round((time.perf_counter() - started) * 1000)
    _write_back_exec_status(results)
    if not note:
        note = f"网页自动化执行完成，共 {stat['total']} 条"
    return results, stat, note


def _write_back_exec_status(results):
    """把网页执行结论写回用例的执行状态，status 必须保持第一个键（前端与筛选都按首键取）"""
    from case_platform.models import TestCase

    for item in results:
        case_id = item.get("db_id")
        if not case_id or item.get("passed") is None:
            continue
        try:
            TestCase.objects.filter(case_id=case_id).update(
                exec_status={"status": "通过" if item["passed"] else "不通过"})
        except Exception:
            logger.exception("回写用例执行状态失败: %s", case_id)
