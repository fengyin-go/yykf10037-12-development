"""灾民安置·在住家庭离场流转领域服务。

业务主线（状态只能在本服务内流转，路由层不做业务判断）：
登记拟撤离 → 现场确认（退床）→ 生成/续办离场核销单 → 实际释放床位
→ 候补家庭凭已释放床位入住 → 返住重新分配 → 场所凭接收结果关闭。

关键约束：
- 申请撤离但人未离场，床位保持「占用中」，不得发给下一家；
- 部分离场只释放离场者本人原占用床位，在场家属保留原入住归属；
- 同一成员二次离场确认走幂等，返回原核销凭据，不再重复释放床位；
- 换班后凭核销单 version 乐观控制冲突，刷新后可从原单据继续处理未离场人员；
- 返住保留旧离场凭据，旧床若已被占用则从可用床位另行分配；
- 场所关闭前必须落实下一处实际接收场所并取得接收结果。
"""
from __future__ import annotations

from typing import Any

from app.store import store

# 家庭办理状态
FAMILY_STATUSES = ("在住", "拟撤离", "撤离中", "已撤离", "候补中", "已入住")
# 成员状态
MEMBER_STATUSES = ("在住", "候补中", "已离场", "返住在住")
# 床位状态
BED_STATUSES = ("空闲", "占用中")
# 核销单状态
ORDER_STATUSES = ("处理中", "已核销")

# 真正在场（仍占用床位）的成员状态
ON_SITE_MEMBER_STATUSES = ("在住", "返住在住")


class EvacError(Exception):
    """离场流转业务规则冲突。"""


class EvacuationService:
    """离场流转服务：单例由 services 注册表持有，操作内存仓库的 evac_* 表。"""

    # ------------------------------------------------------------------
    # 基础工具
    # ------------------------------------------------------------------
    @staticmethod
    def _next_id(table: str) -> int:
        rows = store.evac_rows(table)
        return max((int(row.get("id", 0)) for row in rows), default=0) + 1

    @staticmethod
    def _next_seq() -> int:
        events = store.evac_rows("evac_bed_events")
        return max((int(row.get("seq", 0)) for row in events), default=0) + 1

    @staticmethod
    def _family(family_id: int) -> dict[str, Any]:
        family = next(
            (row for row in store.evac_rows("evac_families") if int(row.get("id", 0)) == family_id),
            None,
        )
        if family is None:
            raise EvacError(f"家庭 {family_id} 不存在")
        return family

    @staticmethod
    def _member(member_id: int) -> dict[str, Any]:
        member = next(
            (row for row in store.evac_rows("evac_members") if int(row.get("id", 0)) == member_id),
            None,
        )
        if member is None:
            raise EvacError(f"成员 {member_id} 不存在")
        return member

    @staticmethod
    def _order(order_id: int) -> dict[str, Any]:
        order = next(
            (row for row in store.evac_rows("evac_orders") if int(row.get("id", 0)) == order_id),
            None,
        )
        if order is None:
            raise EvacError(f"离场核销单 {order_id} 不存在或已归档")
        return order

    @staticmethod
    def _bed_by_no(bed_no: str | None) -> dict[str, Any] | None:
        if not bed_no:
            return None
        return next(
            (row for row in store.evac_rows("evac_beds") if row.get("bed_no") == bed_no),
            None,
        )

    def _family_members(self, family_id: int) -> list[dict[str, Any]]:
        return [
            row for row in store.evac_rows("evac_members")
            if int(row.get("family_id", 0)) == family_id
        ]

    def _active_order(self, family_id: int) -> dict[str, Any] | None:
        """家庭当前可续办的处理中核销单（换班后据此恢复）。"""
        return next(
            (row for row in store.evac_rows("evac_orders")
             if int(row.get("family_id", 0)) == family_id and row.get("status") == "处理中"),
            None,
        )

    def _log_bed_event(
        self,
        *,
        event_type: str,
        bed_no: str | None,
        affiliate_id: int,
        member_id: int | None,
        family_id: int | None,
        operator: str,
        occurred_at: str,
        order_no: str | None = None,
        remark: str = "",
    ) -> dict[str, Any]:
        event = {
            "id": self._next_id("evac_bed_events"),
            "seq": self._next_seq(),
            "bed_no": bed_no,
            "affiliate_id": affiliate_id,
            "event_type": event_type,
            "member_id": member_id,
            "family_id": family_id,
            "order_no": order_no,
            "operator": operator,
            "occurred_at": occurred_at,
            "remark": remark,
        }
        store.evac_rows("evac_bed_events").append(event)
        return event

    @staticmethod
    def _conflict(expected: int | None, current: int) -> None:
        if expected is not None and int(expected) != int(current):
            raise EvacError(
                f"离场核销单已被另一班次更新（期望版本 {expected}，当前版本 {current}），"
                "请刷新后从安置列表回到原离场记录继续处理"
            )

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    def list_families(self, affiliate_id: int | None = None) -> list[dict[str, Any]]:
        families = store.evac_rows("evac_families")
        if affiliate_id is not None:
            families = [
                row for row in families if int(row.get("affiliate_id", 0)) == int(affiliate_id)
            ]
        result = []
        for family in families:
            members = self._family_members(int(family["id"]))
            on_site = [m for m in members if m.get("status") in ON_SITE_MEMBER_STATUSES]
            left = [m for m in members if m.get("status") == "已离场"]
            active_order = self._active_order(int(family["id"]))
            result.append({
                **family,
                "在场人数": len(on_site),
                "已离场人数": len(left),
                "在场床位": [m.get("bed_no") for m in on_site if m.get("bed_no")],
                "active_order_id": active_order.get("id") if active_order else None,
                "active_order_no": active_order.get("order_no") if active_order else None,
            })
        return result

    def family_detail(self, family_id: int) -> dict[str, Any]:
        family = self._family(family_id)
        members = self._family_members(family_id)
        active_order = self._active_order(family_id)
        orders = [
            row for row in store.evac_rows("evac_orders")
            if int(row.get("family_id", 0)) == family_id
        ]
        return {
            "family": family,
            "members": members,
            "active_order": active_order,
            "orders": orders,
        }

    def list_orders(self, status: str | None = None) -> list[dict[str, Any]]:
        orders = store.evac_rows("evac_orders")
        if status:
            orders = [row for row in orders if row.get("status") == status]
        return orders

    def order_detail(self, order_id: int) -> dict[str, Any]:
        order = self._order(order_id)
        confirmations = [
            row for row in store.evac_rows("evac_bed_events")
            if row.get("order_no") == order.get("order_no")
        ]
        return {"order": order, "confirmations": confirmations}

    def bed_board(self, affiliate_id: int | None = None) -> dict[str, Any]:
        beds = store.evac_rows("evac_beds")
        if affiliate_id is not None:
            beds = [row for row in beds if int(row.get("affiliate_id", 0)) == int(affiliate_id)]
        free = [row for row in beds if row.get("status") == "空闲"]
        occupied = [row for row in beds if row.get("status") == "占用中"]
        return {
            "total": len(beds),
            "free": len(free),
            "occupied": len(occupied),
            "free_beds": [row.get("bed_no") for row in free],
            "beds": beds,
        }

    def waitlist(self, affiliate_id: int | None = None) -> list[dict[str, Any]]:
        families = [
            row for row in store.evac_rows("evac_families") if row.get("status") == "候补中"
        ]
        if affiliate_id is not None:
            families = [
                row for row in families if int(row.get("affiliate_id", 0)) == int(affiliate_id)
            ]
        return sorted(families, key=lambda row: int(row.get("waitlist_rank") or 0))

    def bed_events(self, bed_no: str | None = None) -> list[dict[str, Any]]:
        events = store.evac_rows("evac_bed_events")
        if bed_no:
            events = [row for row in events if row.get("bed_no") == bed_no]
        return sorted(events, key=lambda row: int(row.get("seq", 0)))

    def released_bed_count(self, order_no: str | None = None) -> int:
        """实际释放床数：统计台账里的退床类事件（幂等确认不重复计数）。"""
        events = store.evac_rows("evac_bed_events")
        if order_no:
            events = [row for row in events if row.get("order_no") == order_no]
        return sum(
            1 for row in events if row.get("event_type") in ("退床释放", "移交退床")
        )

    # ------------------------------------------------------------------
    # 第一步：登记拟撤离
    # ------------------------------------------------------------------
    def register_evacuation(
        self,
        family_id: int,
        *,
        operator: str,
        registered_at: str,
        remark: str = "",
    ) -> dict[str, Any]:
        family = self._family(family_id)
        if family.get("status") in ("拟撤离", "撤离中"):
            raise EvacError(f"家庭「{family.get('family_name')}」已登记撤离，无需重复登记")
        if family.get("status") == "候补中":
            raise EvacError("候补家庭尚未入住，不能登记撤离")
        if family.get("status") != "在住":
            raise EvacError(
                f"家庭当前状态「{family.get('status')}」不可登记撤离，"
                "已撤离家庭需重新入住后再办理"
            )
        family["status"] = "拟撤离"
        if remark:
            family["remark"] = remark
        return family

    # ------------------------------------------------------------------
    # 第二步：现场确认退床（生成/续办离场核销单，逐人释放床位）
    # ------------------------------------------------------------------
    def confirm_exit(
        self,
        *,
        family_id: int,
        member_id: int,
        operator: str,
        occurred_at: str,
        expected_version: int | None = None,
        remark: str = "",
    ) -> dict[str, Any]:
        family = self._family(family_id)
        member = self._member(member_id)
        if int(member.get("family_id", 0)) != family_id:
            raise EvacError("该成员不属于当前办理家庭")
        if family.get("status") == "候补中":
            raise EvacError("候补家庭尚未入住，不能办理离场")

        # 幂等：同一成员二次发送离场确认 → 返回原凭据，不再释放原床。
        if member.get("status") == "已离场":
            original = next(
                (row for row in store.evac_rows("evac_bed_events")
                 if row.get("event_type") == "退床释放"
                 and int(row.get("member_id", 0)) == member_id),
                None,
            )
            order_no = original.get("order_no") if original else None
            order = next(
                (row for row in store.evac_rows("evac_orders")
                 if row.get("order_no") == order_no),
                None,
            )
            return {
                "idempotent": True,
                "member": member,
                "order": order,
                "original_event": original,
                "released_now": 0,
                "message": "该成员已离场，二次确认未重复释放床位，沿用原离场凭据",
            }

        if member.get("status") not in ON_SITE_MEMBER_STATUSES:
            raise EvacError(f"成员当前状态「{member.get('status')}」不可办理离场确认")
        # 必须先登记拟撤离，现场确认退床不能跳过登记环节。
        if family.get("status") not in ("拟撤离", "撤离中"):
            raise EvacError(
                f"家庭当前状态「{family.get('status')}」，请先登记拟撤离再办理现场确认退床"
            )

        # 取或建核销单：首人退床时生成单据，之后续办同一单据。
        order = self._active_order(family_id)
        if order is None:
            self._conflict(expected_version, 0)
            next_id = self._next_id("evac_orders")
            order_no = f"LX-{family_id:04d}-{next_id:04d}"
            order = {
                "id": next_id,
                "order_no": order_no,
                "family_id": family_id,
                "affiliate_id": family.get("affiliate_id"),
                "family_no": family.get("family_no"),
                "family_name": family.get("family_name"),
                "status": "处理中",
                "version": 1,
                "operator": operator,
                "shift_operator": operator,
                "created_at": occurred_at,
                "updated_at": occurred_at,
                "registered_member_ids": [member_id],
                "processed_member_ids": [],
                "released_beds": [],
                "released_count": 0,
                "pending_member_ids": [],
                "remark": remark or "首人退床生成离场核销单",
            }
            store.evac_rows("evac_orders").append(order)
        else:
            # 换班冲突乐观控制：版本不符则拒绝，接班人刷新后取回最新单据再办。
            self._conflict(expected_version, int(order.get("version", 1)))
            order["registered_member_ids"] = sorted(
                set([*order.get("registered_member_ids", []), member_id])
            )

        bed_no = member.get("bed_no")
        bed = self._bed_by_no(bed_no)
        if bed is None:
            raise EvacError(f"成员 {member.get('name')} 没有可退的床位记录")
        if bed.get("status") != "占用中":
            raise EvacError(f"床位 {bed_no} 当前不是占用状态，数据异常，请核对台账")

        # 只释放该成员本人原占用床位。
        bed["status"] = "空闲"
        bed["member_id"] = None
        bed["family_id"] = None
        bed["released_at"] = occurred_at
        member["status"] = "已离场"
        member["left_at"] = occurred_at

        self._log_bed_event(
            event_type="退床释放",
            bed_no=bed_no,
            affiliate_id=int(family["affiliate_id"]),
            member_id=member_id,
            family_id=family_id,
            operator=operator,
            occurred_at=occurred_at,
            order_no=order["order_no"],
            remark=remark or f"{member.get('name')}现场确认离场，退床{bed_no}",
        )

        processed = [*order.get("processed_member_ids", []), member_id]
        released = [*order.get("released_beds", []), bed_no]
        order["processed_member_ids"] = processed
        order["released_beds"] = released
        order["released_count"] = len(released)
        order["version"] = int(order.get("version", 1)) + 1
        order["shift_operator"] = operator
        order["updated_at"] = occurred_at

        # 家庭办理状态：登记拟撤离 → 现场确认（撤离中）→ 全部实际离场后已撤离。
        family["status"] = "撤离中"
        members = self._family_members(family_id)
        pending = [
            int(m["id"]) for m in members
            if m.get("status") in ON_SITE_MEMBER_STATUSES
        ]
        order["pending_member_ids"] = pending
        if not pending:
            order["status"] = "已核销"
            family["status"] = "已撤离"

        return {
            "idempotent": False,
            "member": member,
            "order": order,
            "original_event": None,
            "released_now": 1,
            "released_bed": bed_no,
            "message": f"已确认 {member.get('name')} 离场，床位 {bed_no} 释放",
        }

    # ------------------------------------------------------------------
    # 换班交接：刷新后从安置列表点回原离场记录
    # ------------------------------------------------------------------
    def handoff(self, order_id: int, *, next_operator: str, at: str) -> dict[str, Any]:
        order = self._order(order_id)
        if order.get("status") != "处理中":
            raise EvacError("核销单已核销，无需交接")
        family = self._family(int(order["family_id"]))
        pending_members = [
            self._member(mid) for mid in order.get("pending_member_ids", [])
            if self._member(mid).get("status") in ON_SITE_MEMBER_STATUSES
        ]
        order["shift_operator"] = next_operator
        order["updated_at"] = at
        order["version"] = int(order.get("version", 1)) + 1
        return {
            "order": order,
            "family": family,
            "pending_members": pending_members,
            "message": f"已交接给 {next_operator}，可凭本单据继续处理 {len(pending_members)} 名未离场人员",
        }

    # ------------------------------------------------------------------
    # 候补家庭接纳：只有实际离开（已释放）的床位可分配
    # ------------------------------------------------------------------
    def admit_waitlist(
        self,
        family_id: int,
        *,
        operator: str,
        occurred_at: str,
        remark: str = "",
    ) -> dict[str, Any]:
        family = self._family(family_id)
        if family.get("status") != "候补中":
            raise EvacError("只有候补状态的家庭可以办理候补入住")
        affiliate_id = int(family["affiliate_id"])
        members = self._family_members(family_id)
        need = len(members)
        free_beds = [
            row for row in store.evac_rows("evac_beds")
            if row.get("status") == "空闲" and int(row.get("affiliate_id", 0)) == affiliate_id
        ]
        # 申请撤离但人未离场的床仍是「占用中」，不会出现在 free_beds 里。
        if len(free_beds) < need:
            raise EvacError(
                f"可用床位不足：候补家庭需 {need} 张，当前实际可分配 {len(free_beds)} 张，"
                "须等在场人员实际离场释放后再办理"
            )

        allocated: list[str] = []
        for member, bed in zip(members, free_beds[:need]):
            bed["status"] = "占用中"
            bed["member_id"] = int(member["id"])
            bed["family_id"] = family_id
            bed["released_at"] = None
            member["bed_no"] = bed["bed_no"]
            member["status"] = "在住"
            member["admitted_at"] = occurred_at
            allocated.append(str(bed["bed_no"]))
            self._log_bed_event(
                event_type="候补入住",
                bed_no=bed["bed_no"],
                affiliate_id=affiliate_id,
                member_id=int(member["id"]),
                family_id=family_id,
                operator=operator,
                occurred_at=occurred_at,
                remark=remark or f"候补家庭{family.get('family_name')}凭已释放床位入住",
            )

        family["status"] = "已入住"
        family["waitlist_rank"] = None

        # 递补后面的候补顺位。
        for waiting in self.waitlist(affiliate_id):
            if int(waiting["id"]) != family_id and waiting.get("waitlist_rank"):
                waiting["waitlist_rank"] = int(waiting["waitlist_rank"]) - 1

        return {
            "family": family,
            "allocated_beds": allocated,
            "message": f"候补家庭已入住，分配床位：{'、'.join(allocated)}",
        }

    # ------------------------------------------------------------------
    # 返住：已离场人员转运失败回来，保留旧凭据、优先旧床否则另行分配
    # ------------------------------------------------------------------
    def readmit_member(
        self,
        *,
        original_member_id: int,
        operator: str,
        occurred_at: str,
        reason: str,
        remark: str = "",
    ) -> dict[str, Any]:
        original = self._member(original_member_id)
        if original.get("status") != "已离场":
            raise EvacError("只有已离场成员可办理返住登记")
        family = self._family(int(original["family_id"]))
        affiliate_id = int(family["affiliate_id"])
        old_bed_no = original.get("bed_no")
        old_bed = self._bed_by_no(old_bed_no)

        # 旧床仍空闲 → 回原床；旧床已发给下一家 → 从可用床位另行分配。
        target_bed = None
        reused_old = False
        if old_bed is not None and old_bed.get("status") == "空闲":
            target_bed = old_bed
            reused_old = True
        else:
            target_bed = next(
                (row for row in store.evac_rows("evac_beds")
                 if row.get("status") == "空闲" and int(row.get("affiliate_id", 0)) == affiliate_id),
                None,
            )
        if target_bed is None:
            raise EvacError("没有可用床位可供返住分配，请先释放或调剂床位")

        new_member = {
            "id": self._next_id("evac_members"),
            "family_id": int(family["id"]),
            "name": original.get("name"),
            "identity_no": original.get("identity_no"),
            "bed_no": target_bed.get("bed_no"),
            "status": "返住在住",
            "admitted_at": occurred_at,
            "left_at": None,
            "readmit_from_member_id": original_member_id,
            "remark": f"返住（原成员 {original_member_id}）：{reason}",
        }
        store.evac_rows("evac_members").append(new_member)

        target_bed["status"] = "占用中"
        target_bed["member_id"] = int(new_member["id"])
        target_bed["family_id"] = int(family["id"])
        target_bed["released_at"] = None

        # 原成员记录与原退床事件保留，作为旧离场凭据，不做删除或覆盖。
        record = {
            "id": self._next_id("evac_readmissions"),
            "original_member_id": original_member_id,
            "new_member_id": int(new_member["id"]),
            "family_id": int(family["id"]),
            "affiliate_id": affiliate_id,
            "original_bed_no": old_bed_no,
            "new_bed_no": target_bed.get("bed_no"),
            "reused_old_bed": reused_old,
            "reason": reason,
            "operator": operator,
            "occurred_at": occurred_at,
            "remark": remark,
            "old_voucher_preserved": True,
        }
        store.evac_rows("evac_readmissions").append(record)
        self._log_bed_event(
            event_type="返住分配",
            bed_no=target_bed.get("bed_no"),
            affiliate_id=affiliate_id,
            member_id=int(new_member["id"]),
            family_id=int(family["id"]),
            operator=operator,
            occurred_at=occurred_at,
            remark=(
                f"{original.get('name')}转运失败返住，沿用旧床 {old_bed_no}"
                if reused_old
                else f"{original.get('name')}转运失败返住，旧床 {old_bed_no} 已分配，改配 {target_bed.get('bed_no')}"
            ),
        )

        # 家里重新有人在场，家庭回到在住/撤离中语义，这里统一回到在住以便再次走撤离流程。
        family["status"] = "在住"
        message = (
            f"{original.get('name')}返住，沿用旧床 {old_bed_no}"
            if reused_old
            else f"{original.get('name')}返住，旧床 {old_bed_no} 已分配给下一家，改配 {target_bed.get('bed_no')}"
        )
        return {
            "readmission": record,
            "new_member": new_member,
            "family": family,
            "message": message,
        }

    # ------------------------------------------------------------------
    # 场所关闭：先落实下一处实际接收场所并取得接收结果
    # ------------------------------------------------------------------
    def _on_site_members(self, affiliate_id: int) -> list[dict[str, Any]]:
        family_ids = {
            int(row["id"]) for row in store.evac_rows("evac_families")
            if int(row.get("affiliate_id", 0)) == affiliate_id
        }
        return [
            row for row in store.evac_rows("evac_members")
            if int(row.get("family_id", 0)) in family_ids
            and row.get("status") in ON_SITE_MEMBER_STATUSES
        ]

    def _settle_member_by_transfer(
        self,
        member: dict[str, Any],
        transfer: dict[str, Any],
        operator: str,
        occurred_at: str,
    ) -> None:
        """接收结果落实后，把随移交离场的在场人员按接收凭据退床并续办核销单。"""
        family_id = int(member["family_id"])
        family = self._family(family_id)
        bed_no = member.get("bed_no")
        bed = self._bed_by_no(bed_no)
        if bed is not None and bed.get("status") == "占用中":
            bed["status"] = "空闲"
            bed["member_id"] = None
            bed["family_id"] = None
            bed["released_at"] = occurred_at
        member["status"] = "已离场"
        member["left_at"] = occurred_at

        order = self._active_order(family_id)
        if order is None:
            next_id = self._next_id("evac_orders")
            order = {
                "id": next_id,
                "order_no": f"LX-{family_id:04d}-{next_id:04d}",
                "family_id": family_id,
                "affiliate_id": family.get("affiliate_id"),
                "family_no": family.get("family_no"),
                "family_name": family.get("family_name"),
                "status": "处理中",
                "version": 1,
                "operator": operator,
                "shift_operator": operator,
                "created_at": occurred_at,
                "updated_at": occurred_at,
                "registered_member_ids": [int(member["id"])],
                "processed_member_ids": [],
                "released_beds": [],
                "released_count": 0,
                "pending_member_ids": [],
                "remark": "场所关闭移交生成离场核销单",
            }
            store.evac_rows("evac_orders").append(order)

        self._log_bed_event(
            event_type="移交退床",
            bed_no=bed_no,
            affiliate_id=int(family["affiliate_id"]),
            member_id=int(member["id"]),
            family_id=family_id,
            operator=operator,
            occurred_at=occurred_at,
            order_no=order["order_no"],
            remark=f"凭接收结果移交至{transfer.get('target_shelter_name')}，退床{bed_no}",
        )
        mid = int(member["id"])
        order["processed_member_ids"] = sorted({*order.get("processed_member_ids", []), mid})
        if bed_no:
            order["released_beds"] = [*order.get("released_beds", []), bed_no]
        order["released_count"] = len(order.get("released_beds", []))
        order["version"] = int(order.get("version", 1)) + 1
        order["updated_at"] = occurred_at
        pending = [
            int(m["id"]) for m in self._family_members(family_id)
            if m.get("status") in ON_SITE_MEMBER_STATUSES
        ]
        order["pending_member_ids"] = pending
        if not pending:
            order["status"] = "已核销"
            if family.get("status") in ("拟撤离", "撤离中", "在住"):
                family["status"] = "已撤离"

    def request_transfer(
        self,
        *,
        affiliate_id: int,
        target_shelter_id: int,
        operator: str,
        occurred_at: str,
        headcount: int,
        remark: str = "",
    ) -> dict[str, Any]:
        affiliate = store.find("affiliate", affiliate_id)
        if affiliate is None:
            raise EvacError(f"安置点 {affiliate_id} 不存在")
        target = store.find("shelter", target_shelter_id)
        if target is None:
            raise EvacError(f"接收场所 {target_shelter_id} 不存在")
        if target.get("status") == "已关闭":
            raise EvacError("接收场所已关闭，无法接收")
        free_beds = self.bed_board(affiliate_id)["free"]
        capacity = int(target.get("容纳人数", 0))
        if capacity < headcount:
            raise EvacError(
                f"接收场所容量不足：需接收 {headcount} 人，场所容纳 {capacity} 人"
            )
        transfer = {
            "id": self._next_id("evac_transfers"),
            "affiliate_id": affiliate_id,
            "target_shelter_id": target_shelter_id,
            "target_shelter_name": target.get("场所名称"),
            "headcount": headcount,
            "available_beds_at_request": free_beds,
            "operator": operator,
            "requested_at": occurred_at,
            "accept_result": None,
            "accepted_at": None,
            "accept_operator": None,
            "status": "待接收",
            "remark": remark,
        }
        store.evac_rows("evac_transfers").append(transfer)
        return transfer

    def accept_transfer(self, transfer_id: int, *, accept_operator: str, occurred_at: str) -> dict[str, Any]:
        transfer = next(
            (row for row in store.evac_rows("evac_transfers") if int(row.get("id", 0)) == transfer_id),
            None,
        )
        if transfer is None:
            raise EvacError(f"移交申请 {transfer_id} 不存在")
        if transfer.get("accept_result"):
            raise EvacError("该移交已取得接收结果，不能重复接收")
        target = store.find("shelter", int(transfer["target_shelter_id"]))
        if target is None or target.get("status") == "已关闭":
            raise EvacError("接收场所不可用，无法确认接收")
        transfer["accept_result"] = "同意接收"
        transfer["accepted_at"] = occurred_at
        transfer["accept_operator"] = accept_operator
        transfer["status"] = "已接收"
        return transfer

    def close_site(
        self,
        affiliate_id: int,
        *,
        operator: str,
        occurred_at: str,
        transfer_id: int | None = None,
        remark: str = "",
    ) -> dict[str, Any]:
        affiliate = store.find("affiliate", affiliate_id)
        if affiliate is None:
            raise EvacError(f"安置点 {affiliate_id} 不存在")
        on_site = self._on_site_members(affiliate_id)

        transfer = None
        if transfer_id is not None:
            transfer = next(
                (row for row in store.evac_rows("evac_transfers")
                 if int(row.get("id", 0)) == int(transfer_id)),
                None,
            )
            if transfer is None:
                raise EvacError("移交申请不存在")
            if int(transfer.get("affiliate_id", 0)) != affiliate_id:
                raise EvacError("移交申请与当前安置点不匹配")

        # 在场人员（未离场/返住者）是关闭的首要前置条件：必须先找到下一处
        # 实际接收场所并取得接收结果，再谈单据核销与关闭。
        if on_site:
            names = "、".join(str(m.get("name")) for m in on_site)
            if transfer is None:
                raise EvacError(
                    f"仍有 {len(on_site)} 名未离场/返住人员（{names}），"
                    "须先找到下一处实际接收场所并取得接收结果"
                )
            if not transfer.get("accept_result"):
                raise EvacError("尚未取得下一处场所的接收结果，不能关闭本场")
            if int(transfer.get("headcount", 0)) < len(on_site):
                raise EvacError("移交接收人数少于在场人员，不能关闭本场")
            # 接收结果已落实：随移交离场的在场人员按接收凭据退床，
            # 续办其家庭原核销单，保证「人实际离开 → 床位才可分配/关闭」。
            for member in on_site:
                self._settle_member_by_transfer(member, transfer, operator, occurred_at)

        active_orders = [
            row for row in store.evac_rows("evac_orders")
            if int(row.get("affiliate_id", 0)) == affiliate_id and row.get("status") == "处理中"
        ]
        if active_orders:
            raise EvacError("仍有处理中的离场核销单，须核销完毕后再关闭")

        closure = {
            "id": self._next_id("evac_closures"),
            "affiliate_id": affiliate_id,
            "transfer_id": transfer_id,
            "target_shelter_id": transfer.get("target_shelter_id") if transfer else None,
            "on_site_at_close": len(on_site),
            "operator": operator,
            "closed_at": occurred_at,
            "remark": remark,
        }
        store.evac_rows("evac_closures").append(closure)

        # 联动通用模块：安置记录置为已撤离。
        affiliate["status"] = "已撤离"
        affiliate["安置状态"] = "已撤离"
        affiliate["pending"] = False
        return {
            "closure": closure,
            "affiliate": affiliate,
            "message": "场所已关闭，在场人员均已有接收安排",
        }


evacuation_service = EvacuationService()
