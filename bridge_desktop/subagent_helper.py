"""Public desktop adapter for the shared queue protocol."""
from .queue_contract import (
    get_subagent_settings, set_subagent_settings, _queue_path as queue_path,
    _settings_path as settings_path, list_tasks as list_subagent_tasks,
    enqueue_task as enqueue_subagent_task, delete_task as delete_subagent_task,
    clear_finished_tasks as clear_finished_subagent_tasks, claim_task,
    build_worker_prompt as _worker, build_review_prompt as _review,
)


def claim_subagent_task(state_dir, task_id):
    return claim_task(state_dir, task_id=task_id)


def build_worker_prompt(task, connector_name="Gemini Bridge"):
    return _worker(task, "@" + connector_name.lstrip("@"))


def build_review_prompt(task, connector_name="Gemini Bridge"):
    return _review(task, "@" + connector_name.lstrip("@"))
