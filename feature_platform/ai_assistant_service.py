"""业务后台 AI 助手：自然语言 → 变更清单（表 / Redis 字段）。

链路：用户说一句话 → 调模型识别要改哪些表的哪些字段、哪些 Redis 键 →
返回结构化变更清单给前端确认 → 用户确认后只回一条“已修改”提示。

⚠️ 本模块只做“识别”和“回执”，不会真的写数据库、也不会真的操作 Redis，
识别结果里的 SQL / Redis 命令均为模拟展示文本。
"""

import json
import logging

import requests

from case_platform.ai_service import (
    AI_MODEL_CONFIG,
    AI_REQUEST_READ_TIMEOUT,
    DEFAULT_MODEL_ID,
    AIServiceError,
    _describe_ai_error,
)

logger = logging.getLogger(__name__)


# ==================== 可操作范围（数据字典） ====================
# 模型只能在这个清单里挑表和字段，避免它凭空发明不存在的表。
DATA_DICT = {
    "mysql_tables": [
        {
            "table": "demo_biz_demo_user",
            "desc": "演示业务用户主表",
            "fields": [
                {"name": "id", "desc": "用户UID/主键", "type": "int"},
                {"name": "username", "desc": "用户名", "type": "varchar"},
                {"name": "nickname", "desc": "昵称", "type": "varchar"},
                {"name": "phone", "desc": "手机号", "type": "varchar"},
                {"name": "email", "desc": "邮箱", "type": "varchar"},
                {"name": "role", "desc": "角色，取值 user/admin", "type": "varchar"},
                {"name": "status", "desc": "账号状态，取值 active(正常)/banned(封禁)", "type": "varchar"},
                {"name": "login_count", "desc": "累计登录次数", "type": "int"},
            ],
        },
        {
            "table": "demo_biz_wallet",
            "desc": "用户钱包，余额与冻结金额",
            "fields": [
                {"name": "user_id", "desc": "所属用户UID", "type": "int"},
                {"name": "balance", "desc": "可用余额", "type": "decimal"},
                {"name": "frozen", "desc": "冻结金额", "type": "decimal"},
            ],
        },
        {
            "table": "demo_biz_order",
            "desc": "订单表",
            "fields": [
                {"name": "order_no", "desc": "订单号", "type": "varchar"},
                {"name": "user_id", "desc": "下单用户UID", "type": "int"},
                {"name": "quantity", "desc": "数量", "type": "int"},
                {"name": "total_amount", "desc": "订单总额", "type": "decimal"},
                {"name": "status", "desc": "订单状态，取值 pending/paid/shipped/done/canceled", "type": "varchar"},
                {"name": "remark", "desc": "备注", "type": "varchar"},
            ],
        },
        {
            "table": "demo_biz_payment",
            "desc": "支付流水表",
            "fields": [
                {"name": "pay_no", "desc": "支付单号", "type": "varchar"},
                {"name": "user_id", "desc": "用户UID", "type": "int"},
                {"name": "amount", "desc": "支付金额", "type": "decimal"},
                {"name": "status", "desc": "支付状态，取值 success/failed/refunded", "type": "varchar"},
                {"name": "channel", "desc": "支付渠道，如 balance/alipay", "type": "varchar"},
            ],
        },
        {
            "table": "demo_biz_withdraw",
            "desc": "提现申请单",
            "fields": [
                {"name": "withdraw_no", "desc": "提现单号", "type": "varchar"},
                {"name": "user_id", "desc": "用户UID", "type": "int"},
                {"name": "amount", "desc": "提现金额", "type": "decimal"},
                {"name": "fee", "desc": "手续费", "type": "decimal"},
                {"name": "actual_amount", "desc": "实际到账金额", "type": "decimal"},
                {"name": "status", "desc": "提现状态，取值 pending/approved/rejected/done", "type": "varchar"},
                {"name": "reject_reason", "desc": "驳回原因", "type": "varchar"},
            ],
        },
        {
            "table": "demo_biz_product",
            "desc": "商品表",
            "fields": [
                {"name": "id", "desc": "商品ID", "type": "int"},
                {"name": "name", "desc": "商品名", "type": "varchar"},
                {"name": "price", "desc": "单价", "type": "decimal"},
                {"name": "stock", "desc": "库存", "type": "int"},
                {"name": "sales", "desc": "销量", "type": "int"},
                {"name": "status", "desc": "上下架，取值 on/off", "type": "varchar"},
            ],
        },
    ],
    "redis_keys": [
        {"key": "user_level:{uid}", "field": "level", "desc": "用户VIP等级，1~6"},
        {"key": "user_points:{uid}", "field": "points", "desc": "用户积分余额"},
        {"key": "user_status:{uid}", "field": "status", "desc": "用户状态缓存，active/banned"},
        {"key": "user_info:{uid}", "field": "nickname/phone/email", "desc": "用户资料缓存"},
        {"key": "login_token:{token}", "field": "user_id/expire", "desc": "登录令牌缓存"},
        {"key": "wallet_balance:{uid}", "field": "balance", "desc": "钱包余额缓存"},
        {"key": "product_stock:{pid}", "field": "stock", "desc": "商品库存缓存"},
    ],
}

# 枚举字段的合法取值，用于给用户多一句提醒
VALUE_HINT = {
    "demo_biz_demo_user.status": ["active", "banned"],
    "demo_biz_demo_user.role": ["user", "admin"],
    "demo_biz_order.status": ["pending", "paid", "shipped", "done", "canceled"],
    "demo_biz_payment.status": ["success", "failed", "refunded"],
    "demo_biz_withdraw.status": ["pending", "approved", "rejected", "done"],
    "demo_biz_product.status": ["on", "off"],
}

SYSTEM_PROMPT_TEMPLATE = """你是测试平台「业务功能后台」的操作意图识别助手。

用户会用自然语言描述他想对业务数据做的改动，你的任务是识别出需要修改的 MySQL 表和 Redis 字段，
并给出对应的模拟命令。**你只做识别，不执行任何修改。**

只能使用下面数据字典里存在的表和字段，字典里没有的就不要编造；确实无法匹配时返回空的 changes。

数据字典：
{data_dict}

请严格按下面的 JSON 格式输出，不要输出任何额外文字、解释或代码块标记：
{{
  "summary": "一句话概括用户想做什么",
  "changes": [
    {{
      "target_type": "mysql 或 redis",
      "table": "MySQL 表名；redis 类型时留空字符串",
      "redis_key": "Redis 键，形如 user_points:1001；mysql 类型时留空字符串",
      "field": "字段名或 Redis 字段名",
      "new_value": "要改成的新值，字符串形式",
      "operator": "set(直接赋值) 或 incr(在现值上增加) 或 decr(在现值上减少)",
      "condition": "生效条件，如 uid = 1001",
      "mock_sql": "模拟 SQL 语句；redis 类型时留空字符串",
      "mock_redis_cmd": "模拟 Redis 命令，如 HSET user_points:1001 points 500；mysql 类型时留空字符串",
      "reason": "为什么需要这一处改动"
    }}
  ],
  "risk_note": "风险提示，没有则留空字符串",
  "clarify_question": "如果用户描述含糊或缺关键信息（比如没给 UID、没给金额），在这里用一句话追问；信息齐全则留空字符串"
}}

注意：
1. 一处意图可能同时需要改 MySQL 和 Redis（保持两边一致），要一起列出来。
2. 用户说“加 500 积分”用 operator=incr；说“改成 500”用 operator=set。
3. 用户没提到的值不要自己编，宁可写 clarify_question 追问。"""


def _get_model_config(model_id):
    """取模型配置，未指定或无效时回落到默认模型"""
    cfg = AI_MODEL_CONFIG.get(model_id) or AI_MODEL_CONFIG.get(DEFAULT_MODEL_ID)
    if not cfg:
        raise AIServiceError("模型服务未配置，请联系管理员检查配置", 502)
    return cfg


def _call_chat_api(cfg, messages):
    """调用模型对话接口返回文本；报错统一翻译成中文提示"""
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {cfg['api_key']}",
    }
    payload = {
        "model": cfg["model"],
        "messages": messages,
        "temperature": 0.3,
        "max_tokens": 2500,
    }
    try:
        response = requests.post(
            cfg["api_url"],
            json=payload,
            headers=headers,
            timeout=(10, AI_REQUEST_READ_TIMEOUT),
        )
        if response.status_code != 200:
            raw_error = (response.text or "")[:500]
            hint, http_status = _describe_ai_error(response.status_code, raw_error)
            logger.error(
                f"AI 助手识别返回异常 HTTP {response.status_code}，模型={cfg['model']}，"
                f"原始报错={raw_error}，前端提示={hint}"
            )
            raise AIServiceError(hint, http_status)

        return response.json()["choices"][0]["message"]["content"]

    except AIServiceError:
        raise
    except requests.exceptions.Timeout:
        logger.warning(f"AI 助手识别超时（读超时 {AI_REQUEST_READ_TIMEOUT}s），模型={cfg['model']}")
        raise AIServiceError(f"模型服务响应超时（超过 {AI_REQUEST_READ_TIMEOUT} 秒未返回），请稍后重试", 504)
    except requests.exceptions.RequestException as e:
        logger.warning(f"AI 助手识别网络请求失败: {type(e).__name__}: {str(e)[:200]}")
        raise AIServiceError("无法连接模型服务，请检查网络后重试", 502)
    except (KeyError, ValueError) as e:
        logger.error(f"AI 助手识别解析响应失败: {str(e)}", exc_info=True)
        raise AIServiceError("模型服务返回内容异常，请重试或更换模型", 502)


def _extract_json(text):
    """从模型输出里抠出 JSON 对象，兼容带代码块标记或前后有废话的情况"""
    if not text:
        return None
    cleaned = str(text).strip()
    for fence in ("```json", "```"):
        if cleaned.startswith(fence):
            cleaned = cleaned[len(fence):].strip()
    if cleaned.endswith("```"):
        cleaned = cleaned[:-3].strip()

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # 退化处理：截取第一个 { 到最后一个 }
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start >= 0 and end > start:
        try:
            return json.loads(cleaned[start:end + 1])
        except json.JSONDecodeError:
            return None
    return None


def _known_fields():
    """{(表名, 字段名)} 集合，用于把模型幻觉出来的字段挑出来"""
    pairs = set()
    for t in DATA_DICT["mysql_tables"]:
        for f in t["fields"]:
            pairs.add((t["table"], f["name"]))
    return pairs


def _decorate(changes):
    """给每条变更补充：表说明、枚举合法值提醒、字典外字段标记"""
    known = _known_fields()
    table_desc = {t["table"]: t["desc"] for t in DATA_DICT["mysql_tables"]}

    for ch in changes:
        table = (ch.get("table") or "").strip()
        field = (ch.get("field") or "").strip()
        ch["table_desc"] = table_desc.get(table, "")
        ch["out_of_dict"] = bool(table and field and (table, field) not in known)

        hint = VALUE_HINT.get(f"{table}.{field}")
        ch["allowed_values"] = hint or []
        nv = str(ch.get("new_value", "")).strip()
        ch["value_suspect"] = bool(hint) and bool(nv) and nv not in hint

        op = ch.get("operator") or "set"
        ch["operator_text"] = {"set": "改为", "incr": "增加", "decr": "减少"}.get(op, "改为")
    return changes


def parse_change_request(message, model_id=None):
    """识别用户诉求，返回结构化变更清单（不执行任何修改）"""
    if not (message or "").strip():
        return {"success": False, "message": "请先描述你想修改什么"}

    try:
        cfg = _get_model_config(model_id)
        system_prompt = SYSTEM_PROMPT_TEMPLATE.format(
            data_dict=json.dumps(DATA_DICT, ensure_ascii=False)
        )
        raw = _call_chat_api(cfg, [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": message.strip()[:2000]},
        ])

        parsed = _extract_json(raw)
        if not isinstance(parsed, dict):
            logger.warning(f"AI 助手输出无法解析为 JSON，原始输出前 300 字：{str(raw)[:300]}")
            return {"success": False,
                    "message": "没能理解这段描述，请换个说法再试（例如：把 UID 1001 的余额改成 8888）"}

        changes = parsed.get("changes")
        if not isinstance(changes, list):
            changes = []
        changes = [c for c in changes if isinstance(c, dict)]

        return {
            "success": True,
            "message": "识别完成",
            "data": {
                "summary": (parsed.get("summary") or "").strip(),
                "changes": _decorate(changes),
                "risk_note": (parsed.get("risk_note") or "").strip(),
                "clarify_question": (parsed.get("clarify_question") or "").strip(),
                "model": cfg.get("label", ""),
                "mock": True,
            },
        }

    except AIServiceError as e:
        return {"success": False, "message": str(e), "ai_error_status": e.http_status}
    except Exception as e:
        logger.error(f"AI 助手识别失败: {str(e)}", exc_info=True)
        return {"success": False, "message": f"识别失败：{str(e)[:200]}"}


def build_confirm_receipt(changes):
    """
    用户确认后的回执。

    ⚠️ 这里刻意不做任何数据库写入和 Redis 操作，只把清单回显一遍，
    用于演示“识别 → 确认 → 回执”的交互闭环。
    """
    rows = []
    for ch in changes or []:
        if not isinstance(ch, dict):
            continue
        target = ch.get("table") or ch.get("redis_key") or "未指定对象"
        rows.append({
            "target": target,
            "field": ch.get("field") or "",
            "cmd": ch.get("mock_sql") or ch.get("mock_redis_cmd") or "",
        })

    return {
        "success": True,
        "mock": True,
        "executed": False,
        "affected": len(rows),
        "rows": rows,
        "message": (f"已提交 {len(rows)} 处修改（演示环境为模拟执行，未真实改动数据库与 Redis）"
                    if rows else "没有需要提交的修改"),
    }
