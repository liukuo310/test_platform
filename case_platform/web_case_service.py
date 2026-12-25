"""网页自动化用例执行引擎（Playwright + 大模型规划）

与 run_case_service（接口执行器）并列：接口执行器只认「POST /a/b/」这类步骤，
本引擎处理自然语言 UI 步骤（「在账号框输入…」「点击【登录】按钮」）。

一条用例的流转（决策循环）：
  打开目标页 → 抓当前页面可交互元素清单 → 把动作声明成工具交给模型
  → 模型调用工具给出接下来要做的动作（一次可连发多个互不依赖的动作）
  → 本地逐个执行 → 重新抓页面 → 再交给模型……直到模型调用 done 或 fail
  → 模型判定预期结果 → 汇总
每一步操作都由模型现场决定，本地程序只负责执行模型给出的动作，
不预先规划整条脚本。代价是模型调用次数随步骤数增长，因此设有轮次与额度上限。
"""

import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout

from ai_core.client import chat, chat_with_tools
from ai_core.errors import AIServiceError
from ai_core.jsonx import extract_json_object

logger = logging.getLogger(__name__)

MAX_TURNS_PER_CASE = 15       # 单条用例最多问模型几次（每次可以连发几个互不依赖的动作）
TURN_TIMEOUT = 60             # 单轮决策调用的看门狗
VERIFY_TIMEOUT = 90           # 判定调用整体看门狗
MAX_CONSECUTIVE_FAILS = 3     # 连续几步失败就停手，别让模型一直瞎试烧额度
_MAX_CALLS_PER_TURN = 4       # 一轮最多采纳几个动作，防止模型一口气发几十个
MAX_STEPS_PER_CASE = 25       # 单条用例累计执行动作上限，配合轮次上限双重兜住跑飞的用例

# 动作白名单：只接受这几类，避免模型返回任意代码
ALLOWED_ACTIONS = {"fill", "click", "press", "select", "expect", "scroll"}

# expect 既没给文本也没给可定位元素时的返回值：无从验证，不算失败
_NO_WAY_VERIFY = "__no_way_verify__"

_LOCATOR_KEYS = ("label", "placeholder", "role", "role_name", "text", "css", "nth")

_LOCATOR_REPR = {"label": "标签", "placeholder": "占位符", "role_name": "名称",
                 "text": "文本", "css": "CSS"}

_VERDICT_MAP = {"passed": True, "failed": False, "blocked": None, "unknown": None}


class PlanError(Exception):
    """规划/判定阶段无法继续，message 可直接展示给用户"""


# ---------------------------------------------------------------- Playwright 定位

def _by_spec(page, spec):
    """把定位描述转成 Playwright locator；无有效键返回 None"""
    for key in _LOCATOR_KEYS:
        val = spec.get(key)
        if val is None or str(val).strip() == "":
            continue
        nth = spec.get("nth")
        index = nth if isinstance(nth, int) and 0 <= nth < 50 else 0
        if key == "label":
            return page.get_by_label(str(val), exact=False).nth(index)
        if key == "placeholder":
            return page.get_by_placeholder(str(val), exact=False).nth(index)
        if key == "role_name":
            role = str(spec.get("role") or "button").lower()
            if role not in ("button", "textbox", "link", "checkbox", "radio", "combobox"):
                role = "button"
            return page.get_by_role(role, name=str(val), exact=False).nth(index)
        if key == "text":
            return page.get_by_text(str(val), exact=False).nth(index)
        if key == "css":
            try:
                return page.locator(str(val)).nth(index)
            except Exception:
                return None
    return None


def _brief(exc, limit=180):
    """把异常压成一行短文案：Playwright 报错常带 Call log 多行日志，直接展示会撑坏结果页"""
    text = str(exc).strip()
    first_line = text.splitlines()[0] if text else ""
    return f"{type(exc).__name__}: {first_line[:limit]}"


def _do_action(page, action, spec, value):
    """执行一个原子动作；失败返回错误信息，成功返回 None"""
    if action == "expect":
        text = str(spec.get("text") or spec.get("label") or value or "").strip()
        if not text:
            # 模型常把「验证注册页有账号输入框」这类断言写成不带文本的 expect，
            # 这种断言的正确验法是看元素在不在，而不是在页面上找文本
            loc = _by_spec(page, spec)
            if loc is None:
                return _NO_WAY_VERIFY
            try:
                loc.wait_for(state="visible", timeout=4000)
                return None
            except Exception as exc:
                return f"页面上未找到该元素（{_brief(exc)}）"
        try:
            page.locator(f"text={text}").first.wait_for(state="visible", timeout=3000)
            return None
        except Exception:
            body_text = ""
            try:
                body_text = page.locator("body").inner_text(timeout=3000) or ""
            except Exception:
                pass
            if text in body_text:
                return None
            return f"页面上未找到文本「{text}」"

    loc = _by_spec(page, spec)
    if loc is None:
        return "定位信息不完整（需要 label / placeholder / role_name / text / css 之一）"
    try:
        loc.wait_for(state="visible", timeout=4000)
        if action == "fill":
            loc.fill(str(value if value is not None else ""))
        elif action == "click":
            try:
                # 平台页面常有持续动画背景，Playwright 默认的稳定性/遮挡检查会一直等不满而超时
                loc.click(timeout=4000, force=True)
            except Exception:
                # 极端情况下直接在元素上派发 click 事件，链接跳转同样生效
                loc.dispatch_event("click")
        elif action == "press":
            key = str(value or spec.get("key") or "Enter")
            loc.press(key)
        elif action == "select":
            loc.select_option(label=str(value)) if value else loc.select_option(index=0)
        elif action == "scroll":
            loc.scroll_into_view_if_needed(timeout=3000)
        else:
            return f"不支持的动作: {action}"
        page.wait_for_timeout(250)
        return None
    except Exception as exc:
        return f"操作失败: {_brief(exc)}"


# ---------------------------------------------------------------- 元素清单

_SCAN_JS = r"""
() => {
  const out = [];
  const esc = (s) => String(s).replace(/["\\\\]/g, '\\\\$&');
  // 给每个元素算一个可直接照抄的 CSS 选择器，优先 id，其次表单+name
  const selOf = (el) => {
    if (el.id) return '#' + el.id;
    const f = (el.form && el.form.id) ? '#' + el.form.id + ' ' : '';
    if (el.name) return f + el.tagName.toLowerCase() + '[name="' + esc(el.name) + '"]';
    if ((el.type || '').toLowerCase() === 'submit') return f + 'input[type="submit"]';
    return '';
  };
  const pick = (el, kind, name) => {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return;
    out.push({
      tag: el.tagName.toLowerCase(),
      type: (el.getAttribute('type') || '').toLowerCase(),
      kind: kind,
      name: (name || '').replace(/\s+/g, ' ').trim().slice(0, 60),
      id: el.id || '',
      ph: el.placeholder || '',
      sel: selOf(el),
      value: (el.tagName === 'INPUT' && (el.type || '').toLowerCase() !== 'password')
             ? String(el.value || '').slice(0, 40) : '',
      disabled: el.disabled === true,
      maxlen: parseInt(el.getAttribute('maxlength') || '0', 10) || 0,
    });
  };
  const labelOf = (el) => {
    if (el.labels && el.labels.length) return el.labels[0].innerText || '';
    const id = el.id;
    if (id) {
      const l = document.querySelector("label[for='" + id + "']");
      if (l) return l.innerText || '';
    }
    const wrap = el.closest('label');
    if (wrap) return wrap.innerText || '';
    return el.getAttribute('aria-label') || '';
  };
  document.querySelectorAll('input,textarea,select').forEach(el => {
    const t = (el.type || el.tagName.toLowerCase()).toLowerCase();
    if (t === 'hidden' || el.hidden) return;
    // 提交/按钮类 input 交给下面的按钮分支，避免同一按钮出现两条清单
    if (t === 'submit' || t === 'button' || t === 'reset' || t === 'image') return;
    pick(el, 'input', labelOf(el) || el.name || '');
  });
  const seen = new Set();
  document.querySelectorAll('button, [role=button], input[type=submit], a').forEach(el => {
    let txt = ((el.innerText || '').trim() || el.value || '').replace(/\s+/g, ' ').trim();
    // 图标按钮常没有可见文字（登录页的显示密码按钮只有个眼睛图标），退回 aria-label / title
    if (!txt) txt = (el.getAttribute('aria-label') || el.getAttribute('title') || '').replace(/\s+/g, ' ').trim();
    if (!txt) return;
    const key = el.tagName + '|' + txt;
    if (seen.has(key)) return;
    seen.add(key);
    pick(el, el.tagName.toLowerCase() === 'a' ? 'link' : 'button', txt.slice(0, 40));
  });
  const body = document.body ? (document.body.innerText || '') : '';
  return {
    url: location.href,
    elements: out.slice(0, 80),
    text_head: body.replace(/\s+/g, ' ').trim().slice(0, 1500),
  };
}
"""


def scan_page(page):
    """抓取当前页面可交互元素清单与可见文本

    注意：Playwright 同步接口绑定创建它的线程，不能在子线程里调用 page.evaluate，
    所以这里不用线程池看门狗；抓 DOM 的脚本本身是同步执行不会长阻塞，
    页面就绪性由调用方的 goto 与等待保证。
    """
    try:
        snapshot = page.evaluate(_SCAN_JS)
    except Exception as exc:
        raise PlanError(f"页面元素读取失败：{_brief(exc)}")
    if not isinstance(snapshot, dict):
        raise PlanError("页面元素读取返回异常，无法继续")
    snapshot["elements"] = snapshot.get("elements") or []
    return snapshot


# ---------------------------------------------------------------- 模型交互

def _dump(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


# 交给模型的工具（function calling）声明：动作名即本地支持的原子操作，
# 模型只能从这些工具里选，参数由 JSON Schema 约束，杜绝它返回任意代码
_LOCATOR_SCHEMA = {
    "type": "object",
    "description": ("要在页面上操作的那个元素。必须从【当前页面快照】的 elements 里挑，"
                    "字段值照抄快照原文，禁止编造。只填一个定位方式即可。"),
    "properties": {
        "css": {"type": "string", "description": "快照里该元素的 sel 原文，最精确，sel 非空时优先用它"},
        "placeholder": {"type": "string", "description": "快照里该元素的 ph 原文"},
        "label": {"type": "string", "description": "快照里该元素的 name 原文（输入框的标签文本）"},
        "role": {"type": "string", "enum": ["button", "textbox", "link", "checkbox", "radio", "combobox"],
                 "description": "配合 role_name 使用，按钮填 button、链接填 link、输入框填 textbox"},
        "role_name": {"type": "string", "description": "配合 role 使用，快照里该元素的 name 原文"},
        "text": {"type": "string", "description": "页面上要出现/验证的文本；expect 断言用这个字段"},
        "nth": {"type": "integer", "description": "同一定位命中多个时取第几个，从 0 开始，默认 0"},
    },
}

_VALUE_DESC = {
    "fill": "要输入的完整内容。快照给出 maxlen 且用例要求超长输入时，按用例要求写足长度，由页面自身截断",
    "press": "要按的键名，默认 Enter",
    "select": "下拉框要选中的选项文本；留空则选第一项",
}

_TOOL_DESC = {
    "fill": "在输入框里填写内容",
    "click": "点击按钮、链接或其他可点击元素",
    "press": "在某个元素上按键（如提交表单时按 Enter）",
    "select": "选择下拉框的某一项",
    "expect": "验证页面上出现了某个文本或某个元素",
    "scroll": "把某个元素滚动到可视区域",
    "done": "用例步骤已全部做完且页面表现符合预期，结束执行",
    "fail": "页面上找不到用例要求的入口，或需要接口/数据库/mock 等浏览器界面做不到的事，放弃执行",
}


def _turn_tools():
    """组装工具声明：每个动作一个工具，参数统一为 thought + locator + value"""
    tools = []
    for name in ("fill", "click", "press", "select", "expect", "scroll"):
        props = {"thought": {"type": "string", "description": "一句话说明为什么这么操作"},
                 "locator": dict(_LOCATOR_SCHEMA)}
        if name in _VALUE_DESC:
            props["value"] = {"type": "string", "description": _VALUE_DESC[name]}
        tools.append({"type": "function",
                      "function": {"name": name, "description": _TOOL_DESC[name],
                                   "parameters": {"type": "object", "properties": props,
                                                  "required": ["thought", "locator"]}}})
    for name in ("done", "fail"):
        tools.append({"type": "function", "function": {
            "name": name, "description": _TOOL_DESC[name],
            "parameters": {"type": "object",
                           "properties": {"thought": {"type": "string",
                                                      "description": "一句话说明结论或放弃的原因"}},
                           "required": ["thought"]}}})
    return tools


_TURN_TOOLS = _turn_tools()


def _turn_snapshot(snapshot, limit=60):
    """压一份给模型看的页面快照：只留决策用得上的字段，控制每轮 token 消耗"""
    slim = []
    for el in (snapshot.get("elements") or [])[:limit]:
        slim.append({k: el[k] for k in ("kind", "name", "ph", "sel", "type", "maxlen", "disabled")
                     if el.get(k) not in (None, "", 0, False)})
    return {
        "url": snapshot.get("url", ""),
        "elements": slim,
        "text_head": str(snapshot.get("text_head") or "")[:900],
    }


def _build_turn_messages(case, snapshot, history, turn, last_error):
    """单轮决策提示词：页面快照交给模型，由它调用工具决定接下来做什么"""
    steps = [{"step": i, "text": (s.get("text") or "")[:300],
              "expect": (s.get("expect") or "")[:200]}
             for i, s in enumerate(case.get("steps") or [], start=1)]
    sys = (
        "你是 Web UI 自动化执行器，通过调用工具操作真实浏览器。\n"
        "每次输入会给你【用例步骤】【已执行动作】【当前页面快照】，"
        "你根据当前页面决定接下来要做的操作，通过调用对应工具告诉我。\n"
        "规则：\n"
        "1 定位必须来自【当前页面快照】的 elements，优先级：sel 非空时 locator.css 照抄 sel 原文；"
        "其次 placeholder 照抄 ph 原文；再次 label 照抄 name 原文；"
        "按钮用 role=button + role_name 照抄 name 原文，链接用 role=link + role_name。"
        "禁止编造元素。\n"
        "2 可以在一次回复里连续调用多个工具，但只能是彼此不依赖的动作"
        "（例如依次填完账号框和密码框）；后一步依赖前一步的结果时，这次只调用前一个，"
        "等看到新页面快照后再决定。\n"
        "3 用例步骤全部做完且页面表现符合预期时，调用 done 结束；"
        "找不到用例要求的入口、或需要接口/数据库/mock 等界面做不到的事，调用 fail 并说明原因。\n"
        "4 同一个动作失败过就不要再重复它，换定位方式或换入口；"
        "同一目标连续试过两次仍不行，直接调用 fail。\n"
        "5 已执行动作显示某步失败时，先想清楚失败原因再决定下一步，"
        "不要盲目重复，也不要跳过失败步骤硬凑。\n"
        "6 不要为了凑步骤去点与用例无关的东西；快照里没有的入口不要硬猜。"
    )
    user = (
        f"【用例名称】{case.get('name')}\n"
        f"【用例总预期】{_dump(case.get('asserts') or [])}\n"
        f"【用例步骤】{_dump(steps)}\n"
        f"【已执行动作】{_dump(history) if history else '（尚未执行任何动作）'}\n"
        + (f"【上一个动作的报错】{last_error}\n" if last_error else "")
        + f"【第 {turn} 轮，最多 {MAX_TURNS_PER_CASE} 轮】\n"
        f"【当前页面快照】{_dump(_turn_snapshot(snapshot))}\n"
    )
    return [{"role": "system", "content": sys}, {"role": "user", "content": user}]


def _clean_turn(data):
    """校验模型给出的单个动作；返回 (动作字典, 结束标记)"""
    action = str(data.get("action") or "").strip().lower()
    thought = str(data.get("thought") or data.get("note") or "")[:200]
    if action in ("done", "finish", "complete", "success"):
        return None, {"kind": "done", "reason": thought}
    if action in ("fail", "blocked", "abort", "cannot"):
        return None, {"kind": "fail", "reason": thought or "模型判断当前页面无法完成该用例"}
    if action not in ALLOWED_ACTIONS:
        return None, {"kind": "invalid", "reason": f"无法识别的动作「{action}」"}

    spec = data.get("locator")
    if not isinstance(spec, dict):
        spec = {}
    spec = {k: spec.get(k) for k in _LOCATOR_KEYS
            if spec.get(k) is not None and str(spec.get(k)).strip() != ""}
    if action == "expect":
        # 断言文本常被模型放在顶层 text/expect/value 里，兜住归到 locator
        for key in ("text", "expect", "value"):
            if not spec.get("text") and str(data.get(key) or "").strip():
                spec["text"] = str(data[key]).strip()
                break
    if action != "expect" and not spec:
        return None, {"kind": "invalid", "reason": "动作缺少定位信息"}
    return {"action": action, "locator": spec, "value": data.get("value"),
            "note": thought}, None


def _message_to_turns(message):
    """
    把模型返回的 message 翻成本地动作列表

    模型可能一次调用多个工具（互不依赖的操作），也可能什么工具都没调
    （只回了一段文本）。返回 [(动作字典, 结束标记), ...]；解析不出的工具调用
    统一标成 invalid，交给上层按「无效输出」处理，不带病执行。
    """
    calls = message.get("tool_calls") or []
    if not isinstance(calls, list) or not calls:
        text = str(message.get("content") or "").strip()
        reason = f"模型没有调用工具，只回了文本：{text[:80]}" if text else "模型没有调用工具"
        return [(None, {"kind": "invalid", "reason": reason})]

    turns = []
    for call in calls[:_MAX_CALLS_PER_TURN]:
        fn = call.get("function") or {}
        name = str(fn.get("name") or "").strip()
        args = fn.get("arguments")
        if isinstance(args, str):
            args = extract_json_object(args)
        if not isinstance(args, dict):
            turns.append((None, {"kind": "invalid",
                                 "reason": f"工具「{name}」的参数不是有效 JSON"}))
            continue
        # 工具名即动作名，参数摊平后复用 _clean_turn 的校验，避免两套校验口径漂移
        data = {"action": name}
        data.update(args)
        turns.append(_clean_turn(data))
    return turns



def _build_verify_messages(case, snapshot, executed):
    sys = (
        "你是 Web UI 测试结论判定器。依据【操作后页面快照】和【各步骤执行结果】，"
        "对照【预期结果】给出结论。\n"
        "只输出严格 JSON："
        "{\"verdict\":\"passed|failed|blocked\",\"reason\":\"一句话中文结论\","
        "\"evidence\":[\"关键证据1\",\"证据2\"]}\n"
        "passed=预期确实满足；failed=页面行为与预期不符（包括该被拦截却没拦截、"
        "该截断却没截断）；blocked=前提无法构造或页面缺少完成用例所需的入口，"
        "导致无从验证。\n"
        "不要因为步骤执行没报错就判 passed，必须确认预期真实出现。\n"
        "不要因为页面没有对应功能就判 failed，那种情况判 blocked。\n"
        "只输出 JSON。"
    )
    user = (
        f"【预期结果】{_dump(case.get('asserts') or [])}\n"
        f"【用例步骤与预期】{_dump([{'t': s.get('text'), 'e': s.get('expect')} for s in (case.get('steps') or [])])}\n"
        f"【各步骤执行结果】{_dump(executed)}\n"
        f"【操作后页面快照】{_dump(snapshot)}\n"
    )
    return [{"role": "system", "content": sys}, {"role": "user", "content": user}]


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


def _ask_tools(messages, timeout, label, model_id=None):
    """
    带工具调模型，整体带看门狗超时；返回模型给出的 message

    看门狗只套在模型调用上（网络阻塞点）。浏览器侧的动作绝不能进线程池——
    Playwright 同步接口绑定创建它的线程，跨线程调用会直接崩。
    """
    with ThreadPoolExecutor(max_workers=1) as ex:
        fut = ex.submit(chat_with_tools, messages, _TURN_TOOLS, model_id, 0.2)
        try:
            message, truncated = fut.result(timeout=timeout)
        except FutureTimeout:
            raise PlanError(f"{label}超时（超过 {timeout} 秒未返回），请重试或换更快的模型")
    if truncated:
        raise PlanError(f"{label}失败：模型输出超过长度上限被截断，请减少步骤数量后重试")
    return message


def _describe_spec(spec):
    """把定位描述压成一行中文，供判定证据展示"""
    if not spec:
        return "（无定位信息）"
    parts = []
    for k, label in _LOCATOR_REPR.items():
        if spec.get(k):
            parts.append(f"{label}={str(spec[k])[:40]}")
    if spec.get("nth"):
        parts.append(f"第{spec['nth']}个")
    return "，".join(parts) or "（无定位信息）"


# ---------------------------------------------------------------- 单条用例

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


def run_web_case(page, case, base_url, model_id=None):
    """
    执行一条网页用例。

    Returns:
        tuple: (结果字典, 统计字典)
    """
    started = time.perf_counter()
    steps_result = []
    passed_cnt = failed_cnt = skipped_cnt = 0
    target = _normalize_target(case.get("target_url"), base_url)
    result = {
        "case_id": case.get("case_id", ""), "name": case.get("name", ""),
        "model": case.get("model", "未分类"), "source": case.get("source", ""),
        "db_id": case.get("db_id"),
        "mode": "web", "engine": "AI + Playwright",
        "passed": None, "summary": "", "duration_ms": 0, "steps": steps_result,
    }
    if not target:
        result["summary"] = "未填写目标页面地址，无法执行"
        return result, {"passed": 0, "failed": 0, "skipped": 1}

    try:
        page.goto(target, wait_until="domcontentloaded", timeout=20000)
        page.wait_for_timeout(800)
    except Exception as exc:
        logger.exception("网页用例打开页面失败: %s", case.get("name"))
        result["summary"] = f"页面打开失败：{_brief(exc, 150)}"
        steps_result.append({"step": 1, "text": f"打开页面 {target}", "action": "goto",
                             "passed": None, "assert_result": "", "error": result["summary"],
                             "duration_ms": 0})
        result["duration_ms"] = round((time.perf_counter() - started) * 1000)
        return result, {"passed": 0, "failed": 0, "skipped": 1}

    # 决策循环：每轮把当前页面交给模型，模型调用工具给出接下来要做的动作，
    # 本地按顺序执行；一旦某个动作失败就立刻停下来回看新页面，
    # 因为后续动作很可能依赖它，继续执行只会在错误的页面上瞎操作
    executed = []
    last_error = ""
    stop = None
    consecutive_bad = 0
    for turn in range(1, MAX_TURNS_PER_CASE + 1):
        item_started = time.perf_counter()
        try:
            snapshot = scan_page(page)
            message = _ask_tools(_build_turn_messages(case, snapshot, executed, turn, last_error),
                                 TURN_TIMEOUT, f"第 {turn} 轮操作决策", model_id)
        except PlanError as exc:
            # 决策调用超时/解析失败：已执行的动作是有价值的，继续走判定给出结论
            stop = {"kind": "stuck", "reason": f"第 {turn} 轮操作决策失败：{exc}"}
            steps_result.append({"step": turn, "text": "询问模型下一步操作", "action": "plan",
                                 "passed": None, "assert_result": "", "error": str(exc),
                                 "duration_ms": round((time.perf_counter() - item_started) * 1000)})
            break
        except AIServiceError as exc:
            # 额度不足等账号类问题，再调一次判定也是同样报错，直接停
            result["summary"] = f"操作决策失败：{exc.message}"
            steps_result.append({"step": turn, "text": "询问模型下一步操作", "action": "plan",
                                 "passed": None, "assert_result": "", "error": exc.message,
                                 "duration_ms": round((time.perf_counter() - item_started) * 1000)})
            result["duration_ms"] = round((time.perf_counter() - started) * 1000)
            stat = {"passed": 0, "failed": 1 if failed_cnt else 0,
                    "skipped": 0 if failed_cnt else 1}
            return result, stat
        except Exception as exc:
            logger.exception("网页用例决策轮次异常: %s", case.get("name"))
            stop = {"kind": "stuck", "reason": f"第 {turn} 轮操作决策异常：{_brief(exc, 150)}"}
            steps_result.append({"step": turn, "text": "询问模型下一步操作", "action": "plan",
                                 "passed": None, "assert_result": "", "error": stop["reason"],
                                 "duration_ms": round((time.perf_counter() - item_started) * 1000)})
            break

        for act, stop in _message_to_turns(message):
            if len(steps_result) >= MAX_STEPS_PER_CASE:
                stop = {"kind": "turns", "reason": f"累计操作达到 {MAX_STEPS_PER_CASE} 步上限仍未完成"}
                break
            if stop:
                if stop["kind"] == "invalid" and turn < MAX_TURNS_PER_CASE:
                    # 偶发一次给不出合法动作，下一轮带着报错再问一次，别整条用例就此中断
                    consecutive_bad += 1
                    last_error = f"上一次的输出无效：{stop['reason']}，请重新给出可执行的操作"
                    if consecutive_bad >= MAX_CONSECUTIVE_FAILS:
                        stop = {"kind": "stuck",
                                "reason": f"连续 {consecutive_bad} 次没能给出有效操作，已停止"}
                    break
                break

            idx = len(steps_result) + 1
            err = _do_action(page, act["action"], act["locator"], act["value"])
            desc = act["note"] or f"{act['action']} {_describe_spec(act['locator'])}"
            if err is None:
                passed_cnt += 1
                consecutive_bad = 0
                last_error = ""
                executed.append({"passed": True, "step": idx, "action": act["action"],
                                 "target": _describe_spec(act["locator"]),
                                 "value": str(act.get("value") or "")[:80],
                                 "thought": act["note"]})
                steps_result.append({
                    "step": idx, "text": desc, "action": act["action"], "passed": True,
                    "assert_result": "", "error": "",
                    "duration_ms": round((time.perf_counter() - item_started) * 1000),
                })
            elif err == _NO_WAY_VERIFY:
                # 断言本身没法定（没文本也没元素），属无从验证，不该算用例失败
                skipped_cnt += 1
                consecutive_bad = 0
                last_error = "上一条断言既没有文本也没有可定位元素，无从验证"
                executed.append({"passed": None, "step": idx, "action": act["action"],
                                 "target": _describe_spec(act["locator"]),
                                 "value": str(act.get("value") or "")[:80],
                                 "thought": act["note"], "note": "该断言无从验证"})
                steps_result.append({
                    "step": idx, "text": desc, "action": act["action"], "passed": None,
                    "assert_result": "该断言无从验证（既无文本也无元素可查）", "error": "",
                    "duration_ms": round((time.perf_counter() - item_started) * 1000),
                })
            else:
                failed_cnt += 1
                consecutive_bad += 1
                last_error = err
                executed.append({"passed": False, "step": idx, "action": act["action"],
                                 "target": _describe_spec(act["locator"]),
                                 "value": str(act.get("value") or "")[:80],
                                 "thought": act["note"], "error": err})
                steps_result.append({
                    "step": idx, "text": desc, "action": act["action"], "passed": False,
                    "assert_result": "", "error": err,
                    "duration_ms": round((time.perf_counter() - item_started) * 1000),
                })
                # 这一步没成，后面那些动作可能是建立在它上面的，先停下来让模型看新页面
                break

            # 连着几步都推不动就别再让模型试了，一次决策一次调用，别把额度耗在死路上
            if consecutive_bad >= MAX_CONSECUTIVE_FAILS:
                stop = {"kind": "stuck", "reason": f"连续 {consecutive_bad} 步没能推进，已停止"}
                break

        # 动作失败是从内层直接 break 出来的，没走到上面那处停手判定，
        # 这里补一次，否则连续失败会被当成"正常结束"，结论里看不出用例其实没跑完
        if consecutive_bad >= MAX_CONSECUTIVE_FAILS and not (stop and stop["kind"] == "stuck"):
            stop = {"kind": "stuck", "reason": f"连续 {consecutive_bad} 步没能推进，已停止"}
        if stop and (stop["kind"] != "invalid" or consecutive_bad >= MAX_CONSECUTIVE_FAILS
                     or len(steps_result) >= MAX_STEPS_PER_CASE):
            break
        if consecutive_bad >= MAX_CONSECUTIVE_FAILS:
            break
    else:
        stop = {"kind": "turns", "reason": f"达到 {MAX_TURNS_PER_CASE} 轮上限仍未完成"}

    if stop and stop["kind"] == "fail":
        result["summary"] = f"无法自动执行：{stop['reason'] or '当前页面无法完成该用例'}"
        result["duration_ms"] = round((time.perf_counter() - started) * 1000)
        stat = {"passed": 0, "failed": 1 if failed_cnt else 0,
                "skipped": 0 if failed_cnt else 1}
        return result, stat

    # 中断原因（卡住/超轮次）要带进判定，否则结论里看不出用例是没跑完而不是页面有问题
    interrupt = "" if stop is None or stop["kind"] == "done" else stop["reason"]

    # 判定
    verdict = None
    summary = "操作已执行，但未得到明确结论"
    try:
        after = scan_page(page)
        raw = _ask_json(_build_verify_messages(case, after, executed), VERIFY_TIMEOUT,
                        "执行结果判定", model_id)
        v = _VERDICT_MAP.get(str(raw.get("verdict") or "").strip().lower())
        reason = str(raw.get("reason") or "").strip()[:200]
        evid = raw.get("evidence")
        if isinstance(evid, list) and evid:
            ev_text = "；".join(str(x)[:80] for x in evid[:3])
            if steps_result:
                steps_result[-1]["assert_result"] = (
                    str(steps_result[-1].get("assert_result") or "") + " | " + ev_text)[:400]
        if v is True:
            verdict, summary = True, reason or "预期结果已满足"
        elif v is False:
            verdict, summary = False, reason or "页面行为与预期不符"
        else:
            verdict, summary = None, reason or "无法构造该场景，无从验证"
    except PlanError as exc:
        summary = f"操作已执行，但结论判定失败：{exc}"
    except AIServiceError as exc:
        summary = f"操作已执行，但结论判定失败：{exc.message}"
    except Exception:
        logger.exception("网页用例判定阶段失败: %s", case.get("name"))
        summary = "操作已执行，但结论判定出现异常"

    # 模型判定时，用本地执行结果兜住"部分步骤失败"，避免整体通过却藏着报错
    if verdict is True and failed_cnt:
        verdict, summary = False, f"结论判定为通过，但有 {failed_cnt} 步操作失败：{summary}"
    elif verdict is False and failed_cnt:
        summary = f"{failed_cnt} 步操作失败；{summary}"
    elif verdict is None and failed_cnt:
        verdict, summary = False, f"{failed_cnt} 步操作失败：{summary}"

    if interrupt:
        # 没跑完就中断的用例，不能让它显示成"通过"，操作没走完结论也无从谈起
        if verdict is True:
            verdict = False
        summary = f"{summary}（用例未执行完：{interrupt}）"[:400]

    result["passed"] = verdict
    result["summary"] = summary
    result["duration_ms"] = round((time.perf_counter() - started) * 1000)
    stat = {"passed": 1 if verdict is True else 0,
            "failed": 1 if verdict is False else 0,
            "skipped": 1 if verdict is None else 0}
    return result, stat


MAX_WEB_CASES = 20            # 单次批量执行的网页用例上限
WEB_TOTAL_BUDGET = 600        # 整批用例的时间预算（秒），超出的标为未执行


def _skipped_result(case, reason):
    """未真正执行的用例占位结果，保证前端每条用例都有行可渲染"""
    return {
        "case_id": case.get("case_id", ""), "name": case.get("name", ""),
        "model": case.get("model", "未分类"), "source": case.get("source", ""),
        "db_id": case.get("db_id"),
        "mode": "web", "engine": "AI + Playwright",
        "passed": None, "summary": reason, "duration_ms": 0,
        "steps": [{"step": 1, "text": "未执行", "action": "-", "passed": None,
                   "assert_result": "", "error": reason, "duration_ms": 0}],
    }


def _launch_browser(pw):
    """启动 Chromium，把内核缺失等环境问题翻译成人话"""
    try:
        return pw.chromium.launch(headless=True)
    except Exception as exc:
        message = str(exc)
        logger.exception("Chromium 启动失败")
        if "Executable doesn't exist" in message or "playwright install" in message:
            raise PlanError("浏览器内核未安装完成，请在项目目录执行 "
                            "python -m playwright install chromium 后重试")
        raise PlanError(f"浏览器启动失败：{_brief(exc, 150)}")


def run_web_cases(cases, base_url, model_id=None, target_url="", total_budget=WEB_TOTAL_BUDGET):
    """
    批量执行网页用例：全程只启一次浏览器，逐条串行（同浏览器并行会互相干扰）。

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
    if len(cases) > MAX_WEB_CASES:
        note = f"网页自动化单次最多执行 {MAX_WEB_CASES} 条，已按顺序取前 {MAX_WEB_CASES} 条"
        cases = cases[:MAX_WEB_CASES]
    stat = {"total": len(cases), "passed": 0, "failed": 0, "skipped": 0, "duration_ms": 0}

    if not cases:
        return results, stat, note or "没有需要执行的用例"

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        note = "未安装 Playwright，无法执行网页自动化（pip install playwright）"
        for case in cases:
            results.append(_skipped_result(case, note))
            stat["skipped"] += 1
        stat["duration_ms"] = round((time.perf_counter() - started) * 1000)
        return results, stat, note

    default_target = _normalize_target(target_url, base_url)
    try:
        with sync_playwright() as pw:
            browser = _launch_browser(pw)
            try:
                context = browser.new_context(viewport={"width": 1440, "height": 900})
                page = context.new_page()
                try:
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
                                page, case, base_url, model_id=model_id)
                        except Exception as exc:
                            logger.exception("网页用例执行异常: %s", case.get("name"))
                            one_result = _skipped_result(
                                case, f"执行异常：{_brief(exc, 150)}")
                            one_stat = {"passed": 0, "failed": 0, "skipped": 1}
                        results.append(one_result)
                        for key in ("passed", "failed", "skipped"):
                            stat[key] += one_stat.get(key, 0)
                        # 每条用例独立页面，避免上一条的表单状态污染下一条
                        try:
                            page.close()
                        except Exception:
                            pass
                        page = context.new_page()
                finally:
                    try:
                        context.close()
                    except Exception:
                        pass
            finally:
                try:
                    browser.close()
                except Exception:
                    pass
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
