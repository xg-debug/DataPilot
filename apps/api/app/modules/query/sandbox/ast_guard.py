from __future__ import annotations

import ast

from fastapi import status

from app.core.errors import AppError, ErrorCode

ALLOWED_IMPORTS = frozenset(
    {"math", "statistics", "collections", "itertools", "decimal", "pandas", "numpy"}
)

_BANNED_NAMES = frozenset(
    {
        "open",
        "eval",
        "exec",
        "compile",
        "__import__",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "dir",
        "input",
        "breakpoint",
        "memoryview",
        "object",
        "type",
        "__builtins__",
        "__loader__",
        "__spec__",
        "__file__",
        "__name__",
        "__package__",
    }
)


def validate_sandbox_code(code: str) -> None:
    """Validate Python code against strict AST import/builtin/dunder whitelist (SDD V1.3 §7.5 / AC-66)."""
    src = (code or "").strip()
    if not src:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="分析沙箱脚本不能为空。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    try:
        tree = ast.parse(src, mode="exec")
    except SyntaxError as exc:
        raise AppError(
            code=ErrorCode.SQL_NOT_ALLOWED,
            message=f"分析脚本存在语法错误，已被安全网关拦截: {exc}",
            status_code=status.HTTP_400_BAD_REQUEST,
        ) from exc

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".")[0]
                if root_mod not in ALLOWED_IMPORTS:
                    raise AppError(
                        code=ErrorCode.SQL_NOT_ALLOWED,
                        message=f"分析脚本包含未授权模块导入「{alias.name}」，已被安全沙箱拦截。",
                        status_code=status.HTTP_400_BAD_REQUEST,
                    )
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                raise AppError(
                    code=ErrorCode.SQL_NOT_ALLOWED,
                    message="分析脚本禁止相对模块导入，已被安全沙箱拦截。",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            root_mod = (node.module or "").split(".")[0]
            if root_mod not in ALLOWED_IMPORTS:
                raise AppError(
                    code=ErrorCode.SQL_NOT_ALLOWED,
                    message=f"分析脚本包含未授权模块导入「{node.module}」，已被安全沙箱拦截。",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__") or node.attr.endswith("__"):
                raise AppError(
                    code=ErrorCode.SQL_NOT_ALLOWED,
                    message=f"分析脚本禁止访问双下划线属性「{node.attr}」，已被安全沙箱拦截。",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
        elif isinstance(node, ast.Name) and (
            node.id in _BANNED_NAMES or node.id.startswith("__")
        ):
            raise AppError(
                code=ErrorCode.SQL_NOT_ALLOWED,
                message=f"分析脚本包含受限内置标识符「{node.id}」，已被安全沙箱拦截。",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
