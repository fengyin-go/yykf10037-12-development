"""灾民安置·离场流转路由。

只做参数绑定与结果包装，全部业务判断在 EvacuationService 内完成，
与通用资源路由（/api/{module}）分离，避免动态路径冲突。
"""
from __future__ import annotations

from fastapi import APIRouter, Query

from app.evac_schemas import (
    CloseSitePayload,
    EvacRegisterPayload,
    EvacResult,
    ExitConfirmPayload,
    HandoffPayload,
    ReadmitPayload,
    TransferAcceptPayload,
    TransferRequestPayload,
    WaitlistAdmitPayload,
)
from app.services.evacuation import EvacError, evacuation_service

router = APIRouter(prefix="/api/evacuation", tags=["灾民安置·离场流转"])


def _ok(message: str, data) -> EvacResult:
    return EvacResult(ok=True, message=message, data=data)


def _fail(error: EvacError) -> EvacResult:
    # 业务冲突统一 200 包体返回 ok=False，保持与动作接口 {ok,message} 约定一致，
    # 前端按 ok 分支提示，不抛整页错误。
    return EvacResult(ok=False, message=str(error), data=None)


# ----------------------------------------------------------------------
# 查询：安置列表 / 核销单 / 床位看板 / 候补 / 台账
# ----------------------------------------------------------------------
@router.get("/families", response_model=EvacResult)
def list_families(affiliate_id: int | None = Query(default=None)) -> EvacResult:
    return _ok("家庭列表", evacuation_service.list_families(affiliate_id))


@router.get("/families/{family_id}", response_model=EvacResult)
def family_detail(family_id: int) -> EvacResult:
    try:
        return _ok("家庭离场明细", evacuation_service.family_detail(family_id))
    except EvacError as error:
        return _fail(error)


@router.get("/orders", response_model=EvacResult)
def list_orders(status: str | None = Query(default=None)) -> EvacResult:
    return _ok("离场核销单列表", evacuation_service.list_orders(status))


@router.get("/orders/{order_id}", response_model=EvacResult)
def order_detail(order_id: int) -> EvacResult:
    try:
        return _ok("核销单明细（含逐人退床凭据）", evacuation_service.order_detail(order_id))
    except EvacError as error:
        return _fail(error)


@router.get("/beds", response_model=EvacResult)
def bed_board(affiliate_id: int | None = Query(default=None)) -> EvacResult:
    return _ok("床位看板", evacuation_service.bed_board(affiliate_id))


@router.get("/waitlist", response_model=EvacResult)
def waitlist(affiliate_id: int | None = Query(default=None)) -> EvacResult:
    return _ok("候补家庭队列", evacuation_service.waitlist(affiliate_id))


@router.get("/bed-events", response_model=EvacResult)
def bed_events(bed_no: str | None = Query(default=None)) -> EvacResult:
    return _ok("床位事件台账", evacuation_service.bed_events(bed_no))


@router.get("/released-count", response_model=EvacResult)
def released_count(order_no: str | None = Query(default=None)) -> EvacResult:
    count = evacuation_service.released_bed_count(order_no)
    return _ok("实际释放床数", {"released_bed_count": count, "order_no": order_no})


# ----------------------------------------------------------------------
# 流转第一步：登记拟撤离
# ----------------------------------------------------------------------
@router.post("/families/{family_id}/register", response_model=EvacResult)
def register_evacuation(family_id: int, payload: EvacRegisterPayload) -> EvacResult:
    try:
        family = evacuation_service.register_evacuation(
            family_id,
            operator=payload.operator,
            registered_at=payload.registered_at,
            remark=payload.remark or "",
        )
        return _ok("已登记拟撤离", family)
    except EvacError as error:
        return _fail(error)


# ----------------------------------------------------------------------
# 流转第二步：现场确认退床（生成/续办核销单，逐人释放床位，幂等）
# ----------------------------------------------------------------------
@router.post("/exit-confirm", response_model=EvacResult)
def confirm_exit(payload: ExitConfirmPayload) -> EvacResult:
    try:
        result = evacuation_service.confirm_exit(
            family_id=payload.family_id,
            member_id=payload.member_id,
            operator=payload.operator,
            occurred_at=payload.occurred_at,
            expected_version=payload.expected_version,
            remark=payload.remark or "",
        )
        return _ok(str(result.get("message", "离场确认完成")), result)
    except EvacError as error:
        return _fail(error)


# ----------------------------------------------------------------------
# 换班交接：恢复原核销单继续处理未离场人员
# ----------------------------------------------------------------------
@router.post("/orders/{order_id}/handoff", response_model=EvacResult)
def handoff(order_id: int, payload: HandoffPayload) -> EvacResult:
    try:
        result = evacuation_service.handoff(
            order_id,
            next_operator=payload.next_operator,
            at=payload.occurred_at,
        )
        return _ok(str(result["message"]), result)
    except EvacError as error:
        return _fail(error)


# ----------------------------------------------------------------------
# 候补家庭入住：只分配实际释放的床位
# ----------------------------------------------------------------------
@router.post("/waitlist/{family_id}/admit", response_model=EvacResult)
def admit_waitlist(family_id: int, payload: WaitlistAdmitPayload) -> EvacResult:
    try:
        result = evacuation_service.admit_waitlist(
            family_id,
            operator=payload.operator,
            occurred_at=payload.occurred_at,
            remark=payload.remark or "",
        )
        return _ok(str(result["message"]), result)
    except EvacError as error:
        return _fail(error)


# ----------------------------------------------------------------------
# 返住：保留旧离场凭据，旧床被占则另行分配
# ----------------------------------------------------------------------
@router.post("/readmit", response_model=EvacResult)
def readmit_member(payload: ReadmitPayload) -> EvacResult:
    try:
        result = evacuation_service.readmit_member(
            original_member_id=payload.original_member_id,
            operator=payload.operator,
            occurred_at=payload.occurred_at,
            reason=payload.reason,
            remark=payload.remark or "",
        )
        return _ok(str(result["message"]), result)
    except EvacError as error:
        return _fail(error)


@router.get("/readmissions", response_model=EvacResult)
def list_readmissions() -> EvacResult:
    from app.store import store

    return _ok("返住登记记录", store.evac_rows("evac_readmissions"))


# ----------------------------------------------------------------------
# 场所关闭：移交申请 → 接收结果 → 关闭
# ----------------------------------------------------------------------
@router.post("/sites/{affiliate_id}/transfer-request", response_model=EvacResult)
def request_transfer(affiliate_id: int, payload: TransferRequestPayload) -> EvacResult:
    try:
        transfer = evacuation_service.request_transfer(
            affiliate_id=affiliate_id,
            target_shelter_id=payload.target_shelter_id,
            operator=payload.operator,
            occurred_at=payload.occurred_at,
            headcount=payload.headcount,
            remark=payload.remark or "",
        )
        return _ok("移交申请已发送，等待接收场所确认", transfer)
    except EvacError as error:
        return _fail(error)


@router.post("/transfers/{transfer_id}/accept", response_model=EvacResult)
def accept_transfer(transfer_id: int, payload: TransferAcceptPayload) -> EvacResult:
    try:
        transfer = evacuation_service.accept_transfer(
            transfer_id,
            accept_operator=payload.accept_operator,
            occurred_at=payload.occurred_at,
        )
        return _ok("已取得接收结果", transfer)
    except EvacError as error:
        return _fail(error)


@router.post("/sites/{affiliate_id}/close", response_model=EvacResult)
def close_site(affiliate_id: int, payload: CloseSitePayload) -> EvacResult:
    try:
        result = evacuation_service.close_site(
            affiliate_id,
            operator=payload.operator,
            occurred_at=payload.occurred_at,
            transfer_id=payload.transfer_id,
            remark=payload.remark or "",
        )
        return _ok(str(result["message"]), result)
    except EvacError as error:
        return _fail(error)


@router.get("/transfers", response_model=EvacResult)
def list_transfers() -> EvacResult:
    from app.store import store

    return _ok("移交申请记录", store.evac_rows("evac_transfers"))


@router.get("/closures", response_model=EvacResult)
def list_closures() -> EvacResult:
    from app.store import store

    return _ok("场所关闭记录", store.evac_rows("evac_closures"))
