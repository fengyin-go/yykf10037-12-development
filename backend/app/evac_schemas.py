"""离场流转接口契约：家庭撤离、核销单、床位、候补入住、返住、场所关闭的请求体。"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class EvacRegisterPayload(BaseModel):
    operator: str = Field(default="值班员")
    registered_at: str
    remark: str | None = None


class ExitConfirmPayload(BaseModel):
    family_id: int
    member_id: int
    operator: str = Field(default="值班员")
    occurred_at: str
    # 接班人刷新后持有的核销单版本；新建单时传 0，不传则跳过版本校验。
    expected_version: int | None = None
    remark: str | None = None


class HandoffPayload(BaseModel):
    next_operator: str
    occurred_at: str


class WaitlistAdmitPayload(BaseModel):
    operator: str = Field(default="值班员")
    occurred_at: str
    remark: str | None = None


class ReadmitPayload(BaseModel):
    original_member_id: int
    operator: str = Field(default="值班员")
    occurred_at: str
    reason: str
    remark: str | None = None


class TransferRequestPayload(BaseModel):
    target_shelter_id: int
    operator: str = Field(default="值班员")
    occurred_at: str
    headcount: int = Field(ge=1)
    remark: str | None = None


class TransferAcceptPayload(BaseModel):
    accept_operator: str = Field(default="接收场所值班员")
    occurred_at: str


class CloseSitePayload(BaseModel):
    operator: str = Field(default="值班员")
    occurred_at: str
    transfer_id: int | None = None
    remark: str | None = None


class EvacResult(BaseModel):
    ok: bool
    message: str
    data: dict[str, Any] | list[Any] | None = None
