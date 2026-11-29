"""海况交接包路由：航次下载页制作/重试/下载/复核海况交接包。

路由固定在 /api/research_voyage/{voyage_id}/...，由领域服务做全部业务判断，
路由层只负责 HTTP 适配；本路由在 main.py 中先于通用资源路由注册。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from app.schemas import ActionPayload
from app.services.sea_handover import handover_service

router = APIRouter(
    prefix="/api/research_voyage",
    tags=["海况交接包"],
)


def _require_voyage(voyage_id: int):
    from app.store import store

    voyage = store.find("research_voyage", voyage_id)
    if voyage is None:
        raise HTTPException(status_code=404, detail=f"航次档案 {voyage_id} 不存在或已归档")
    return voyage


@router.get("/{voyage_id}/handover")
def handover_summary(voyage_id: int) -> dict:
    """确认页/下载页汇总：候选观测、各版本交接包、交接请求与确认记录。"""
    _require_voyage(voyage_id)
    return handover_service.summary(voyage_id)


@router.post("/{voyage_id}/handover/export")
def export_handover(voyage_id: int, payload: ActionPayload) -> dict:
    """制作（或幂等复用）海况交接包；失败请求也会登记，供下载页重试。"""
    _require_voyage(voyage_id)
    package, message, request_record = handover_service.export_package(
        voyage_id, payload.selected_ids
    )
    return {
        "ok": package is not None,
        "message": message,
        "request": request_record,
        "package": _brief(voyage_id, package["package_id"]) if package else None,
    }


@router.post("/{voyage_id}/handover/requests/{request_id}/retry")
def retry_handover(voyage_id: int, request_id: int) -> dict:
    """按失败交接请求留存的选择，从下载页重新办理。"""
    _require_voyage(voyage_id)
    package, message, request_record = handover_service.retry_request(voyage_id, request_id)
    return {
        "ok": package is not None,
        "message": message,
        "request": request_record,
        "package": _brief(voyage_id, package["package_id"]) if package else None,
    }


@router.get("/{voyage_id}/handover/packages/{package_id}")
def get_handover(voyage_id: int, package_id: str) -> dict:
    """查看单个交接包版本（含证据快照与待测时段）。"""
    _require_voyage(voyage_id)
    package = handover_service.get_package(voyage_id, package_id)
    if package is None:
        raise HTTPException(status_code=404, detail=f"交接包 {package_id} 不存在")
    return handover_service.verify_package(voyage_id, package_id)


@router.get("/{voyage_id}/handover/packages/{package_id}/download")
def download_handover(voyage_id: int, package_id: str) -> StreamingResponse:
    """下载交接包文件，文件末行内嵌 sha256 校验和，可按内容复核。"""
    _require_voyage(voyage_id)
    result = handover_service.download_package(voyage_id, package_id)
    if result is None:
        raise HTTPException(status_code=404, detail=f"交接包 {package_id} 不存在")
    content, name, media_type = result
    filename = f"{name}.csv"
    return StreamingResponse(
        iter([content]),
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _brief(voyage_id: int, package_id: str) -> dict:
    return handover_service.verify_package(voyage_id, package_id)["package"]
