"""Version directory names and relative file paths for reference datasets."""

import re

# 版本号要拼进目录名：单段、只含安全字符、首字符为字母数字（天然排除 . 与 ..），长度与 release 表列宽一致
VERSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}")
# 相对路径字符白名单（多段，段内只含字母数字与 . _ -）
_REL_PATH_CHARS_RE = re.compile(r"[A-Za-z0-9._/-]+")
REL_PATH_MAX_LENGTH = 255


def is_safe_version(version: str) -> bool:
    """version 能否安全地作为目录名的一部分（一律 fullmatch：re 的 $ 会放行末尾换行）"""
    return VERSION_RE.fullmatch(version) is not None


def is_safe_rel_path(rel_path: str, expected_filename: str | None = None) -> bool:
    """rel_path 能否安全拼到版本目录下：相对路径、无空段 / . / ..、字符白名单、不超列宽。

    给了 expected_filename 时还要求文件名恰好等于它（防止索引错位指到别的条目）。
    """
    if not rel_path or len(rel_path) > REL_PATH_MAX_LENGTH:
        return False
    if _REL_PATH_CHARS_RE.fullmatch(rel_path) is None:
        return False
    parts = rel_path.split("/")
    # 开头的 "/"（绝对路径）与 "//" 都会切出空段
    if any(part in ("", ".", "..") for part in parts):
        return False
    return expected_filename is None or parts[-1] == expected_filename


def version_dir_name(dataset: str, version: str) -> str:
    """版本目录名：<数据集>-<版本>（如 hmdb-2021-10-24）"""
    return f"{dataset}-{version}"


def parse_version_dir_name(name: str, dataset: str) -> str | None:
    """从目录名取版本号；不是该数据集的目录或版本号不安全返回 None（_ / . 开头的目录天然被排除）"""
    prefix = f"{dataset}-"
    if not name.startswith(prefix):
        return None
    version = name[len(prefix):]
    return version if is_safe_version(version) else None
