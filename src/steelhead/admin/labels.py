"""Chinese display labels for the admin console.

Values stay in English in the database and in query strings; only the rendered
text is translated. Unknown values fall back to the raw value so new taxonomy
entries still show up.
"""

from __future__ import annotations

SCOPE_LABELS = {"core": "核心", "chat": "聊天", "work": "工作", "diary": "日记"}

CATEGORY_LABELS = {
    "personality": "人格",
    "relationship": "关系",
    "episodic": "情景",
    "skill": "技能",
    "expert": "专家",
    "project": "项目",
}

KIND_LABELS = {
    "event": "事件",
    "fact": "事实",
    "preference": "偏好",
    "commitment": "承诺",
    "reflection": "反思",
    "state": "状态",
    "diary": "日记",
}

STATUS_LABELS = {
    "active": "生效",
    "pending": "待审批",
    "rejected": "已拒绝",
    "superseded": "已替代",
    "archived": "已归档",
    "stale": "已过期",
    "deleted": "已删除",
    "purged": "已清理",
}

FIDELITY_LABELS = {"full": "原文", "summary": "摘要", "gist": "梗概"}

EVENT_TYPE_LABELS = {
    "memory.create": "新建记忆",
    "memory.update": "更新记忆",
    "memory.review": "审批",
    "memory.gistify": "梗概化",
    "memory.restore": "恢复原文",
    "memory.archive": "归档",
    "memory.reinforce": "强化",
    "memory.forget": "遗忘",
    "memory.reflect": "反思",
    "memory.purge": "物理清理",
    "diary.publish": "发布日记",
}

TASK_STATUS_LABELS = {
    "pending": "待处理",
    "claimed": "已领取",
    "completed": "已完成",
    "failed": "失败",
}

TASK_TYPE_LABELS = {
    "gistify": "梗概化",
    "reflect": "反思",
    "personality_card": "人格卡",
    "session_summary": "会话摘要",
}

SENSITIVITY_LABELS = {"public": "公开", "private": "私密", "secret": "机密"}

VISIBILITY_LABELS = {"chat": "聊天可见", "private": "仅工作可见"}

FIELD_LABELS = {    "item_id": "条目 ID",
    "version_root_id": "版本链根 ID",
    "supersedes_id": "替代的版本",
    "canonical_key": "规范键",
    "recorded_at": "记录时间",
    "occurred_at": "发生时间",
    "valid_from": "生效起点",
    "valid_to": "生效终点",
    "importance": "重要度",
    "confidence": "置信度",
    "sensitivity": "敏感度",
    "visibility": "可见性",
    "project": "项目",
    "tags": "标签",
    "source": "来源",
    "journal_mode": "日志模式",
    "schema_version": "结构版本",
    "integrity": "完整性",
}


def _lookup(table: dict[str, str], value: object) -> str:
    text = str(value or "")
    return table.get(text, text)


def scope_label(value: object) -> str:
    return _lookup(SCOPE_LABELS, value)


def category_label(value: object) -> str:
    return _lookup(CATEGORY_LABELS, value)


def kind_label(value: object) -> str:
    return _lookup(KIND_LABELS, value)


def status_label(value: object) -> str:
    return _lookup(STATUS_LABELS, value)


def fidelity_label(value: object) -> str:
    return _lookup(FIDELITY_LABELS, value)


def event_type_label(value: object) -> str:
    return _lookup(EVENT_TYPE_LABELS, value)


def task_status_label(value: object) -> str:
    return _lookup(TASK_STATUS_LABELS, value)


def task_type_label(value: object) -> str:
    return _lookup(TASK_TYPE_LABELS, value)


def field_label(value: object) -> str:
    return _lookup(FIELD_LABELS, value)


def sensitivity_label(value: object) -> str:
    return _lookup(SENSITIVITY_LABELS, value)


def visibility_label(value: object) -> str:
    return _lookup(VISIBILITY_LABELS, value)
