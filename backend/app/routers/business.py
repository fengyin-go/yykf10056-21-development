"""跨模块业务链路 API：串联多个农事领域服务。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query

from app.services import SERVICES

router = APIRouter(prefix="/api/business", tags=["跨模块业务"])


@router.get("/field-soil/{field_id}")
def field_to_soil(field_id: int):
    """地块登记 → 土壤检测匹配"""
    svc = SERVICES.get("field")
    if not svc:
        raise HTTPException(500, "field 服务未就绪")
    result = svc.match_soil_data(field_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "匹配失败"))
    return result


@router.get("/field-water/{field_id}")
def field_water_sources(field_id: int):
    """地块 → 灌溉水源匹配"""
    svc = SERVICES.get("field")
    if not svc:
        raise HTTPException(500, "field 服务未就绪")
    result = svc.match_water_sources(field_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "匹配失败"))
    return result


@router.get("/seed-seaplan/{seed_id}")
def seed_to_seasonplan(seed_id: int):
    """种子选型 → 种植计划关联"""
    svc = SERVICES.get("seed")
    if not svc:
        raise HTTPException(500, "seed 服务未就绪")
    result = svc.relate_seasonplan(seed_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "关联失败"))
    return result


@router.get("/fertilize-quality/{fertilize_id}")
def fertilize_to_quality(fertilize_id: int):
    """施肥执行 → 质检建议"""
    svc = SERVICES.get("fertilize")
    if not svc:
        raise HTTPException(500, "fertilize 服务未就绪")
    result = svc.suggest_quality_check(fertilize_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "生成失败"))
    return result


@router.get("/pesticide-quality/{pesticide_id}")
def pesticide_to_quality(pesticide_id: int):
    """农药喷洒 → 药残检测建议"""
    svc = SERVICES.get("pesticide")
    if not svc:
        raise HTTPException(500, "pesticide 服务未就绪")
    result = svc.suggest_residue_check(pesticide_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "生成失败"))
    return result


@router.get("/harvest-storage/{harvest_id}")
def harvest_to_storage(harvest_id: int):
    """收割完成 → 仓储入库建议"""
    svc = SERVICES.get("harvest")
    if not svc:
        raise HTTPException(500, "harvest 服务未就绪")
    result = svc.to_storage_entry(harvest_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "生成失败"))
    return result


@router.get("/drying-quality/{batch_id}")
def drying_to_quality(batch_id: int):
    """烘干完成 → 水分质检建议"""
    svc = SERVICES.get("drying")
    if not svc:
        raise HTTPException(500, "drying 服务未就绪")
    result = svc.suggest_moisture_check(batch_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "生成失败"))
    return result


@router.post("/sample-slip-resume")
def sample_slip_resume(payload: dict[str, Any] = Body(default_factory=dict)):
    """检测交样续办：断线恢复后恢复原办理（续领未办）或交替补样（补交新袋）。"""
    svc = SERVICES.get("sampleslip")
    if not svc:
        raise HTTPException(500, "sampleslip 服务未就绪")
    result = svc.resume_submission(
        batch_code=str(payload.get("批次编号") or ""),
        bag_no=str(payload.get("样袋编号") or ""),
        round_name=str(payload.get("检测轮次") or "") or "第1轮",
        mode=str(payload.get("续办方式") or ""),
        new_bag_no=payload.get("新样袋编号"),
        operator=payload.get("负责人"),
    )
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "续办失败"))
    return result


@router.post("/quality-sample-process")
def quality_sample_process(payload: dict[str, Any] = Body(default_factory=dict)):
    """品质检测凭有效交样回执接样并办理该次检测：回填批次采用值并关联未采用袋。"""
    svc = SERVICES.get("sampleslip")
    if not svc:
        raise HTTPException(500, "sampleslip 服务未就绪")
    result = svc.process_quality_test(
        receipt_no=str(payload.get("回执编号") or ""),
        reading=str(payload.get("实测读数") or ""),
        source=payload.get("读数来源"),
        batch_code=payload.get("批次编号"),
    )
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "办理失败"))
    return result


@router.get("/sample-slip-check/{batch_code}/{bag_no}")
def sample_slip_check(
    batch_code: str,
    bag_no: str,
    round_name: str | None = Query(default=None, alias="检测轮次"),
):
    """烘干员打开原交样联核查：哪份可以放行、每份还需办什么。"""
    svc = SERVICES.get("sampleslip")
    if not svc:
        raise HTTPException(500, "sampleslip 服务未就绪")
    result = svc.check_round(batch_code, bag_no, round_name)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "核查失败"))
    return result


@router.get("/sample-slip-reading/{batch_code}/{bag_no}")
def sample_slip_reading(batch_code: str, bag_no: str):
    """按原样袋查实测读数：已测过的读数无论是否有效都能查回。"""
    svc = SERVICES.get("sampleslip")
    if not svc:
        raise HTTPException(500, "sampleslip 服务未就绪")
    result = svc.reading_of(batch_code, bag_no)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "查询失败"))
    return result


@router.get("/drying-sample-slips/{batch_id}")
def drying_sample_slips(batch_id: int):
    """烘干批次 → 该批次的全部交样联。"""
    svc = SERVICES.get("sampleslip")
    if not svc:
        raise HTTPException(500, "sampleslip 服务未就绪")
    result = svc.slips_for_batch(batch_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "查询失败"))
    return result


@router.get("/sample-slip-round/{slip_id}")
def sample_slip_round(slip_id: int):
    """交样联 → 同轮全部交样联核查。"""
    svc = SERVICES.get("sampleslip")
    if not svc:
        raise HTTPException(500, "sampleslip 服务未就绪")
    result = svc.round_of_slip(slip_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "核查失败"))
    return result


@router.get("/task-machine/{task_id}")
def task_to_machine(task_id: int):
    """任务调度 → 农机调配"""
    svc = SERVICES.get("task")
    if not svc:
        raise HTTPException(500, "task 服务未就绪")
    result = svc.match_machine(task_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "匹配失败"))
    return result


@router.get("/change-hold-plan")
def change_hold_plan():
    """变更签收 → 种植计划 action_hold 阻塞检查"""
    svc = SERVICES.get("change")
    if not svc:
        raise HTTPException(500, "change 服务未就绪")
    return svc.check_hold_plan()


@router.get("/progress-dashboard")
def progress_dashboard():
    """进度看板 → 汇总所有模块状态"""
    svc = SERVICES.get("progress")
    if not svc:
        raise HTTPException(500, "progress 服务未就绪")
    return svc.aggregate_all_modules()


@router.get("/handover-freeze")
def handover_freeze():
    """农事交接 → 冻结未完成项"""
    svc = SERVICES.get("handover")
    if not svc:
        raise HTTPException(500, "handover 服务未就绪")
    return svc.freeze_incomplete()