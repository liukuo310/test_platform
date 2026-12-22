"""零依赖的 .env 读取。

项目根放 .env 存密钥（已在 .gitignore 中），代码里只保留占位与读取逻辑。
不引入第三方库：这里只需要「KEY=VALUE 一行一条」这一种最简格式。
"""

import os
import threading

# 项目根目录（ai_core 的上一级）
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_FILE = os.path.join(BASE_DIR, ".env")

_lock = threading.Lock()
_cache = None


def _parse_env_file(path):
    """按行解析 .env，支持 # 注释、空行、值两侧的引号"""
    values = {}
    if not os.path.isfile(path):
        return values
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                    value = value[1:-1]
                if key:
                    values[key] = value
    except Exception:
        return values
    return values


def _load():
    """读一次并缓存；环境变量优先级高于 .env 文件"""
    global _cache
    with _lock:
        if _cache is None:
            _cache = _parse_env_file(ENV_FILE)
    return _cache


def get_env(key, default=""):
    """取配置项：系统环境变量 > .env 文件 > 默认值"""
    value = os.environ.get(key)
    if value:
        return value
    return _load().get(key, default)
