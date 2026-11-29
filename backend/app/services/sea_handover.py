"""海况交接包领域服务。

值班员为调查航次制作随班交接的海况依据：
- 只允许采用计划海域同站、且观测时间落在航次时段内的海气观测，跨区域/跨时段误选直接拦截；
- 风速与风向必须来自同一次实测，缺项时给接班人明确待测时段；
- 同一版本的交接结果只保留一份（按内容签名幂等），重复导出复用同一交接包，旧版本保留可查；
- 交接包文件内嵌内容校验和，出航确认必须按文件内容复核通过，且证据快照未被改写；
- 迟到的恶劣海况记录会使已下载的交接包失效，接班人需要重新取包，已确认档案只附原始材料、不回写新增读数。
"""
from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any

from app.store import store

# 风速达到 10.8 m/s（蒲福风级 6 级强风下限）即判定为恶劣海况；
# 海气观测自身被标记为“恶劣海况”状态时同样判定。
WIND_SEVERE_THRESHOLD = 10.8

VERDICT_GO = "可以出航"
VERDICT_BAD = "不能出航"
CHECKSUM_MARKER = "# checksum: sha256="


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _to_float(value: Any) -> float | None:
    try:
        text = str(value).strip()
        if not text:
            return None
        return float(text)
    except (TypeError, ValueError):
        return None


def is_severe_obs(row: dict[str, Any]) -> bool:
    """判断一条海气观测是否构成恶劣海况。"""
    if str(row.get("status", "")).strip() == "恶劣海况":
        return True
    speed = _to_float(row.get("风速读数"))
    return speed is not None and speed >= WIND_SEVERE_THRESHOLD


def parse_voyage_window(period: str) -> tuple[str, str] | None:
    """解析航次“起止日期”，支持 2026-11-29~2026-12-05 与全角波浪线。"""
    text = str(period or "").strip()
    if not text:
        return None
    for sep in ("~", "～", "至"):
        if sep in text:
            start, end = (part.strip() for part in text.split(sep, 1))
            if start and end:
                return start, end
    return None


def _obs_date(value: Any) -> str:
    """取观测时间的日期部分用于航次时段比对。"""
    return str(value or "").strip()[:10]


def _station_sea_area(station_name: str) -> str | None:
    """通过站点登记查观测站点所属海域；查不到说明不是计划海域内登记站点。"""
    for row in store.rows("station_register"):
        if str(row.get("站点名称", "")).strip() == str(station_name).strip():
            return str(row.get("所属海域", "")).strip() or None
    return None


class SeaStateHandoverService:
    """海况交接包的制作、下载、复核与出航确认，全部状态留在本服务实例内。"""

    def __init__(self) -> None:
        self._packages: list[dict[str, Any]] = []
        self._requests: list[dict[str, Any]] = []
        self._confirmations: list[dict[str, Any]] = []
        self._package_seq = 0
        self._request_seq = 0

    # ------------------------------------------------------------------ 查询
    def summary(self, voyage_id: int) -> dict[str, Any]:
        """确认页/下载页数据：候选观测、交接包、交接请求、确认记录与当前结论。"""
        voyage = store.find("research_voyage", voyage_id)
        if voyage is None:
            return {"ok": False, "message": f"航次档案 {voyage_id} 不存在或已归档"}

        candidates = self._candidate_obs(voyage)
        packages = [p for p in self._packages if p["voyage_id"] == voyage_id]
        requests = [r for r in self._requests if r["voyage_id"] == voyage_id]
        confirmations = [c for c in self._confirmations if c["voyage_id"] == voyage_id]

        current_verdict, severe_periods, _ = self._current_assessment(voyage)
        latest = packages[-1] if packages else None
        # 每个历史版本都按当前观测刷新失效标记，下载页旧交接状态保持准确
        for package in packages:
            self._refresh_staleness(package, voyage, severe_periods)
        need_refetch = bool(
            latest is None
            or latest.get("stale")
            or latest["verdict"] != current_verdict
        )

        return {
            "ok": True,
            "voyage": {
                "id": voyage["id"],
                "航次编号": voyage.get("航次编号"),
                "调查海域": voyage.get("调查海域"),
                "起止日期": voyage.get("起止日期"),
                "status": voyage.get("status"),
                "海况交接依据": voyage.get("海况交接依据"),
            },
            "current_verdict": current_verdict,
            "need_refetch": need_refetch,
            "severe_periods": severe_periods,
            "candidates": candidates,
            "packages": [self._package_brief(p) for p in packages],
            "requests": list(reversed(requests)),
            "confirmations": list(reversed(confirmations)),
        }

    def list_packages(self, voyage_id: int) -> list[dict[str, Any]]:
        return [p for p in self._packages if p["voyage_id"] == voyage_id]

    def get_package(self, voyage_id: int, package_id: str) -> dict[str, Any] | None:
        for package in self._packages:
            if package["voyage_id"] == voyage_id and package["package_id"] == package_id:
                return package
        return None

    # ------------------------------------------------------------------ 导出
    def export_package(
        self, voyage_id: int, selected_ids: list[int] | None
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any]]:
        """制作海况交接包。

        返回 (package, message, request_record)；校验不通过时 package 为 None，
        失败的交接请求同样登记，供下载页重试。
        """
        request_record = self._record_request(voyage_id, selected_ids)
        voyage = store.find("research_voyage", voyage_id)
        if voyage is None:
            return self._fail_request(request_record, f"航次档案 {voyage_id} 不存在或已归档")

        window = parse_voyage_window(str(voyage.get("起止日期", "")))
        if window is None:
            return self._fail_request(request_record, "航次起止日期缺失或格式无法识别，无法界定航次时段")
        start, end = window
        sea_area = str(voyage.get("调查海域", "")).strip()

        if selected_ids:
            evidence, pending, severe, error = self._validate_selection(
                voyage, selected_ids, start, end, sea_area
            )
            if error is not None:
                return self._fail_request(request_record, error)
        else:
            evidence, pending, severe, error = self._auto_selection(voyage, start, end, sea_area)
            if error is not None:
                return self._fail_request(request_record, error)

        verdict = VERDICT_BAD if severe else VERDICT_GO
        reason = (
            "存在恶劣海况时段，禁止出航"
            if severe
            else "采用的海气观测风速风向齐全且均在正常范围"
        )
        if pending:
            reason += "；另有待测时段需补测风速/风向"

        signature = self._signature(evidence, pending, severe)
        for existing in self._packages:
            if existing["voyage_id"] == voyage_id and existing["signature"] == signature:
                existing["requests"].append(request_record["id"])
                request_record["ok"] = True
                request_record["package_id"] = existing["package_id"]
                request_record["message"] = f"复用相同版本的交接结果 {existing['package_id']}（v{existing['version']}）"
                return existing, request_record["message"], request_record

        self._package_seq += 1
        package_id = f"HP-{voyage_id}-{self._package_seq:03d}"
        version = sum(1 for p in self._packages if p["voyage_id"] == voyage_id) + 1
        package = {
            "package_id": package_id,
            "voyage_id": voyage_id,
            "voyage_no": voyage.get("航次编号"),
            "sea_area": sea_area,
            "window": f"{start}~{end}",
            "version": version,
            "signature": signature,
            "verdict": verdict,
            "reason": reason,
            "evidence": evidence,
            "pending_periods": pending,
            "severe_periods": severe,
            "requests": [request_record["id"]],
            "created_at": _now(),
            "stale": False,
            "stale_reason": "",
        }
        body, checksum = self._build_file(package)
        package["file_body"] = body
        package["file_checksum"] = checksum
        self._packages.append(package)

        request_record["ok"] = True
        request_record["package_id"] = package_id
        request_record["message"] = f"海况交接包 {package_id}（v{version}）已生成，结论：{verdict}"
        return package, request_record["message"], request_record

    def retry_request(
        self, voyage_id: int, request_id: int
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any]]:
        """按失败交接请求留存的选择重新办理一次导出。"""
        original = next(
            (r for r in self._requests if r["voyage_id"] == voyage_id and r["id"] == request_id),
            None,
        )
        if original is None:
            record = self._record_request(voyage_id, None)
            return self._fail_request(record, f"交接请求 {request_id} 不存在，无法重试")
        return self.export_package(voyage_id, list(original["selected_ids"]))

    # ------------------------------------------------------------------ 下载/复核
    def download_package(
        self, voyage_id: int, package_id: str
    ) -> tuple[str, str, str] | None:
        package = self.get_package(voyage_id, package_id)
        if package is None:
            return None
        return package["file_body"] + f"{CHECKSUM_MARKER}{package['file_checksum']}\n", \
            package["package_id"], "text/csv; charset=utf-8"

    def verify_package(self, voyage_id: int, package_id: str) -> dict[str, Any]:
        """按文件内容复核交接包，并比对海气观测证据是否仍是当时的实测。"""
        voyage = store.find("research_voyage", voyage_id)
        package = self.get_package(voyage_id, package_id)
        if voyage is None or package is None:
            return {"ok": False, "valid": False, "message": "交接包不存在或航次已归档"}

        checksum_ok = self._checksum_intact(package)
        evidence_ok, mismatches = self._evidence_intact(package)
        current_verdict, severe_periods, _ = self._current_assessment(voyage)
        self._refresh_staleness(package, voyage, severe_periods)

        valid = checksum_ok and evidence_ok and package["verdict"] == current_verdict
        if not checksum_ok:
            message = "交接包文件内容校验和不一致，材料可能被篡改，必须重新取包"
        elif not evidence_ok:
            message = f"交接包证据已与当前海气观测不符（{len(mismatches)} 项变化），需要重新取包"
        elif package["verdict"] != current_verdict:
            message = f"航次时段当前结论为「{current_verdict}」，与交接包结论不符，需要重新取包"
        else:
            message = f"交接包复核通过，当前结论：{current_verdict}"

        return {
            "ok": True,
            "valid": valid,
            "checksum_ok": checksum_ok,
            "evidence_ok": evidence_ok,
            "mismatches": mismatches,
            "current_verdict": current_verdict,
            "severe_periods": severe_periods,
            "stale": package["stale"],
            "stale_reason": package.get("stale_reason", ""),
            "need_refetch": not valid,
            "message": message,
            "package": self._package_brief(package),
        }

    # ------------------------------------------------------------------ 出航确认
    def confirm_voyage(self, voyage_id: int, package_id: str | None) -> tuple[dict[str, Any] | None, str]:
        """一次成功出航确认必须带一份合法且能按文件内容复核的海气依据。"""
        voyage = store.find("research_voyage", voyage_id)
        if voyage is None:
            return None, f"航次档案 {voyage_id} 不存在或已归档"
        if not package_id:
            latest = next(
                (p for p in reversed(self._packages) if p["voyage_id"] == voyage_id), None
            )
            hint = f"，最新交接包为 {latest['package_id']}" if latest else "，请先在下载页制作海况交接包"
            return None, f"确认出航必须随附海况交接包编号{hint}"

        package = self.get_package(voyage_id, package_id)
        if package is None:
            return None, f"海况交接包 {package_id} 不属于本航次或不存在"

        verification = self.verify_package(voyage_id, package_id)
        if not verification["checksum_ok"] or not verification["evidence_ok"]:
            return None, verification["message"]
        if package["verdict"] != VERDICT_GO or verification["current_verdict"] != VERDICT_GO:
            return None, (
                f"海况依据结论为「{verification['current_verdict']}」，本次不能继续出航；"
                "请处理恶劣海况后重新取包再确认"
            )

        evidence_ids = [item["obs_id"] for item in package["evidence"]]
        source = f"海况交接包{package_id}（v{package['version']}，证据编号 {','.join(map(str, evidence_ids))}）"
        voyage["status"] = "已确认"
        voyage["pending"] = True
        voyage["abnormal"] = False
        voyage["海况交接依据"] = {
            "package_id": package_id,
            "version": package["version"],
            "file_checksum": package["file_checksum"],
            "evidence_ids": evidence_ids,
            "evidence_snapshot": package["evidence"],
            "actual_source": source,
            "confirmed_at": _now(),
        }
        record = {
            "voyage_id": voyage_id,
            "package_id": package_id,
            "version": package["version"],
            "evidence_ids": evidence_ids,
            "file_checksum": package["file_checksum"],
            "actual_source": source,
            "confirmed_at": voyage["海况交接依据"]["confirmed_at"],
        }
        self._confirmations.append(record)
        return voyage, f"出航确认成功，实际采用来源：{source}"

    # ------------------------------------------------------------------ 内部方法
    def _record_request(self, voyage_id: int, selected_ids: list[int] | None) -> dict[str, Any]:
        self._request_seq += 1
        record = {
            "id": self._request_seq,
            "voyage_id": voyage_id,
            "selected_ids": list(selected_ids) if selected_ids else [],
            "auto": not selected_ids,
            "ok": False,
            "package_id": None,
            "message": "",
            "created_at": _now(),
        }
        self._requests.append(record)
        return record

    def _fail_request(
        self, record: dict[str, Any], message: str
    ) -> tuple[None, str, dict[str, Any]]:
        record["ok"] = False
        record["message"] = message
        return None, message, record

    def _candidate_obs(self, voyage: dict[str, Any]) -> list[dict[str, Any]]:
        """同站同时段候选海气观测，并标注每条的可用性。"""
        window = parse_voyage_window(str(voyage.get("起止日期", "")))
        sea_area = str(voyage.get("调查海域", "")).strip()
        result: list[dict[str, Any]] = []
        for row in store.rows("meteorological_obs"):
            station = str(row.get("观测站点", "")).strip()
            area = _station_sea_area(station)
            in_window = bool(window) and window[0] <= _obs_date(row.get("观测时间")) <= window[1]
            same_area = area == sea_area
            missing = [
                name for name, field in (("风速", "风速读数"), ("风向", "风向数据"))
                if not str(row.get(field, "")).strip()
            ]
            result.append({
                "obs_id": row["id"],
                "观测站点": station,
                "所属海域": area or "未登记",
                "观测时间": row.get("观测时间", ""),
                "风速读数": row.get("风速读数", ""),
                "风向数据": row.get("风向数据", ""),
                "status": row.get("status", ""),
                "same_area": same_area,
                "in_window": in_window,
                "missing": missing,
                "severe": is_severe_obs(row),
                "eligible": same_area and in_window and not missing,
            })
        return result

    def _validate_selection(
        self,
        voyage: dict[str, Any],
        selected_ids: list[int],
        start: str,
        end: str,
        sea_area: str,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], str | None]:
        ids = list(dict.fromkeys(selected_ids))
        rows: list[dict[str, Any]] = []
        for obs_id in ids:
            row = store.find("meteorological_obs", obs_id)
            if row is None:
                return [], [], [], f"海气观测 #{obs_id} 不存在，无法纳入交接包"
            rows.append(row)

        cross_area = []
        for row in rows:
            station = str(row.get("观测站点", "")).strip()
            area = _station_sea_area(station)
            if area != sea_area:
                cross_area.append(f"#{row['id']} {station}（所属海域：{area or '未登记'}）")
        if cross_area:
            return [], [], [], (
                f"跨区域误选已拦截：以下观测站点不属于计划海域「{sea_area}」："
                + "、".join(cross_area)
            )

        cross_time = []
        for row in rows:
            obs_day = _obs_date(row.get("观测时间"))
            if not (start <= obs_day <= end):
                cross_time.append(f"#{row['id']} {row.get('观测时间') or '未填观测时间'}")
        if cross_time:
            return [], [], [], (
                f"跨时段误选已拦截：以下观测不在航次时段 {start}~{end} 内："
                + "、".join(cross_time)
            )

        incomplete = []
        for row in rows:
            missing = [
                name for name, field in (("风速", "风速读数"), ("风向", "风向数据"))
                if not str(row.get(field, "")).strip()
            ]
            if missing:
                incomplete.append(
                    f"{row.get('观测站点', '')} {row.get('观测时间', '') or '时间未填'}（缺{'、'.join(missing)}）"
                )
        if incomplete:
            return [], [], [], (
                "风速和风向必须来自同一次实测，以下待测时段需补测后再办理交接："
                + "、".join(incomplete)
            )

        evidence = [self._snapshot(row) for row in rows]
        severe = [item for item in evidence if item["severe"]]
        return evidence, [], severe, None

    def _auto_selection(
        self,
        voyage: dict[str, Any],
        start: str,
        end: str,
        sea_area: str,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], str | None]:
        evidence: list[dict[str, Any]] = []
        pending: list[dict[str, Any]] = []
        for row in store.rows("meteorological_obs"):
            station = str(row.get("观测站点", "")).strip()
            if _station_sea_area(station) != sea_area:
                continue
            obs_day = _obs_date(row.get("观测时间"))
            if not (start <= obs_day <= end):
                continue
            missing = [
                name for name, field in (("风速", "风速读数"), ("风向", "风向数据"))
                if not str(row.get(field, "")).strip()
            ]
            if missing:
                pending.append({
                    "obs_id": row["id"],
                    "观测站点": station,
                    "观测时间": row.get("观测时间", ""),
                    "missing": missing,
                    "status": row.get("status", ""),
                })
                continue
            evidence.append(self._snapshot(row))
        if not evidence:
            detail = "、".join(
                f"{item['观测站点']} {item['观测时间'] or '时间未填'}（缺{'、'.join(item['missing'])}）"
                for item in pending
            ) or "航次时段内没有同站海气观测"
            return [], pending, [], f"没有可复核的完整风速风向实测，待测时段：{detail}"
        severe = [item for item in evidence if item["severe"]]
        return evidence, pending, severe, None

    def _snapshot(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "obs_id": row["id"],
            "观测站点": row.get("观测站点", ""),
            "观测时间": row.get("观测时间", ""),
            "风速读数": row.get("风速读数", ""),
            "风向数据": row.get("风向数据", ""),
            "status": row.get("status", ""),
            "severe": is_severe_obs(row),
        }

    def _current_assessment(
        self, voyage: dict[str, Any]
    ) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        """按当前海气观测重新评估航次时段（迟到记录在此生效）。"""
        window = parse_voyage_window(str(voyage.get("起止日期", "")))
        sea_area = str(voyage.get("调查海域", "")).strip()
        if window is None:
            return VERDICT_BAD, [], []
        complete: list[dict[str, Any]] = []
        severe: list[dict[str, Any]] = []
        for row in store.rows("meteorological_obs"):
            station = str(row.get("观测站点", "")).strip()
            if _station_sea_area(station) != sea_area:
                continue
            obs_day = _obs_date(row.get("观测时间"))
            if not (window[0] <= obs_day <= window[1]):
                continue
            if not str(row.get("风速读数", "")).strip() or not str(row.get("风向数据", "")).strip():
                continue
            snapshot = self._snapshot(row)
            complete.append(snapshot)
            if snapshot["severe"]:
                severe.append(snapshot)
        if not complete:
            return VERDICT_BAD, severe, complete
        return (VERDICT_BAD if severe else VERDICT_GO), severe, complete

    def _refresh_staleness(
        self,
        package: dict[str, Any],
        voyage: dict[str, Any],
        severe_periods: list[dict[str, Any]],
    ) -> None:
        _, mismatches = self._evidence_intact(package)
        reasons = list(mismatches)
        known_severe = {item["obs_id"] for item in package["severe_periods"]}
        for item in severe_periods:
            if item["obs_id"] not in known_severe:
                reasons.append(
                    f"#{item['obs_id']} {item['观测站点']} {item['观测时间']} 已改为恶劣海况"
                )
        package["stale"] = bool(reasons)
        package["stale_reason"] = "；".join(reasons)

    def _evidence_intact(self, package: dict[str, Any]) -> tuple[bool, list[str]]:
        mismatches: list[str] = []
        for snapshot in package["evidence"]:
            row = store.find("meteorological_obs", snapshot["obs_id"])
            if row is None:
                mismatches.append(f"#{snapshot['obs_id']} 原始海气观测已不存在")
                continue
            for field in ("观测站点", "观测时间", "风速读数", "风向数据", "status"):
                if str(row.get(field, "")) != str(snapshot.get(field, "")):
                    mismatches.append(
                        f"#{snapshot['obs_id']} {field} 由「{snapshot.get(field)}」变为「{row.get(field)}」"
                    )
        return not mismatches, mismatches

    def _signature(
        self,
        evidence: list[dict[str, Any]],
        pending: list[dict[str, Any]],
        severe: list[dict[str, Any]],
    ) -> str:
        # 版本身份只由“已核验的一组风速风向”决定：自动/手动选取只要证据组相同，
        # 重复导出就复用同一份交接结果；待测时段是补充提醒，不产生新版本。
        del pending, severe
        canon = "\n".join(
            "E:" + "|".join(
                str(item[k]) for k in ("obs_id", "观测站点", "观测时间", "风速读数", "风向数据", "status")
            )
            for item in evidence
        )
        return hashlib.sha256(canon.encode("utf-8")).hexdigest()

    def _build_file(self, package: dict[str, Any]) -> tuple[str, str]:
        lines = [
            "# 海况交接包（随班交接海况依据）",
            f"package_id,{package['package_id']}",
            f"version,{package['version']}",
            f"voyage_no,{package['voyage_no']}",
            f"sea_area,{package['sea_area']}",
            f"window,{package['window']}",
            f"verdict,{package['verdict']}",
            f"reason,{package['reason']}",
            f"created_at,{package['created_at']}",
            "[evidence]",
            "obs_id,观测站点,观测时间,风速读数,风向数据,观测状态",
        ]
        for item in package["evidence"]:
            lines.append(",".join(str(item[k]) for k in (
                "obs_id", "观测站点", "观测时间", "风速读数", "风向数据", "status")))
        lines.append("[pending_periods]")
        lines.append("obs_id,观测站点,观测时间,缺项,观测状态")
        for item in package["pending_periods"]:
            lines.append(
                f"{item['obs_id']},{item['观测站点']},{item['观测时间']},"
                f"{'/'.join(item['missing'])},{item['status']}"
            )
        lines.append("[severe_periods]")
        lines.append("obs_id,观测站点,观测时间,风速读数,风向数据,观测状态")
        for item in package["severe_periods"]:
            lines.append(",".join(str(item[k]) for k in (
                "obs_id", "观测站点", "观测时间", "风速读数", "风向数据", "status")))
        body = "\n".join(lines) + "\n"
        checksum = hashlib.sha256(body.encode("utf-8")).hexdigest()
        return body, checksum

    def _checksum_intact(self, package: dict[str, Any]) -> bool:
        actual = hashlib.sha256(package["file_body"].encode("utf-8")).hexdigest()
        return actual == package["file_checksum"]

    def _package_brief(self, package: dict[str, Any]) -> dict[str, Any]:
        return {
            "package_id": package["package_id"],
            "version": package["version"],
            "verdict": package["verdict"],
            "reason": package["reason"],
            "window": package["window"],
            "created_at": package["created_at"],
            "stale": package.get("stale", False),
            "stale_reason": package.get("stale_reason", ""),
            "file_checksum": package["file_checksum"],
            "evidence_ids": [item["obs_id"] for item in package["evidence"]],
            "pending_periods": package["pending_periods"],
            "severe_periods": package["severe_periods"],
            "request_ids": list(package["requests"]),
        }


handover_service = SeaStateHandoverService()
