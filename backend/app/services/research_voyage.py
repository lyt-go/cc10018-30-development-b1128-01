"""调查航次领域服务。

“确认出航”必须随附一份合法且能按文件内容复核的海况交接包，
领域校验委托给海况交接服务；其他状态动作沿用通用骨架。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.sea_handover import handover_service


class ResearchVoyageService(BaseModuleService):
    MODULE = "research_voyage"
    ENTITY = "航次档案"
    OPERATION_TERM = "确认出航"
    LIST_FIELDS = ["航次编号", "调查海域", "起止日期", "调查目标", "参与人员", "船舶名称", "航次状态", "备注说明"]
    REQUIRED_FIELDS = ["航次编号", "调查海域", "起止日期"]
    STATUS_ORDER = ["策划中", "已确认", "执行中", "已完成"]
    ACTION_RULES = {"确认出航": "已确认", "开始执行": "执行中", "完成航次": "已完成"}
    NEGATIVE_ACTIONS = []

    def run_action(
        self, entry_id: int, action: str, context: dict[str, Any] | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        if action.strip() == "确认出航":
            package_id = None
            if context:
                package_id = str(context.get("package_id") or "").strip() or None
            return handover_service.confirm_voyage(entry_id, package_id)
        return super().run_action(entry_id, action)
