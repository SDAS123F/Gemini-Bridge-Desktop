"""桌面端快捷指令模板（点击直接粘贴进 Gemini.exe 或复制到剪贴板）。"""

from __future__ import annotations


def mention_prefix(connector_name: str) -> str:
    clean = (connector_name or "Gemini Bridge").strip().lstrip("@") or "Gemini Bridge"
    return f"@{clean} "


def build_compact_prompt(connector_name: str) -> str:
    prefix = mention_prefix(connector_name)
    return (
        f"{prefix}请立刻调用 `machine_checkpoint_save` 把当前会话进度整理为本地检查点存档"
        "（包含：已完成改动、核心决策与约束、未完成待办、涉及文件路径与下次续接指令），"
        "完成后只返回检查点编号与简短摘要。"
    )


def build_resume_prompt(connector_name: str, checkpoint_id: str = "") -> str:
    prefix = mention_prefix(connector_name)
    if checkpoint_id.strip():
        return (
            f"{prefix}请调用 `machine_checkpoint_load` 读取检查点 `{checkpoint_id.strip()}`，"
            "并结合 `machine_memory_recall` 恢复当前项目上下文，简述已恢复的进度后等待我下一步指令。"
        )
    return (
        f"{prefix}请调用 `machine_checkpoint_list` 找到最新检查点并加载，"
        "同时用 `machine_memory_recall` 恢复项目关键规则，简述当前状态后继续工作。"
    )


def build_memory_save_prompt(connector_name: str) -> str:
    prefix = mention_prefix(connector_name)
    return (
        f"{prefix}请调用 `machine_memory_save` 将刚才确定的重要规范、路径约定与决策沉淀到本机长期记忆库"
        "（关键规则请设为 pinned=true），保存完简要汇报。"
    )


def build_memory_recall_prompt(connector_name: str) -> str:
    prefix = mention_prefix(connector_name)
    return (
        f"{prefix}请先调用 `machine_memory_recall` 检索本机长期记忆库里的项目约定、关键路径与历史结论，"
        "用 3~5 条要点确认你已记住当前上下文。"
    )
