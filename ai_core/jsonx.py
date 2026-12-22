"""模型输出 JSON 的容错解析。

模型常被长度上限切断输出，或习惯在 JSON 外面包一层代码块标记、前后加废话。
这里集中三件事：整体解析、被截断时逐个挽回完整对象、从自由文本里抠出单个对象。
"""

import json
import logging

logger = logging.getLogger(__name__)


def extract_complete_json_objects(text):
    """
    从可能被截断的文本中逐个抠出「完整且可解析」的 JSON 对象

    模型输出被长度上限切断时，尾部对象残缺但前面的对象是完整的。
    这里按括号深度 + 字符串/转义状态扫描，把每个闭合到深度 0 的对象单独解析，
    跳过解析不了的片段，从而挽回已完成的那部分结果。

    Args:
        text (str): 待解析文本

    Returns:
        list: 成功解析出的对象列表，按出现顺序
    """
    objects = []
    depth = 0
    start = -1
    in_string = False
    escaped = False

    for i, ch in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue

        if ch == '"':
            in_string = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start != -1:
                    try:
                        objects.append(json.loads(text[start:i + 1]))
                    except Exception:
                        pass
                    start = -1

    return objects


def strip_code_fence(text):
    """剥掉模型输出外层的 ```json / ``` 代码块标记"""
    text = (text or "").strip()
    if text.startswith("```json"):
        text = text[7:]
    elif text.startswith("```"):
        text = text[3:]
    if text.endswith("```"):
        text = text[:-3]
    return text.strip()


def load_json_lenient(response_text, list_key):
    """
    宽容解析模型返回的 JSON

    先按标准方式解析；失败时剥掉代码块标记、定位到首个 JSON 起点再试；
    仍失败则按「数组里的完整对象」逐个挽回，尽量保住被截断前已生成的内容。

    Args:
        response_text (str): 模型返回的原始文本
        list_key (str): 期望的数组字段名，用例平台为 test_cases，接口用例为 cases

    Returns:
        tuple: (对象列表, 是否发生过截断挽回)

    Raises:
        ValueError: 一个对象都挽回不了时抛出
    """
    text = strip_code_fence(response_text)

    # 1) 标准解析
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict) and isinstance(parsed.get(list_key), list):
            return parsed[list_key], False
        if isinstance(parsed, list):
            return parsed, False
    except Exception:
        pass

    # 2) 定位到目标数组后逐个挽回完整对象
    logger.warning(f"JSON 直接解析失败，尝试挽回被截断的内容（字段 {list_key}）")
    anchor = text.find(f'"{list_key}"')
    scope = text[anchor:] if anchor != -1 else text
    array_start = scope.find("[")
    body = scope[array_start:] if array_start != -1 else scope

    objects = extract_complete_json_objects(body)
    if objects:
        logger.warning(f"截断挽回成功：保留 {len(objects)} 条完整数据")
        return objects, True

    raise ValueError("AI 返回的内容不完整或格式不正确，请重试或减少一次提交的需求/PR 数量")


def extract_json_object(text):
    """
    从模型输出里抠出单个 JSON 对象，兼容带代码块标记或前后有废话的情况

    Returns:
        dict | None: 解析不到时返回 None，由调用方决定怎么提示用户
    """
    if not text:
        return None
    cleaned = strip_code_fence(str(text))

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
