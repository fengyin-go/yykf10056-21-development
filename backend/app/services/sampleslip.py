"""检测交样领域服务：交样联的到台确认、断线续办、凭回执接样办理与读数留查。

业务要点：
- 交样联记录到台状态，断线前后都能确认是否被接到台。
- 检测交样续办支持恢复原办理（续领未办）与交替补样（补交新袋），续办后取得品质检测能核验的有效交样回执。
- 品质检测凭有效交样回执接样并办理该次检测，回填烘干批次实际采用的值，并关联未采用袋的原读数和实测来源。
- 交样凭据不跨批：同号样袋不能借用其他批次的交样联。
- 同一检测额度（批次+轮次）只允许一只样袋取得本轮有效结果。
- 已实际测过的读数无论是否有效，都保留在原样袋上可查。
"""
from __future__ import annotations

from datetime import date
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class SampleslipService(BaseModuleService):
    MODULE = "sampleslip"
    ENTITY = "检测交样"
    OPERATION_TERM = "确认有效"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "批次编号", "样袋编号", "检测轮次", "交样编号", "交样方式",
        "到台状态", "实测读数", "读数来源", "回执编号", "来源交样联",
        "采用标记", "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["批次编号", "样袋编号", "检测轮次"]
    STATUS_ORDER = ["待接样", "已到台", "已取样", "已出报告", "已中断", "已拒绝", "已作废", "有效确认"]
    ACTION_RULES = {
        "确认到台": "已到台",
        "剪封取样": "已取样",
        "提交报告": "已出报告",
        "确认有效": "有效确认",
        "标记中断": "已中断",
        "拒绝放行": "已拒绝",
        "作废交样": "已作废",
    }
    NEGATIVE_ACTIONS = ["拒绝放行", "作废交样"]
    TERMINAL_STATUSES = {"有效确认", "已拒绝", "已作废"}
    ACTION_FROM = {
        "确认到台": {"待接样"},
        "剪封取样": {"已到台"},
        "提交报告": {"已取样"},
        "确认有效": {"已出报告"},
        "标记中断": {"待接样", "已到台", "已取样", "已出报告"},
        "拒绝放行": {"待接样", "已到台", "已取样", "已出报告", "已中断"},
        "作废交样": {"待接样", "已中断"},
    }
    NEXT_STEPS = {
        "待接样": ["确认到台"],
        "已到台": ["剪封取样"],
        "已取样": ["提交报告"],
        "已出报告": ["确认有效"],
        "已中断": ["检测交样续办（恢复原办理或交替补样）"],
    }

    # ---- 登记 ----

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        batch_code = str(values.get("批次编号") or "").strip()
        bag_no = str(values.get("样袋编号") or "").strip()
        round_name = str(values.get("检测轮次") or "").strip()
        if batch_code and bag_no and round_name and self._find_slip(batch_code, bag_no, round_name):
            return None, [f"批次{batch_code}的{bag_no}号样袋在{round_name}已有交样联，不能重复交样"]
        entry, missing = super()._create_entry(values)
        if entry is None:
            return None, missing
        if not str(entry.get("交样编号") or "").strip():
            entry["交样编号"] = f"SLIP-{entry['id']:04d}"
        if not str(entry.get("回执编号") or "").strip():
            entry["回执编号"] = f"RCPT-{entry['id']:04d}"
        if not str(entry.get("登记编号") or "").strip():
            entry["登记编号"] = entry["交样编号"]
        entry["交样方式"] = str(entry.get("交样方式") or "").strip() or "原办理"
        entry["到台状态"] = str(entry.get("到台状态") or "").strip() or "未确认"
        entry["采用标记"] = str(entry.get("采用标记") or "").strip() or "待定"
        return entry, []

    # ---- 动作（状态流转带守卫） ----

    def run_action(self, entry_id: int, action: str, remark: str | None = None) -> tuple[dict[str, Any] | None, str]:
        with store.edit(self.MODULE):
            entry, message = self._run_action(entry_id, action, remark)
            adopted = (
                entry is not None and action == "确认有效" and entry.get("status") == "有效确认"
            )
            snapshot = dict(entry) if adopted else None
        if snapshot:
            self._apply_adoption(snapshot)
        return entry, message

    def _run_action(self, entry_id: int, action: str, remark: str | None = None) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        if entry.get("status") not in self.ACTION_FROM.get(action, set()):
            return None, f"交样联{entry.get('交样编号')}当前状态为「{entry.get('status')}」，不能执行「{action}」"
        if action == "确认到台":
            entry["到台状态"] = "已到台"
        elif action == "提交报告":
            reading = (remark or "").strip()
            if reading:
                entry["实测读数"] = reading
                if not str(entry.get("读数来源") or "").strip():
                    entry["读数来源"] = str(entry.get("负责人") or "").strip() or "检测台"
            if not str(entry.get("实测读数") or "").strip():
                return None, "提交报告需要实测读数（请在备注中填写实测读数）"
        elif action == "标记中断":
            entry["中断前状态"] = entry.get("status")
        elif action == "确认有效":
            decider = self._round_decided_by(entry)
            if decider is not None:
                # 同一检测额度只允许一只样袋取得本轮有效结果：
                # 被拒绝的一份记为已拒绝，资格保留来源，实测读数留在原样袋。
                entry["status"] = "已拒绝"
                entry["采用标记"] = "未采用"
                entry["pending"] = False
                entry["abnormal"] = True
                return None, (
                    f"同一检测额度只允许一只样袋取得本轮有效结果：本轮有效结果已由样袋"
                    f"{decider.get('样袋编号')}（{decider.get('交样编号')}）取得，"
                    f"交样联{entry.get('交样编号')}记为已拒绝，实测读数保留在原样袋"
                )
            if not str(entry.get("实测读数") or "").strip():
                return None, "确认有效需要先有实测读数"
            entry["采用标记"] = "采用"
            for other in self._round_slips(entry):
                if other["id"] != entry["id"] and other.get("采用标记") != "采用":
                    other["采用标记"] = "未采用"
        entry["status"] = target
        entry["pending"] = target not in self.TERMINAL_STATUSES
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"

    # ---- 检测交样续办 ----

    def resume_submission(
        self,
        batch_code: str,
        bag_no: str,
        round_name: str,
        mode: str,
        new_bag_no: str | None = None,
        operator: str | None = None,
    ) -> dict[str, Any]:
        """断线恢复后的检测交样续办：恢复原办理（续领未办）或交替补样（补交新袋）。"""
        batch_code = batch_code.strip()
        bag_no = bag_no.strip()
        round_name = round_name.strip()
        mode = mode.strip()
        if not batch_code or not bag_no or not round_name:
            return {"ok": False, "error": "续办需要批次编号、样袋编号和检测轮次"}
        with store.edit(self.MODULE):
            slip = self._find_slip(batch_code, bag_no, round_name)
            if slip is None:
                return {
                    "ok": False,
                    "error": f"批次{batch_code}的{bag_no}号样袋在{round_name}没有交样联，"
                             "交样凭据不跨批，不能借用其他批次的交样联续办",
                }
            if mode == "恢复原办理":
                if slip.get("status") == "已中断":
                    slip["status"] = (
                        slip.pop("中断前状态", None)
                        or ("已到台" if slip.get("到台状态") == "已到台" else "待接样")
                    )
                    slip["pending"] = True
                    slip["abnormal"] = False
                self._ensure_receipt(slip)
                return {
                    "ok": True,
                    "续办类型": "续领未办",
                    "slip": dict(slip),
                    "回执编号": slip["回执编号"],
                    "message": f"已恢复原办理（续领未办）：交样联{slip['交样编号']}当前状态"
                               f"「{slip['status']}」，回执{slip['回执编号']}可交品质检测核验",
                }
            if mode == "交替补样":
                new_bag = (new_bag_no or "").strip()
                if not new_bag:
                    return {"ok": False, "error": "交替补样需要填写新样袋编号"}
                if new_bag == bag_no:
                    return {"ok": False, "error": "交替补样必须更换样袋编号，同袋续办请选择恢复原办理"}
                decider = next((s for s in self._round_slips(slip) if s.get("status") == "有效确认"), None)
                if decider is not None:
                    return {"ok": False, "error": f"本轮检测额度已由样袋{decider.get('样袋编号')}取得有效结果，无需交替补样"}
                if self._find_slip(batch_code, new_bag, round_name):
                    return {"ok": False, "error": f"{new_bag}号样袋在本轮已有交样联，不能重复补样"}
                rows = store.rows(self.MODULE)
                new_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
                new_slip = {
                    "id": new_id,
                    "批次编号": batch_code,
                    "样袋编号": new_bag,
                    "检测轮次": round_name,
                    "交样编号": f"SLIP-{new_id:04d}",
                    "交样方式": "交替补样",
                    "到台状态": "未确认",
                    "实测读数": "",
                    "读数来源": "",
                    "回执编号": f"RCPT-{new_id:04d}",
                    "来源交样联": slip.get("交样编号"),
                    "采用标记": "待定",
                    "登记编号": f"SLIP-{new_id:04d}",
                    "负责人": (operator or "").strip() or str(slip.get("负责人") or ""),
                    "生效版本": str(slip.get("生效版本") or ""),
                    "备注说明": f"断线补样，接替交样联{slip.get('交样编号')}",
                    "status": "待接样",
                    "pending": True,
                    "abnormal": False,
                }
                rows.append(new_slip)
                return {
                    "ok": True,
                    "续办类型": "补交新袋",
                    "slip": dict(new_slip),
                    "来源交样联": slip.get("交样编号"),
                    "回执编号": new_slip["回执编号"],
                    "message": f"已补交新袋（补交新袋）：新交样联{new_slip['交样编号']}接替"
                               f"{slip.get('交样编号')}，回执{new_slip['回执编号']}可交品质检测核验",
                }
            return {"ok": False, "error": f"未知续办方式：{mode}（可选：恢复原办理 / 交替补样）"}

    # ---- 品质检测凭有效交样回执接样并办理该次检测 ----

    def process_quality_test(
        self,
        receipt_no: str,
        reading: str,
        source: str | None = None,
        batch_code: str | None = None,
    ) -> dict[str, Any]:
        receipt_no = receipt_no.strip()
        reading = reading.strip()
        if not receipt_no or not reading:
            return {"ok": False, "error": "办理检测需要回执编号和实测读数"}
        followup: tuple[str, str] | None = None
        with store.edit(self.MODULE):
            slip = next(
                (row for row in store.rows(self.MODULE) if str(row.get("回执编号") or "") == receipt_no),
                None,
            )
            if slip is None:
                return {"ok": False, "error": f"交样回执{receipt_no}无效，品质检测无法核验"}
            if batch_code and str(slip.get("批次编号") or "") != batch_code.strip():
                return {
                    "ok": False,
                    "error": f"交样凭据不跨批：回执{receipt_no}属于批次{slip.get('批次编号')}，"
                             f"不能用于批次{batch_code.strip()}的同号样品",
                }
            status = slip.get("status")
            if status in ("已中断", "已作废"):
                return {"ok": False, "error": f"交样联{slip.get('交样编号')}状态为「{status}」，回执不能核验，请先办理检测交样续办"}
            if status == "已拒绝":
                return {"ok": False, "error": f"交样联{slip.get('交样编号')}已被拒绝，本轮有效结果已定"}
            if status == "有效确认":
                return {"ok": False, "error": f"交样联{slip.get('交样编号')}已完成有效确认，请勿重复办理"}
            # 凭有效交样回执接样：到台状态一并确认
            slip["到台状态"] = "已到台"
            # 办理该次检测：实测读数与实测来源留在原样袋上
            slip["实测读数"] = reading
            slip["读数来源"] = (source or "").strip() or str(slip.get("读数来源") or "").strip() or "检测台"
            decider = self._round_decided_by(slip)
            adopted = decider is None
            if adopted:
                slip["status"] = "有效确认"
                slip["采用标记"] = "采用"
                slip["pending"] = False
                slip["abnormal"] = False
                for other in self._round_slips(slip):
                    if other["id"] != slip["id"] and other.get("采用标记") != "采用":
                        other["采用标记"] = "未采用"
                message = "已接样并办理该次检测，本袋结果作为本轮有效结果"
            else:
                # 额度已被同轮其他样袋取得：记为已拒绝，资格保留来源，读数留查
                slip["status"] = "已拒绝"
                slip["采用标记"] = "未采用"
                slip["pending"] = False
                slip["abnormal"] = True
                message = (
                    f"本轮有效结果已由样袋{decider.get('样袋编号')}（{decider.get('交样编号')}）取得，"
                    f"本袋记为已拒绝，实测读数仍按原样袋保留"
                )
            result = {
                "ok": True,
                "交样编号": slip.get("交样编号"),
                "批次编号": slip.get("批次编号"),
                "样袋编号": slip.get("样袋编号"),
                "检测轮次": slip.get("检测轮次"),
                "实测读数": slip.get("实测读数"),
                "读数来源": slip.get("读数来源"),
                "采用": adopted,
                "status": slip.get("status"),
                "message": message,
            }
            followup = (str(slip.get("批次编号") or ""), str(slip.get("检测轮次") or ""))
            snapshot = dict(slip)
        # 跨模块回填与关联在各自事务里完成
        if adopted:
            self._apply_adoption(snapshot)
        elif followup:
            # 被拒绝的一份：读数关联到本轮检测记录，资格保留来源
            self._sync_quality_record(*followup)
        if followup:
            result["未采用袋"] = self._not_adopted_readings(*followup)
        return result

    # ---- 核查与读数留查 ----

    def check_round(self, batch_code: str, bag_no: str, round_name: str | None = None) -> dict[str, Any]:
        """烘干员打开原交样联核查：哪份可以放行、每份还需办什么。"""
        slip = self._find_slip(batch_code.strip(), bag_no.strip(), (round_name or "").strip() or None)
        if slip is None:
            return {
                "ok": False,
                "error": f"批次{batch_code}的{bag_no}号样袋没有交样联，交样凭据不跨批",
            }
        return self._round_report(slip)

    def round_of_slip(self, slip_id: int) -> dict[str, Any]:
        slip = store.find(self.MODULE, slip_id)
        if slip is None:
            return {"ok": False, "error": f"检测交样 {slip_id} 不存在或已归档"}
        return self._round_report(slip)

    def reading_of(self, batch_code: str, bag_no: str) -> dict[str, Any]:
        """按原样袋查实测读数：已实际测过的读数无论是否有效都能查回。"""
        batch_code = batch_code.strip()
        bag_no = bag_no.strip()
        slips = [
            row for row in store.rows(self.MODULE)
            if str(row.get("批次编号") or "") == batch_code and str(row.get("样袋编号") or "") == bag_no
        ]
        if not slips:
            return {
                "ok": False,
                "error": f"批次{batch_code}的{bag_no}号样袋没有交样记录，交样凭据不跨批",
            }
        readings = [
            {
                "检测轮次": s.get("检测轮次"),
                "交样编号": s.get("交样编号"),
                "实测读数": s.get("实测读数"),
                "读数来源": s.get("读数来源"),
                "status": s.get("status"),
                "采用标记": s.get("采用标记"),
            }
            for s in slips
        ]
        latest = next((r for r in reversed(readings) if str(r["实测读数"] or "").strip()), None)
        return {
            "ok": True,
            "批次编号": batch_code,
            "样袋编号": bag_no,
            "实测读数": (latest or {}).get("实测读数", ""),
            "读数来源": (latest or {}).get("读数来源", ""),
            "读数": readings,
        }

    def slips_for_batch(self, batch_id: int) -> dict[str, Any]:
        """烘干批次 → 该批次的全部交样联。"""
        batch = store.find("drying", batch_id)
        if not batch:
            return {"ok": False, "error": f"烘干批次 {batch_id} 不存在"}
        code = str(batch.get("批次编号") or "")
        slips = [
            self._brief(row) for row in store.rows(self.MODULE)
            if str(row.get("批次编号") or "") == code
        ]
        return {
            "ok": True,
            "批次编号": code,
            "水分率": batch.get("水分率"),
            "交样联": slips,
            "count": len(slips),
        }

    # ---- 内部工具 ----

    def _find_slip(self, batch_code: str, bag_no: str, round_name: str | None = None) -> dict[str, Any] | None:
        matches = [
            row for row in store.rows(self.MODULE)
            if str(row.get("批次编号") or "") == batch_code
            and str(row.get("样袋编号") or "") == bag_no
            and (round_name is None or str(row.get("检测轮次") or "") == round_name)
        ]
        return matches[-1] if matches else None

    def _round_slips(self, slip: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            row for row in store.rows(self.MODULE)
            if str(row.get("批次编号") or "") == str(slip.get("批次编号") or "")
            and str(row.get("检测轮次") or "") == str(slip.get("检测轮次") or "")
        ]

    def _round_decided_by(self, slip: dict[str, Any]) -> dict[str, Any] | None:
        return next(
            (row for row in self._round_slips(slip)
             if row["id"] != slip["id"] and row.get("status") == "有效确认"),
            None,
        )

    @staticmethod
    def _ensure_receipt(slip: dict[str, Any]) -> None:
        if not str(slip.get("回执编号") or "").strip():
            slip["回执编号"] = f"RCPT-{int(slip['id']):04d}"

    def _brief(self, slip: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": slip.get("id"),
            "交样编号": slip.get("交样编号"),
            "批次编号": slip.get("批次编号"),
            "样袋编号": slip.get("样袋编号"),
            "检测轮次": slip.get("检测轮次"),
            "交样方式": slip.get("交样方式"),
            "到台状态": slip.get("到台状态"),
            "实测读数": slip.get("实测读数"),
            "读数来源": slip.get("读数来源"),
            "回执编号": slip.get("回执编号"),
            "来源交样联": slip.get("来源交样联"),
            "采用标记": slip.get("采用标记"),
            "status": slip.get("status"),
        }

    def _round_report(self, slip: dict[str, Any]) -> dict[str, Any]:
        round_slips = self._round_slips(slip)
        decided = next((s for s in round_slips if s.get("status") == "有效确认"), None)
        items = []
        todo = []
        hints = []
        for s in round_slips:
            steps = list(self.NEXT_STEPS.get(s.get("status"), []))
            item = self._brief(s)
            item["可放行"] = s.get("status") == "有效确认"
            item["待办"] = steps
            items.append(item)
            if steps:
                todo.append(f"样袋{s.get('样袋编号')}（{s.get('交样编号')}）：{'、'.join(steps)}")
            if s.get("status") == "已中断":
                hints.append(f"样袋{s.get('样袋编号')}（{s.get('交样编号')}）中断未办，可续领未办恢复原办理")
            if s.get("交样方式") == "交替补样":
                hints.append(f"样袋{s.get('样袋编号')}（{s.get('交样编号')}）为补交新袋，来源{s.get('来源交样联')}")
        return {
            "ok": True,
            "批次编号": slip.get("批次编号"),
            "检测轮次": slip.get("检测轮次"),
            "原交样联": slip.get("交样编号"),
            "可放行样袋": decided.get("样袋编号") if decided else None,
            "本轮交样": items,
            "还需办理": todo,
            "续办提示": hints,
            "message": (
                f"本轮有效结果已由样袋{decided.get('样袋编号')}取得，可放行"
                if decided else "本轮尚无有效结果，按待办继续办理"
            ),
        }

    def _not_adopted_readings(self, batch_code: str, round_name: str) -> list[dict[str, Any]]:
        return [
            {
                "样袋编号": s.get("样袋编号"),
                "交样编号": s.get("交样编号"),
                "实测读数": s.get("实测读数"),
                "读数来源": s.get("读数来源"),
                "status": s.get("status"),
            }
            for s in store.rows(self.MODULE)
            if str(s.get("批次编号") or "") == batch_code
            and str(s.get("检测轮次") or "") == round_name
            and s.get("采用标记") == "未采用"
            and str(s.get("实测读数") or "").strip()
        ]

    def _apply_adoption(self, slip: dict[str, Any]) -> None:
        """回填烘干批次实际采用的值，并把本轮检测写入品质检测记录。"""
        batch_code = str(slip.get("批次编号") or "")
        reading = str(slip.get("实测读数") or "")
        if not batch_code:
            return
        with store.edit("drying"):
            for row in store.rows("drying"):
                if str(row.get("批次编号") or "") == batch_code:
                    row["水分率"] = reading
        self._sync_quality_record(batch_code, str(slip.get("检测轮次") or ""))

    def _sync_quality_record(self, batch_code: str, round_name: str) -> None:
        """品质检测记录：登记本轮检测，关联未采用袋的原读数和实测来源。"""
        slips = [
            row for row in store.rows(self.MODULE)
            if str(row.get("批次编号") or "") == batch_code
            and str(row.get("检测轮次") or "") == round_name
        ]
        adopted = next((s for s in slips if s.get("status") == "有效确认"), None)
        measured = [s for s in slips if str(s.get("实测读数") or "").strip()]
        if adopted is None and not measured:
            return
        others = [s for s in measured if adopted is None or s.get("id") != adopted.get("id")]
        with store.edit("quality"):
            rows = store.rows("quality")
            reg = f"{batch_code}/{round_name}"
            rec = next((q for q in rows if str(q.get("登记编号") or "") == reg), None)
            if rec is None:
                rec = {
                    "id": max((int(q.get("id", 0)) for q in rows), default=0) + 1,
                    "检测日期": date.today().isoformat(),
                    "样本编号": "",
                    "检测项目": "水分率检测",
                    "检测结果": "",
                    "登记编号": reg,
                    "负责人": "",
                    "生效版本": "",
                    "备注说明": "",
                    "status": "已确认",
                    "pending": False,
                    "abnormal": False,
                }
                rows.append(rec)
            if adopted is not None:
                rec["样本编号"] = str(adopted.get("样袋编号") or "")
                rec["检测结果"] = str(adopted.get("实测读数") or "")
                rec["负责人"] = str(adopted.get("读数来源") or "") or str(rec.get("负责人") or "")
            parts = []
            if adopted is not None:
                parts.append(f"采用样袋{adopted.get('样袋编号')}实测{adopted.get('实测读数')}（{adopted.get('交样编号')}）")
            for s in others:
                parts.append(
                    f"未采用样袋{s.get('样袋编号')}原读数{s.get('实测读数')}"
                    f"（实测来源：{s.get('读数来源') or '未登记'}，{s.get('交样编号')}）"
                )
            rec["备注说明"] = "；".join(parts)
