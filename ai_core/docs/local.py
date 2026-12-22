"""本地上传文档解析（前端选好文件后由后端解析成文本，不落盘存储）。

各平台的「本地需求文档 / 本地 PRD 文档」上传都走这里，只解析正文，不保存文件。
"""

import io
import logging
import re
import zipfile
import zlib
from html import unescape as _unescape_xml

from django.http import JsonResponse

from ..config import (
    LOCAL_DOC_EXTENSIONS,
    MAX_DOC_CHARS_PER_URL,
    MAX_LOCAL_DOC_BYTES,
    MAX_LOCAL_DOC_FILES,
)
from .text import html_to_text

logger = logging.getLogger(__name__)


def _decode_text_bytes(raw):
    """按常见编码尝试解码文本文件"""
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "gbk", "big5", "latin-1"):
        try:
            return raw.decode(encoding)
        except Exception:
            continue
    return raw.decode("utf-8", errors="ignore")


def _parse_docx_bytes(raw):
    """解析 docx：取 word/document.xml，按段落与表格切分，兼容 inlineStr 单元格"""
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        xml = zf.read("word/document.xml").decode("utf-8", errors="ignore")

    lines = []
    # 表格行优先按制表符拼成一行的可读文本
    for row in re.findall(r"<w:tr[ >].*?</w:tr>", xml, re.S):
        cells = []
        for cell in re.findall(r"<w:tc[ >].*?</w:tc>", row, re.S):
            cells.append("".join(re.findall(r"<w:t[^>]*>(.*?)</w:t>", cell, re.S)))
        if any(c.strip() for c in cells):
            lines.append(" | ".join(c for c in cells if c.strip()))

    for para in re.findall(r"<w:p[ >].*?</w:p>", xml, re.S):
        text = "".join(re.findall(r"<w:t[^>]*>(.*?)</w:t>", para, re.S))
        if text.strip():
            lines.append(_unescape_xml(text))

    return html_to_text("\n".join(lines))


def _parse_xlsx_bytes(raw):
    """解析 xlsx/xlsm：用 openpyxl 读取所有工作表的单元格文本"""
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    lines = []
    try:
        for ws in wb.worksheets:
            lines.append(f"【工作表：{ws.title}】")
            for row in ws.iter_rows(values_only=True):
                cells = [str(v).strip() for v in row if v is not None and str(v).strip()]
                if cells:
                    lines.append(" | ".join(cells))
    finally:
        wb.close()
    return "\n".join(lines)


def _parse_pdf_bytes(raw):
    """
    PDF 文本提取：环境无 PDF 库，这里用标准库尽力解析 FlateDecode 流里的文字操作符。
    仅对未做字体子集化压缩的简单 PDF 有效，扫描件与复杂排版会解析失败。
    """
    texts = []
    for stream in re.findall(rb"stream\r?\n(.*?)\r?\nendstream", raw, re.S):
        try:
            data = zlib.decompress(stream)
        except Exception:
            data = stream
        for chunk in re.findall(rb"\((?:\\.|[^\\()])*\)", data):
            try:
                s = chunk[1:-1].replace(b"\\(", b"(").replace(b"\\)", b")").replace(b"\\\\", b"\\")
                s = re.sub(rb"\\[0-9]{1,3}", b"", s)
                decoded = s.decode("utf-8", errors="ignore")
            except Exception:
                continue
            if decoded.strip():
                texts.append(decoded)
        for chunk in re.findall(rb"<([0-9A-Fa-f\s]+)>", data):
            hex_str = re.sub(rb"\s", b"", chunk)
            if len(hex_str) < 8 or len(hex_str) % 2:
                continue
            try:
                decoded = bytes.fromhex(hex_str.decode("ascii")).decode("utf-8", errors="ignore")
            except Exception:
                continue
            if decoded.strip():
                texts.append(decoded)

    return html_to_text(" ".join(texts))


def parse_local_document(name, raw):
    """
    解析单个本地文档为纯文本

    Args:
        name (str): 文件名，用于识别扩展名
        raw (bytes): 文件原始字节

    Returns:
        tuple: (正文文本, 失败原因)，成功时失败原因为空字符串
    """
    ext = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""

    if ext not in LOCAL_DOC_EXTENSIONS:
        return "", "暂不支持该格式，请改用 txt、md、docx、xlsx 或 pdf"

    if not raw:
        return "", "文件内容为空"

    try:
        if ext == ".docx":
            content = _parse_docx_bytes(raw)
        elif ext in (".xlsx", ".xlsm"):
            content = _parse_xlsx_bytes(raw)
        elif ext == ".pdf":
            content = _parse_pdf_bytes(raw)
            if not content:
                return "", "该 PDF 无法提取文字（可能是扫描件），请先转成文字版或粘贴需求描述"
        else:
            content = html_to_text(_decode_text_bytes(raw)) if ext in (".html", ".htm") \
                else _decode_text_bytes(raw)
    except zipfile.BadZipFile:
        return "", "文件已损坏或不是有效的 Office 文档"
    except Exception as e:
        logger.warning(f"本地文档解析失败: {name}, 原因: {str(e)}")
        return "", f"解析失败: {str(e)}"

    content = (content or "").strip()
    if not content:
        return "", "未解析到文本内容"

    return content, ""


def _parse_uploaded_files(request):
    """
    解析前端选择的本地文件，返回正文文本供前端随生成请求提交
    """
    if request.method != "POST":
        return JsonResponse({"status": "failed", "message": "仅支持 POST 请求"}, status=405)

    files = request.FILES.getlist("files")
    if not files:
        return JsonResponse({"status": "failed", "message": "未选择文件"}, status=400)
    if len(files) > MAX_LOCAL_DOC_FILES:
        return JsonResponse({
            "status": "failed",
            "message": f"一次最多解析 {MAX_LOCAL_DOC_FILES} 个文件"
        }, status=400)

    parsed, failed, seen = [], [], set()
    for index, f in enumerate(files, start=1):
        name = (getattr(f, "name", "") or f"文件 {index}").strip()
        if name in seen:
            failed.append(f"{name}：重复选择，已跳过")
            continue
        if f.size and f.size > MAX_LOCAL_DOC_BYTES:
            failed.append(f"{name}：超过 {MAX_LOCAL_DOC_BYTES // 1024 // 1024}MB 大小限制")
            continue

        raw = f.read()
        if isinstance(raw, str):
            raw = raw.encode("utf-8", errors="ignore")

        content, reason = parse_local_document(name, raw)
        if reason:
            failed.append(f"{name}：{reason}")
            continue

        if len(content) > MAX_DOC_CHARS_PER_URL:
            content = content[:MAX_DOC_CHARS_PER_URL] + "\n[内容过长，已截断]"

        seen.add(name)
        parsed.append({"name": name, "chars": len(content), "content": content})
        logger.info(f"本地文件解析成功: {name}，正文 {len(content)} 字符")

    if not parsed and failed:
        return JsonResponse({
            "status": "failed",
            "message": "文件均解析失败：" + "；".join(failed)
        }, status=400)

    return JsonResponse({"status": "success", "data": parsed, "failed": failed})


def as_local_doc_list(value):
    """
    归一化前端传入的本地文件解析结果：[{name, content}]

    用例平台与接口平台共用，过滤掉无内容或重名的条目。
    """
    items = []
    seen = set()
    for item in value or []:
        if not isinstance(item, dict):
            continue
        content = (item.get('content') or '').strip()
        name = (str(item.get('name') or '') or '本地文件').strip()
        if not content or name in seen:
            continue
        seen.add(name)
        items.append({'name': name, 'content': content})
    return items


def parse_local_documents(request):
    """
    解析前端选择的本地需求文档，返回正文文本供前端随生成请求提交

    请求方法: POST (multipart/form-data, 字段名 files，可多个)

    Returns:
        JsonResponse: {status, data: [{name, chars, content}], failed: [说明]}
    """
    return _parse_uploaded_files(request)
