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


def build_workspace_kickoff_prompt(connector_name: str, workspace_name: str, workspace_path: str) -> str:
    """构造 Antigravity 风格的工作区开局提示词：优先处理选定工作区，同时保留全机可见。"""
    prefix = mention_prefix(connector_name)
    disp = (workspace_name or "workspace").strip()
    path = (workspace_path or disp).strip()
    return (
        f"{prefix}当前优先工作区：{disp}（`{path}`）。"
        "请优先在这个工作区内查找、读写与执行操作；"
        "同时保留全机访问能力，必要时或我明确指定路径时也可以查看和处理工作区以外的内容。\n\n"
        "请先确认已进入该工作区，再等待我的任务指令。"
    )
