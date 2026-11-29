"""海况交接包端到端业务测试。

覆盖值班员交接全流程：
1. 08:30 正常风速开航预约，制作并下载交接包；
2. 同站同时段校验、跨区域/跨时段误选拦截、风速风向同次实测缺项拦截；
3. 重复导出只认相同版本的一份结果；
4. 确认出航必须带合法且可按文件内容复核的海气依据，证据按编号关联并记录实际来源；
5. 迟到的恶劣海况记录使已下载交接包失效，档案不回写新增读数，需重新取包；
6. 失败的交接请求可从下载页重试，确认页可查看历史交接与当前结论。
"""
from __future__ import annotations

import hashlib
import io
import csv

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.store import store
from app.services.sea_handover import (
    CHECKSUM_MARKER,
    WIND_SEVERE_THRESHOLD,
    handover_service,
)

client = TestClient(app)

VOYAGE_ID = 6          # 种子中的开航预约航次（黄海，2026-11-29~2026-12-02）
OBS_0830 = 6           # 黄海站 2026-11-29 08:30 正常风速
OBS_PENDING = 7        # 黄海站 14:00 待测（风速风向均缺）
OBS_DONGHAI = 8        # 东海站观测，用于跨区域拦截
OBS_SEVERE_ID = 901    # 测试内动态创建的“迟到”恶劣海况观测


@pytest.fixture(autouse=True)
def reset_handover_state():
    """每个用例从干净的交接服务状态与种子数据开始。"""
    from app.seed import SEED_ROWS

    handover_service._packages.clear()
    handover_service._requests.clear()
    handover_service._confirmations.clear()
    handover_service._package_seq = 0
    handover_service._request_seq = 0
    # 重建可能被用例改写的两张表，杜绝“标记恶劣”等动作跨用例污染种子数据
    store._tables["meteorological_obs"] = [
        dict(row) for row in SEED_ROWS["meteorological_obs"]
    ]
    store._tables["research_voyage"] = [
        dict(row) for row in SEED_ROWS["research_voyage"]
    ]
    yield


def _export(voyage_id: int, selected_ids: list[int] | None = None) -> dict:
    resp = client.post(
        f"/api/research_voyage/{voyage_id}/handover/export",
        json={"action": "导出海况交接包", "selected_ids": selected_ids},
    )
    assert resp.status_code == 200
    return resp.json()


class TestHandoverEligibility:
    """候选观测范围：同站（同海域）且落在航次时段内。"""

    def test_summary_only_marks_same_area_in_window_eligible(self):
        resp = client.get(f"/api/research_voyage/{VOYAGE_ID}/handover")
        assert resp.status_code == 200
        data = resp.json()
        candidates = {item["obs_id"]: item for item in data["candidates"]}

        morning = candidates[OBS_0830]
        assert morning["same_area"] is True
        assert morning["in_window"] is True
        assert morning["eligible"] is True
        assert morning["severe"] is False

        # 东海站观测：跨区域，不可选用
        donghai = candidates[OBS_DONGHAI]
        assert donghai["same_area"] is False
        assert donghai["eligible"] is False

        # 待测时段：同站同时段但缺风速风向，不可作为证据
        pending = candidates[OBS_PENDING]
        assert pending["eligible"] is False
        assert set(pending["missing"]) == {"风速", "风向"}

    def test_cross_area_selection_blocked(self):
        result = _export(VOYAGE_ID, [OBS_0830, OBS_DONGHAI])
        assert result["ok"] is False
        assert "跨区域误选已拦截" in result["message"]
        assert "东海" in result["message"]
        # 失败请求被登记，供下载页重试
        assert result["request"]["ok"] is False

    def test_cross_time_selection_blocked(self):
        # 种子 id=1 黄海站 2026-09-01 观测，同海域但不在 11-29~12-02 航次时段内
        result = _export(VOYAGE_ID, [1])
        assert result["ok"] is False
        assert "跨时段误选已拦截" in result["message"]
        assert "2026-11-29~2026-12-02" in result["message"]

    def test_incomplete_obs_blocked_with_explicit_pending_period(self):
        result = _export(VOYAGE_ID, [OBS_PENDING])
        assert result["ok"] is False
        assert "风速和风向必须来自同一次实测" in result["message"]
        assert "待测时段" in result["message"]
        assert "2026-11-29 14:00" in result["message"]

    def test_unknown_voyage_returns_404(self):
        resp = client.get("/api/research_voyage/9999/handover")
        assert resp.status_code == 404


class TestExportAndDownload:
    """制作、幂等与文件可复核。"""

    def test_auto_export_uses_0830_normal_wind_and_verdict_go(self):
        result = _export(VOYAGE_ID)
        assert result["ok"] is True
        package = result["package"]
        assert package["verdict"] == "可以出航"
        assert OBS_0830 in package["evidence_ids"]
        assert package["stale"] is False
        # 自动选取同时把 14:00 待测时段写进交接包，提醒下一班补测
        pending_ids = [item["obs_id"] for item in package["pending_periods"]]
        assert OBS_PENDING in pending_ids

    def test_manual_export_keeps_same_observation_pair(self):
        result = _export(VOYAGE_ID, [OBS_0830])
        assert result["ok"] is True
        evidence = result["package"]["evidence_ids"]
        assert evidence == [OBS_0830]

    def test_repeat_export_same_version_single_result(self):
        first = _export(VOYAGE_ID, [OBS_0830])
        second = _export(VOYAGE_ID, [OBS_0830])
        assert first["package"]["package_id"] == second["package"]["package_id"]
        assert first["package"]["version"] == second["package"]["version"]
        assert "复用相同版本" in second["message"]

        # 自动选取与手动选取证据组相同（08:30 一组风速风向），同样只认一份
        auto = _export(VOYAGE_ID)
        assert auto["package"]["package_id"] == first["package"]["package_id"]

        summary = client.get(f"/api/research_voyage/{VOYAGE_ID}/handover").json()
        assert len(summary["packages"]) == 1
        # 三次导出请求都挂在同一份交接结果上
        assert summary["packages"][0]["request_ids"] == [1, 2, 3]

    def test_downloaded_file_checksum_verifies_by_content(self):
        created = _export(VOYAGE_ID, [OBS_0830])
        package_id = created["package"]["package_id"]

        resp = client.get(
            f"/api/research_voyage/{VOYAGE_ID}/handover/packages/{package_id}/download"
        )
        assert resp.status_code == 200
        content = resp.text
        assert "海况交接包" in content
        assert "verdict,可以出航" in content

        marker = f"{CHECKSUM_MARKER}"
        assert marker in content
        payload, checksum_line = content.rsplit(marker, 1)
        checksum = checksum_line.strip()
        assert hashlib.sha256(payload.encode("utf-8")).hexdigest() == checksum

        # 文件里的证据可按编号逐项复核
        reader = csv.DictReader(io.StringIO(_section(content, "evidence")))
        rows = list(reader)
        assert len(rows) == 1
        assert int(rows[0]["obs_id"]) == OBS_0830
        assert rows[0]["风速读数"] == "6.2"
        assert rows[0]["风向数据"] == "东南风"

    def test_verify_endpoint_recomputes_checksum_and_evidence(self):
        created = _export(VOYAGE_ID, [OBS_0830])
        package_id = created["package"]["package_id"]
        resp = client.get(
            f"/api/research_voyage/{VOYAGE_ID}/handover/packages/{package_id}"
        )
        data = resp.json()
        assert data["valid"] is True
        assert data["checksum_ok"] is True
        assert data["evidence_ok"] is True
        assert data["need_refetch"] is False


class TestConfirmVoyage:
    """出航确认的强制依据与来源留痕。"""

    def test_confirm_without_package_rejected(self):
        resp = client.post(
            f"/api/research_voyage/{VOYAGE_ID}/actions",
            json={"action": "确认出航"},
        )
        data = resp.json()
        assert data["ok"] is False
        assert "必须随附海况交接包编号" in data["message"]

    def test_confirm_with_unknown_package_rejected(self):
        resp = client.post(
            f"/api/research_voyage/{VOYAGE_ID}/actions",
            json={"action": "确认出航", "package_id": "HP-6-999"},
        )
        assert resp.json()["ok"] is False

    def test_successful_confirm_links_evidence_and_records_source(self):
        created = _export(VOYAGE_ID, [OBS_0830])
        package_id = created["package"]["package_id"]

        resp = client.post(
            f"/api/research_voyage/{VOYAGE_ID}/actions",
            json={"action": "确认出航", "package_id": package_id},
        )
        data = resp.json()
        assert data["ok"] is True, data["message"]
        assert "实际采用来源" in data["message"]
        assert package_id in data["message"]

        voyage = client.get(f"/api/research_voyage/{VOYAGE_ID}").json()
        basis = voyage["海况交接依据"]
        assert basis["package_id"] == package_id
        assert basis["evidence_ids"] == [OBS_0830]
        assert basis["actual_source"].startswith(f"海况交接包{package_id}")
        # 档案附的是原始材料快照
        assert basis["evidence_snapshot"][0]["obs_id"] == OBS_0830
        assert basis["evidence_snapshot"][0]["风速读数"] == "6.2"

        summary = client.get(f"/api/research_voyage/{VOYAGE_ID}/handover").json()
        assert len(summary["confirmations"]) == 1
        assert summary["confirmations"][0]["actual_source"] == basis["actual_source"]

    def test_confirm_blocked_when_sea_state_severe(self):
        self._add_late_severe_obs()
        created = _export(VOYAGE_ID, [OBS_0830, OBS_SEVERE_ID])
        assert created["package"]["verdict"] == "不能出航"

        resp = client.post(
            f"/api/research_voyage/{VOYAGE_ID}/actions",
            json={"action": "确认出航", "package_id": created["package"]["package_id"]},
        )
        assert resp.json()["ok"] is False
        assert "不能继续出航" in resp.json()["message"]

    @staticmethod
    def _add_late_severe_obs() -> dict:
        rows = store.rows("meteorological_obs")
        row = {
            "id": OBS_SEVERE_ID, "status": "已同步",
            "pending": False, "abnormal": False,
            "观测站点": "黄海监测站",
            "风速读数": str(WIND_SEVERE_THRESHOLD + 1.0),
            "风向数据": "西北风", "气温读数": "12.3",
            "气压读数": "995.6", "相对湿度": "88",
            "观测时间": "2026-11-29 16:30", "备注说明": "迟到的海气记录（寒潮大风）",
        }
        rows.append(row)
        return row


class TestLateSevereRecord:
    """迟到海气记录把对应时段改为恶劣海况后的连锁处理。"""

    def test_late_severe_obs_invalidates_downloaded_package_and_requires_refetch(self):
        created = _export(VOYAGE_ID, [OBS_0830])
        package_id = created["package"]["package_id"]

        # 先成功确认出航
        ok = client.post(
            f"/api/research_voyage/{VOYAGE_ID}/actions",
            json={"action": "确认出航", "package_id": package_id},
        ).json()
        assert ok["ok"] is True

        # 迟到的恶劣海况记录进入同站同时段
        store.rows("meteorological_obs").append({
            "id": OBS_SEVERE_ID, "status": "已同步",
            "pending": False, "abnormal": False,
            "观测站点": "黄海监测站", "风速读数": "12.6",
            "风向数据": "北风", "气温读数": "11.8",
            "气压读数": "996.2", "相对湿度": "90",
            "观测时间": "2026-11-30 06:00", "备注说明": "迟到的海气记录",
        })

        summary = client.get(f"/api/research_voyage/{VOYAGE_ID}/handover").json()
        assert summary["current_verdict"] == "不能出航"
        assert summary["need_refetch"] is True
        package = summary["packages"][0]
        assert package["stale"] is True
        assert "恶劣海况" in package["stale_reason"]

        verify = client.get(
            f"/api/research_voyage/{VOYAGE_ID}/handover/packages/{package_id}"
        ).json()
        assert verify["valid"] is False
        assert verify["need_refetch"] is True

        # 旧交接包仍可查、仍可下载
        resp = client.get(
            f"/api/research_voyage/{VOYAGE_ID}/handover/packages/{package_id}/download"
        )
        assert resp.status_code == 200

    def test_confirmed_archive_keeps_original_material_and_no_writeback(self):
        created = _export(VOYAGE_ID, [OBS_0830])
        package_id = created["package"]["package_id"]
        client.post(
            f"/api/research_voyage/{VOYAGE_ID}/actions",
            json={"action": "确认出航", "package_id": package_id},
        )

        store.rows("meteorological_obs").append({
            "id": OBS_SEVERE_ID, "status": "恶劣海况",
            "pending": False, "abnormal": True,
            "观测站点": "黄海监测站", "风速读数": "15.2",
            "风向数据": "西北风", "气温读数": "10.4",
            "气压读数": "994.1", "相对湿度": "93",
            "观测时间": "2026-12-01 07:00", "备注说明": "迟到标记恶劣的海气记录",
        })

        voyage = client.get(f"/api/research_voyage/{VOYAGE_ID}").json()
        snapshot_ids = voyage["海况交接依据"]["evidence_snapshot"]
        # 档案只附原始材料：新增读数没有回写进已确认档案
        assert [item["obs_id"] for item in snapshot_ids] == [OBS_0830]
        assert all(item["obs_id"] != OBS_SEVERE_ID for item in snapshot_ids)

        # 重新取包：新版本纳入迟到记录，结论翻转为不能出航
        renewed = _export(VOYAGE_ID)
        assert renewed["ok"] is True
        assert renewed["package"]["version"] == 2
        assert renewed["package"]["verdict"] == "不能出航"
        severe_ids = [item["obs_id"] for item in renewed["package"]["severe_periods"]]
        assert OBS_SEVERE_ID in severe_ids

        # 历史版本仍可查
        summary = client.get(f"/api/research_voyage/{VOYAGE_ID}/handover").json()
        versions = [p["version"] for p in summary["packages"]]
        assert versions == [1, 2]

    def test_retry_failed_request_from_download_page_then_use_previous_handover(self):
        # 1) 先制造一次失败的交接请求（跨区域误选）
        failed = _export(VOYAGE_ID, [OBS_0830, OBS_DONGHAI])
        assert failed["ok"] is False
        request_id = failed["request"]["id"]

        # 2) 从下载页按原请求重试：误选仍在，依旧失败并再次留痕
        retry = client.post(
            f"/api/research_voyage/{VOYAGE_ID}/handover/requests/{request_id}/retry"
        ).json()
        assert retry["ok"] is False
        assert "跨区域误选已拦截" in retry["message"]

        # 3) 当前阶段办理：不指定误选观测，自动选取合法同站实测
        fixed = _export(VOYAGE_ID)
        assert fixed["ok"] is True
        package_id = fixed["package"]["package_id"]

        # 4) 回到确认出航页面，试用上一轮（同版本）交接包完成确认
        again = _export(VOYAGE_ID)
        assert again["package"]["package_id"] == package_id
        confirmed = client.post(
            f"/api/research_voyage/{VOYAGE_ID}/actions",
            json={"action": "确认出航", "package_id": package_id},
        ).json()
        assert confirmed["ok"] is True

        summary = client.get(f"/api/research_voyage/{VOYAGE_ID}/handover").json()
        # 下载页能看到失败与成功的全部请求记录
        statuses = [(r["id"], r["ok"]) for r in summary["requests"]]
        assert (request_id, False) in statuses
        assert any(ok for _, ok in statuses)


class TestGenericActionRegression:
    """路由给 run_action 增加 context 参数后，其他模块的状态动作必须照常工作。"""

    def test_meteorological_action_still_works_with_context_payload(self):
        resp = client.post(
            f"/api/meteorological_obs/{OBS_0830}/actions",
            json={"action": "标记恶劣"},
        )
        data = resp.json()
        assert data["ok"] is True
        assert data["entry"]["status"] == "恶劣海况"

    def test_voyage_non_confirm_action_still_works(self):
        # 已确认的航次可以开始执行（不需要交接包）
        created = _export(VOYAGE_ID, [OBS_0830])
        client.post(
            f"/api/research_voyage/{VOYAGE_ID}/actions",
            json={"action": "确认出航", "package_id": created["package"]["package_id"]},
        )
        resp = client.post(
            f"/api/research_voyage/{VOYAGE_ID}/actions",
            json={"action": "开始执行"},
        )
        assert resp.json()["ok"] is True
        assert resp.json()["entry"]["status"] == "执行中"


class TestFullShiftScenario:
    """完整值班剧本：预约、下载、恶劣录入与确认交错、失败重试、复用旧交接。"""

    def test_0830_booking_with_interleaved_severe_entries(self):
        # 08:30 正常风速开航预约：下载交接包并确认出航
        first = _export(VOYAGE_ID, [OBS_0830])
        assert first["ok"] is True
        first_id = first["package"]["package_id"]
        assert client.get(
            f"/api/research_voyage/{VOYAGE_ID}/handover/packages/{first_id}/download"
        ).status_code == 200
        confirmed = client.post(
            f"/api/research_voyage/{VOYAGE_ID}/actions",
            json={"action": "确认出航", "package_id": first_id},
        ).json()
        assert confirmed["ok"] is True

        # 交错一：一次失败的交接请求（跨区域误选），留在下载页待重试
        failed = _export(VOYAGE_ID, [OBS_0830, OBS_DONGHAI])
        assert failed["ok"] is False
        failed_req = failed["request"]["id"]

        # 交错二：恶劣海况录入（迟到记录，同站同时段）
        store.rows("meteorological_obs").append({
            "id": OBS_SEVERE_ID, "status": "恶劣海况",
            "pending": False, "abnormal": True,
            "观测站点": "黄海监测站", "风速读数": "13.4",
            "风向数据": "北风", "气温读数": "11.0",
            "气压读数": "995.0", "相对湿度": "91",
            "观测时间": "2026-11-30 08:30", "备注说明": "迟到的恶劣海况记录",
        })

        # 确认页要说清：本次不能继续、需要重新取包
        summary = client.get(f"/api/research_voyage/{VOYAGE_ID}/handover").json()
        assert summary["current_verdict"] == "不能出航"
        assert summary["need_refetch"] is True
        assert summary["packages"][0]["stale"] is True

        # 从下载页重试此前失败的交接请求：拦截原因依旧明确
        retried = client.post(
            f"/api/research_voyage/{VOYAGE_ID}/handover/requests/{failed_req}/retry"
        ).json()
        assert retried["ok"] is False
        assert "跨区域误选已拦截" in retried["message"]

        # 回到确认出航页面试用上一轮（旧）交接：复核不过，确认被拒
        denied = client.post(
            f"/api/research_voyage/{VOYAGE_ID}/actions",
            json={"action": "确认出航", "package_id": first_id},
        ).json()
        assert denied["ok"] is False
        assert "不能继续出航" in denied["message"]

        # 重新取包后得到含恶劣时段的新版本；旧交接仍可查
        renewed = _export(VOYAGE_ID)
        assert renewed["package"]["version"] == 2
        assert renewed["package"]["verdict"] == "不能出航"
        old = client.get(
            f"/api/research_voyage/{VOYAGE_ID}/handover/packages/{first_id}/download"
        )
        assert old.status_code == 200


class TestTamperDetection:
    """文件内容复核必须能发现被改写的交接包。"""

    def test_tampered_file_fails_checksum_verification(self):
        created = _export(VOYAGE_ID, [OBS_0830])
        package_id = created["package"]["package_id"]
        package = handover_service.get_package(VOYAGE_ID, package_id)

        original_body = package["file_body"]
        package["file_body"] = original_body.replace("6.2", "2.6")
        verify = client.get(
            f"/api/research_voyage/{VOYAGE_ID}/handover/packages/{package_id}"
        ).json()
        assert verify["checksum_ok"] is False
        assert verify["valid"] is False
        assert "重新取包" in verify["message"]

        # 内容被篡改的交接包不能用于确认出航
        denied = client.post(
            f"/api/research_voyage/{VOYAGE_ID}/actions",
            json={"action": "确认出航", "package_id": package_id},
        ).json()
        assert denied["ok"] is False


def _section(content: str, name: str) -> str:
    """从交接包文本中截取指定小节，供按文件内容复核。"""
    lines = content.splitlines()
    start = next(i for i, line in enumerate(lines) if line == f"[{name}]")
    header = lines[start + 1]
    body: list[str] = []
    for line in lines[start + 2:]:
        if line.startswith("[") or line.startswith(CHECKSUM_MARKER):
            break
        if line.strip():
            body.append(line)
    return header + "\n" + "\n".join(body) + "\n"
