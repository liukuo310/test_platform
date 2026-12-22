"""在线文档抓取与 PR 变更读取（含 SSRF 防护）。

只负责把外部地址变成可读文本，不关心模型与业务。
所有出网请求统一走 _safe_get，重定向目标同样要通过内网地址校验。
"""

import ipaddress
import logging
import re
import socket
from urllib.parse import urlparse, urljoin

import requests

from ..config import (
    MAX_DIFF_CHARS_PER_PR,
    MAX_DOC_CHARS_PER_URL,
    MAX_FILES_PER_PR,
)
from .text import html_to_text

logger = logging.getLogger(__name__)


def _reject_private_host(url):
    """
    SSRF 防护：解析域名后拒绝指向内网 / 本机 / 保留网段的地址

    Returns:
        str: 拒绝原因，允许访问时返回空字符串
    """
    try:
        parsed = urlparse(url)
    except Exception:
        return "地址格式不正确"

    if parsed.scheme not in ("http", "https"):
        return "仅支持 http/https 地址"

    host = parsed.hostname
    if not host:
        return "地址缺少域名"

    try:
        addr_infos = socket.getaddrinfo(host, None)
    except Exception:
        return ""  # 解析失败交给后续请求环节报错

    for info in addr_infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except Exception:
            continue
        if not ip.is_global:
            return "不允许访问内网或本机地址"

    return ""


def _safe_get(url, params=None, accept=None):
    """
    带 SSRF 校验的 GET 请求，重定向目标同样要通过校验
    """
    headers = {"User-Agent": "Mozilla/5.0 (compatible; TestCaseBot/1.0)"}
    if accept:
        headers["Accept"] = accept

    current = url
    for _ in range(6):
        reason = _reject_private_host(current)
        if reason:
            raise ValueError(reason)
        response = requests.get(
            current,
            params=params,
            timeout=15,
            headers=headers,
            allow_redirects=False,
        )
        response.raise_for_status()
        if response.is_redirect and response.headers.get("Location"):
            current = urljoin(current, response.headers["Location"])
            params = None
            continue
        return response
    raise ValueError("重定向次数过多")


# 鉴权站点的域名前缀：最终落在这类域名上，说明文档没开放匿名访问
_AUTH_HOST_PREFIXES = ("accounts.", "passport.", "login.", "sso.", "auth.", "signin.")
# 鉴权路径首段：飞书 /login、钉钉 /signin、Confluence /login.action 等
_AUTH_PATH_FIRST = ("login", "login.action", "signin", "sign-in", "sign_in",
                    "oauth", "authorize", "sso", "cas")


def _looks_like_login_page(final_url, html):
    """
    判断最终落地地址是否被重定向到了登录 / 鉴权页

    飞书、钉钉、Confluence 等文档在未开放分享权限时，会跳转到自己的登录页，
    抓到的是登录框而不是正文，直接喂给模型只会生成一堆无意义的用例。

    只按「域名前缀 + 路径首段」判断，不扫正文关键词，
    避免把 /login-guide 这种正常文档地址、或正文讲登录功能的文档误判成登录页。

    Args:
        final_url (str): 跟随完重定向后的最终地址
        html (str): 最终页面内容，仅保留入参便于后续扩展，不参与判断

    Returns:
        bool: True 表示被跳到了登录页，抓不到正文
    """
    try:
        parsed = urlparse(final_url or "")
    except Exception:
        return False

    host = (parsed.hostname or "").lower()
    if any(host.startswith(p) or f".{p}" in host for p in _AUTH_HOST_PREFIXES):
        return True

    first_seg = parsed.path.lower().strip("/").split("/")[0]
    return first_seg in _AUTH_PATH_FIRST


def _request_doc(url):
    """抓取文档页面文本"""
    response = _safe_get(url)
    if _looks_like_login_page(response.url, response.text or ""):
        raise ValueError(
            "该文档需要登录或没有访问权限（已被跳转到登录页）。"
            "请把文档分享权限改为「互联网获得链接的人可阅读」，"
            "或改用「添加本地文件」上传导出的文档、或直接把正文粘贴进需求描述"
        )
    return response.text


def fetch_requirement_docs(urls):
    """
    抓取需求文档地址的正文文本

    Args:
        urls (list): 需求文档地址列表

    Returns:
        tuple: (拼接后的文档文本, 抓取失败的地址说明列表)
    """
    doc_parts = []
    failed = []

    for index, url in enumerate(urls, start=1):
        url = (url or "").strip()
        if not url:
            continue
        if not url.startswith(("http://", "https://")):
            failed.append(f"第 {index} 个地址需以 http(s):// 开头")
            continue

        try:
            content = html_to_text(_request_doc(url))
            if not content:
                failed.append(f"第 {index} 个地址未解析到正文内容")
                continue
            if len(content) > MAX_DOC_CHARS_PER_URL:
                content = content[:MAX_DOC_CHARS_PER_URL] + "\n[内容过长，已截断]"
            doc_parts.append(f"=== 需求文档 {index}：{url} ===\n{content}")
            logger.info(f"需求文档抓取成功: {url}，正文 {len(content)} 字符")
        except Exception as e:
            logger.warning(f"需求文档抓取失败: {url}, 原因: {str(e)}")
            failed.append(f"第 {index} 个地址抓取失败: {str(e)}")

    return "\n\n".join(doc_parts), failed


def parse_pr_url(url):
    """
    解析 PR 地址，支持 GitHub 与 Gitee

    Args:
        url (str): 例如 https://github.com/owner/repo/pull/123

    Returns:
        dict: {host, owner, repo, number}，解析失败返回 None
    """
    try:
        parsed = urlparse(url)
    except Exception:
        return None

    host = (parsed.hostname or "").lower().replace("www.", "")
    if host not in ("github.com", "gitee.com"):
        return None

    segs = [s for s in parsed.path.split("/") if s]
    number = ""
    for i, seg in enumerate(segs):
        if seg in ("pull", "pulls") and i + 1 < len(segs):
            number = segs[i + 1]
            break

    if len(segs) < 4 or not number.isdigit():
        return None

    return {"host": host, "owner": segs[0], "repo": segs[1], "number": number}


def _format_pr_files(files):
    """把 PR 变更文件列表拼成带 diff 的文本"""
    parts = []
    total_chars = 0

    for item in files[:MAX_FILES_PER_PR]:
        filename = item.get("filename") or item.get("new_path") or item.get("path") or "未知文件"
        patch = item.get("patch") or ""
        status = item.get("status") or ""
        if not patch:
            header = f"--- {filename}（{status or '变更'}，无 diff 内容）"
            parts.append(header)
            continue

        block = f"--- {filename}（{status or '变更'}）\n{patch}"
        if total_chars + len(block) > MAX_DIFF_CHARS_PER_PR:
            remain = MAX_DIFF_CHARS_PER_PR - total_chars
            if remain > 500:
                parts.append(block[:remain] + "\n[该文件内容过长，已截断]")
            parts.append(f"[后续文件因内容过长已省略，共 {len(files)} 个变更文件]")
            break
        total_chars += len(block)
        parts.append(block)

    if len(files) > MAX_FILES_PER_PR:
        parts.append(f"[仅读取前 {MAX_FILES_PER_PR} 个变更文件，共 {len(files)} 个]")

    return "\n\n".join(parts)


def fetch_pr_diffs(pr_urls):
    """
    读取 PR 的变更代码

    Args:
        pr_urls (list): PR 地址列表

    Returns:
        tuple: (拼接后的 PR 代码文本, 读取失败的地址说明列表)
    """
    pr_parts = []
    failed = []

    for index, url in enumerate(pr_urls, start=1):
        url = (url or "").strip()
        if not url:
            continue

        info = parse_pr_url(url)
        if not info:
            failed.append(f"第 {index} 个 PR 地址无法识别，仅支持 GitHub / Gitee 的 PR 链接")
            continue

        try:
            base = (f"https://api.github.com/repos/{info['owner']}/{info['repo']}"
                    if info["host"] == "github.com" else
                    f"https://gitee.com/api/v5/repos/{info['owner']}/{info['repo']}")

            detail = _safe_get(f"{base}/pulls/{info['number']}", accept="application/json").json()
            files = _safe_get(f"{base}/pulls/{info['number']}/files",
                              params={"per_page": 100},
                              accept="application/json").json()

            if not isinstance(files, list):
                failed.append(f"第 {index} 个 PR 未读取到变更文件")
                continue

            title = detail.get("title") or ""
            body = (detail.get("body") or "")[:1000]
            diff_text = _format_pr_files(files)
            if not diff_text.strip():
                failed.append(f"第 {index} 个 PR 没有可读取的代码变更")
                continue

            pr_parts.append(
                f"=== PR {index}：{url}\n标题：{title}\n说明：{body}\n变更代码：\n{diff_text}"
            )
            logger.info(f"PR 读取成功: {url}，变更文件 {len(files)} 个")
        except requests.exceptions.HTTPError as e:
            code = getattr(e.response, "status_code", "")
            hint = "（私有仓库或需要访问令牌）" if code in (401, 403, 404) else ""
            logger.warning(f"PR 读取失败: {url}, HTTP {code}")
            failed.append(f"第 {index} 个 PR 读取失败: HTTP {code}{hint}")
        except Exception as e:
            logger.warning(f"PR 读取失败: {url}, 原因: {str(e)}")
            failed.append(f"第 {index} 个 PR 读取失败: {str(e)}")

    return "\n\n".join(pr_parts), failed
