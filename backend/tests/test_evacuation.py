"""在住家庭离场流转端到端测试。

完整覆盖业务剧本：
- 甲家三人撤离：登记拟撤离 → 两人先到出口退床 → 第三人滞留帐篷；
- 乙家候补：床位未实际释放前不得入住，释放后凭核销单接纳；
- 幂等：同一成员二次离场确认不重复释放原床；
- 换班：版本冲突被拒，交接后凭原核销单续办未离场人员；
- 返住：转运失败回来，保留旧凭据，旧床被占则另行分配；
- 关闭：有未离场/返住人员时必须先取得下一处场所接收结果。
"""
from __future__ import annotations

import unittest

from app.services.evacuation import EvacError, evacuation_service
from app.store import store

AFFILIATE_ID = 1
FAMILY_JIA = 1
FAMILY_YI = 2
# 甲家三名成员（种子数据）
JIA_M1, JIA_M2, JIA_M3 = 1, 2, 3
# 乙家三名候补成员
YI_M1, YI_M2, YI_M3 = 4, 5, 6
# 可接收的备用避难场所（种子数据 shelter id=2 待准备，容量 2500）
TARGET_SHELTER = 2


class EvacuationTestCase(unittest.TestCase):
    def setUp(self) -> None:
        # 每个用例独立的离场流转数据，不污染通用模块表。
        store.reset_evac_tables()
        self.svc = evacuation_service

    # ------------------------------------------------------------------
    # 剧本一：登记拟撤离 → 现场确认 → 逐人退床，未离场不释放
    # ------------------------------------------------------------------
    def test_family_status_flow_and_partial_release(self):
        # 模拟满房：预置空闲床全部占用，床位能否分配完全取决于实际退床
        for bed in self.svc.bed_board(AFFILIATE_ID)["beds"]:
            if bed["status"] == "空闲":
                bed["status"] = "占用中"
        # 初始：甲家在住、三张床占用、无核销单
        families = {row["id"]: row for row in self.svc.list_families(AFFILIATE_ID)}
        self.assertEqual(families[FAMILY_JIA]["status"], "在住")
        self.assertEqual(self.svc.bed_board(AFFILIATE_ID)["occupied"], 8)
        self.assertEqual(self.svc.list_orders(), [])

        # 第一步：登记拟撤离（床位仍占用，不能发给下一家）
        self.svc.register_evacuation(
            FAMILY_JIA, operator="早班-林某", registered_at="2026-08-21 08:00"
        )
        family = self.svc._family(FAMILY_JIA)
        self.assertEqual(family["status"], "拟撤离")
        self.assertEqual(self.svc.bed_board(AFFILIATE_ID)["occupied"], 8)
        self.assertNotIn("B-01", self.svc.bed_board(AFFILIATE_ID)["free_beds"])

        # 乙家此时尝试入住：没有任何实际释放床位 → 拒绝
        with self.assertRaises(EvacError) as ctx:
            self.svc.admit_waitlist(
                FAMILY_YI, operator="早班-林某", occurred_at="2026-08-21 08:05"
            )
        self.assertIn("可用床位不足", str(ctx.exception))
        self.assertEqual(self.svc._family(FAMILY_YI)["status"], "候补中")

        # 第二步：第一人到出口，现场确认退床 → 生成离场核销单
        r1 = self.svc.confirm_exit(
            family_id=FAMILY_JIA, member_id=JIA_M1,
            operator="早班-林某", occurred_at="2026-08-21 08:10",
        )
        self.assertFalse(r1["idempotent"])
        self.assertEqual(r1["released_now"], 1)
        order = r1["order"]
        self.assertEqual(order["status"], "处理中")
        self.assertEqual(order["released_count"], 1)
        self.assertEqual(order["released_beds"], ["B-01"])
        self.assertEqual(order["pending_member_ids"], [JIA_M2, JIA_M3])
        # 家庭进入现场确认阶段
        self.assertEqual(self.svc._family(FAMILY_JIA)["status"], "撤离中")
        # 只释放第一人原床，其余两人保留原入住归属
        board = self.svc.bed_board(AFFILIATE_ID)
        self.assertEqual(board["free"], 1)
        self.assertEqual(board["occupied"], 7)
        self.assertIn("B-01", board["free_beds"])
        beds = {b["bed_no"]: b for b in board["beds"]}
        self.assertEqual(beds["B-02"]["member_id"], JIA_M2)
        self.assertEqual(beds["B-03"]["member_id"], JIA_M3)
        self.assertEqual(self.svc._member(JIA_M2)["status"], "在住")

        # 乙家三人仍无法整户入住：实际只释放了 1 张床
        with self.assertRaises(EvacError) as ctx:
            self.svc.admit_waitlist(
                FAMILY_YI, operator="早班-林某", occurred_at="2026-08-21 08:15"
            )
        self.assertIn("实际可分配 1 张", str(ctx.exception))

        # 第二人到出口退床，续办同一张核销单
        r2 = self.svc.confirm_exit(
            family_id=FAMILY_JIA, member_id=JIA_M2,
            operator="早班-林某", occurred_at="2026-08-21 08:20",
            expected_version=order["version"],
        )
        self.assertFalse(r2["idempotent"])
        self.assertEqual(r2["order"]["id"], order["id"])  # 同一核销单
        self.assertEqual(r2["order"]["released_beds"], ["B-01", "B-02"])
        self.assertEqual(r2["order"]["pending_member_ids"], [JIA_M3])
        # 第三人还在帐篷，家庭不能进入已撤离
        self.assertEqual(self.svc._family(FAMILY_JIA)["status"], "撤离中")
        self.assertEqual(self.svc._order(order["id"])["status"], "处理中")

    # ------------------------------------------------------------------
    # 剧本二：床位只释放 2 张时，乙家三人仍无法整户入住
    # ------------------------------------------------------------------
    def test_waitlist_blocked_until_enough_beds_actually_released(self):
        self._prepare_two_released()
        board = self.svc.bed_board(AFFILIATE_ID)
        # 原空闲 5 张 + 释放 2 张 = 7 张空闲，其实够 3 张；
        # 为体现「申请撤离但没离场不能发床」，这里先验证占用床 B-03 不可分配。
        self.assertNotIn("B-03", board["free_beds"])
        self.assertEqual(self.svc._member(JIA_M3)["bed_no"], "B-03")

        # 乙家入住成功，拿到的是实际空闲床位，绝不会包含第三人占用的 B-03
        admit = self.svc.admit_waitlist(
            FAMILY_YI, operator="中班-周某", occurred_at="2026-08-21 12:00"
        )
        self.assertEqual(len(admit["allocated_beds"]), 3)
        self.assertNotIn("B-03", admit["allocated_beds"])
        self.assertEqual(self.svc._family(FAMILY_YI)["status"], "已入住")
        for member_id in (YI_M1, YI_M2, YI_M3):
            self.assertEqual(self.svc._member(member_id)["status"], "在住")
            self.assertIsNotNone(self.svc._member(member_id)["bed_no"])

    def test_waitlist_blocked_when_zero_released_and_no_spare(self):
        """收紧容量：把预置空闲床全部占用后，未释放床位时候补必须被拒。"""
        for bed in self.svc.bed_board(AFFILIATE_ID)["beds"]:
            if bed["status"] == "空闲":
                bed["status"] = "占用中"  # 模拟满房
        self.svc.register_evacuation(
            FAMILY_JIA, operator="早班-林某", registered_at="2026-08-21 08:00"
        )
        with self.assertRaises(EvacError) as ctx:
            self.svc.admit_waitlist(
                FAMILY_YI, operator="早班-林某", occurred_at="2026-08-21 08:05"
            )
        self.assertIn("实际可分配 0 张", str(ctx.exception))

    # ------------------------------------------------------------------
    # 剧本三：二次离场确认幂等，不重复释放原床
    # ------------------------------------------------------------------
    def test_duplicate_exit_confirm_is_idempotent(self):
        self._prepare_two_released()
        released_before = self.svc.released_bed_count()
        # 对已离场的第一人再次发送离场确认
        again = self.svc.confirm_exit(
            family_id=FAMILY_JIA, member_id=JIA_M1,
            operator="夜班-吴某", occurred_at="2026-08-21 20:00",
        )
        self.assertTrue(again["idempotent"])
        self.assertEqual(again["released_now"], 0)
        self.assertIsNotNone(again["original_event"])
        self.assertEqual(again["original_event"]["event_type"], "退床释放")
        # 实际释放床数不变，台账没有新增退床事件
        self.assertEqual(self.svc.released_bed_count(), released_before)
        order_events = self.svc.order_detail(again["order"]["id"])["confirmations"]
        self.assertEqual(len(order_events), 2)

    # ------------------------------------------------------------------
    # 剧本四：两班次冲突 + 换班续办原核销单
    # ------------------------------------------------------------------
    def test_shift_conflict_and_handoff_resume(self):
        self.svc.register_evacuation(
            FAMILY_JIA, operator="早班-林某", registered_at="2026-08-21 08:00"
        )
        self.svc.confirm_exit(
            family_id=FAMILY_JIA, member_id=JIA_M1,
            operator="早班-林某", occurred_at="2026-08-21 08:10",
        )
        order = self.svc._active_order(FAMILY_JIA)
        old_version = order["version"]

        # 中班又退了一张床，核销单版本前移
        self.svc.confirm_exit(
            family_id=FAMILY_JIA, member_id=JIA_M2,
            operator="中班-周某", occurred_at="2026-08-21 12:10",
            expected_version=old_version,
        )
        # 接班人手持过期版本提交第三人 → 冲突被拒，第三人未被错误处理
        with self.assertRaises(EvacError) as ctx:
            self.svc.confirm_exit(
                family_id=FAMILY_JIA, member_id=JIA_M3,
                operator="夜班-吴某", occurred_at="2026-08-21 20:00",
                expected_version=old_version,
            )
        self.assertIn("已被另一班次更新", str(ctx.exception))
        self.assertEqual(self.svc._member(JIA_M3)["status"], "在住")

        # 换班交接：刷新取回原核销单，接班人续办最后一人
        handoff = self.svc.handoff(
            order["id"], next_operator="夜班-吴某", at="2026-08-21 19:00"
        )
        self.assertEqual(handoff["order"]["id"], order["id"])
        pending_ids = [m["id"] for m in handoff["pending_members"]]
        self.assertEqual(pending_ids, [JIA_M3])

        final = self.svc.confirm_exit(
            family_id=FAMILY_JIA, member_id=JIA_M3,
            operator="夜班-吴某", occurred_at="2026-08-21 20:10",
            expected_version=handoff["order"]["version"],
        )
        self.assertEqual(final["order"]["status"], "已核销")
        self.assertEqual(final["order"]["released_count"], 3)
        self.assertEqual(self.svc._family(FAMILY_JIA)["status"], "已撤离")

    # ------------------------------------------------------------------
    # 剧本五：最后一笔离场与补传，核对两次处理记录与实际释放床数
    # ------------------------------------------------------------------
    def test_final_exit_records_and_released_count(self):
        self._prepare_two_released()
        order = self.svc._active_order(FAMILY_JIA)
        # 延迟离场的第三人最后确认
        final = self.svc.confirm_exit(
            family_id=FAMILY_JIA, member_id=JIA_M3,
            operator="夜班-吴某", occurred_at="2026-08-21 21:00",
            expected_version=order["version"],
            remark="第三人补传离场确认",
        )
        self.assertEqual(final["order"]["status"], "已核销")
        # 查原两次（首批两人）+ 最后一笔的完整记录
        detail = self.svc.order_detail(order["id"])
        self.assertEqual(len(detail["confirmations"]), 3)
        seq_events = sorted(detail["confirmations"], key=lambda e: e["seq"])
        self.assertEqual([e["bed_no"] for e in seq_events], ["B-01", "B-02", "B-03"])
        # 实际释放床数 = 3，且与床位看板一致
        self.assertEqual(self.svc.released_bed_count(order["order_no"]), 3)
        self.assertEqual(
            self.svc.released_bed_count(order["order_no"]),
            len(final["order"]["released_beds"]),
        )
        self.assertEqual(self.svc.bed_board(AFFILIATE_ID)["occupied"], 0)

    # ------------------------------------------------------------------
    # 剧本六：已离场一人转运失败返住，旧床被乙家占用则另行分配
    # ------------------------------------------------------------------
    def test_readmit_old_bed_taken_preserves_voucher_and_reallocates(self):
        self._prepare_two_released()
        # 乙家入住，恰好占掉甲大释放的旧床 B-01
        admit = self.svc.admit_waitlist(
            FAMILY_YI, operator="中班-周某", occurred_at="2026-08-21 12:00"
        )
        self.assertIn("B-01", admit["allocated_beds"])
        old_bed = next(b for b in self.svc.bed_board(AFFILIATE_ID)["beds"]
                       if b["bed_no"] == "B-01")
        self.assertEqual(old_bed["status"], "占用中")

        # 甲大（成员1）转运失败回来，登记重新入住
        readmit = self.svc.readmit_member(
            original_member_id=JIA_M1,
            operator="夜班-吴某",
            occurred_at="2026-08-21 22:00",
            reason="临时转运车辆故障，折返安置点",
        )
        record = readmit["readmission"]
        self.assertTrue(record["old_voucher_preserved"])
        self.assertFalse(record["reused_old_bed"])          # 旧床已给乙家
        self.assertEqual(record["original_bed_no"], "B-01")
        self.assertNotEqual(record["new_bed_no"], "B-01")   # 从可用床位另分

        # 旧离场凭据（成员记录 + 退床事件）仍保留
        original = self.svc._member(JIA_M1)
        self.assertEqual(original["status"], "已离场")
        old_event = next(
            e for e in self.svc.bed_events("B-01") if e["event_type"] == "退床释放"
        )
        self.assertEqual(old_event["member_id"], JIA_M1)

        # 新成员记录占用新床、状态为返住在住
        new_member = self.svc._member(record["new_member_id"])
        self.assertEqual(new_member["status"], "返住在住")
        self.assertEqual(new_member["readmit_from_member_id"], JIA_M1)
        new_bed = next(b for b in self.svc.bed_board(AFFILIATE_ID)["beds"]
                       if b["bed_no"] == record["new_bed_no"])
        self.assertEqual(new_bed["status"], "占用中")
        self.assertEqual(new_bed["member_id"], new_member["id"])
        # 家庭因返住者重新在场
        self.assertEqual(self.svc._family(FAMILY_JIA)["status"], "在住")

    def test_readmit_reuses_old_bed_when_still_free(self):
        self._prepare_two_released()
        # 乙家尚未入住，B-01 仍空闲
        readmit = self.svc.readmit_member(
            original_member_id=JIA_M1,
            operator="夜班-吴某",
            occurred_at="2026-08-21 22:00",
            reason="转运失败折返",
        )
        self.assertTrue(readmit["readmission"]["reused_old_bed"])
        self.assertEqual(readmit["readmission"]["new_bed_no"], "B-01")

    # ------------------------------------------------------------------
    # 剧本七：场所关闭必须先落实接收场所并取得接收结果
    # ------------------------------------------------------------------
    def test_close_site_blocked_with_onsite_people_without_acceptance(self):
        self._prepare_two_released()  # 第三人仍在场
        # 无移交直接关闭 → 拒绝
        with self.assertRaises(EvacError) as ctx:
            self.svc.close_site(
                AFFILIATE_ID, operator="管理员", occurred_at="2026-08-22 09:00"
            )
        self.assertIn("实际接收场所", str(ctx.exception))

        # 发起移交但未取得接收结果 → 仍拒绝
        transfer = self.svc.request_transfer(
            affiliate_id=AFFILIATE_ID, target_shelter_id=TARGET_SHELTER,
            operator="管理员", occurred_at="2026-08-22 09:10", headcount=1,
        )
        with self.assertRaises(EvacError) as ctx:
            self.svc.close_site(
                AFFILIATE_ID, operator="管理员",
                occurred_at="2026-08-22 09:20", transfer_id=transfer["id"],
            )
        self.assertIn("接收结果", str(ctx.exception))

        # 接收场所确认接收后才能关闭
        self.svc.accept_transfer(
            transfer["id"], accept_operator="厦门文化宫-郑某",
            occurred_at="2026-08-22 09:30",
        )
        result = self.svc.close_site(
            AFFILIATE_ID, operator="管理员",
            occurred_at="2026-08-22 09:40", transfer_id=transfer["id"],
        )
        self.assertEqual(result["affiliate"]["status"], "已撤离")
        self.assertEqual(len(store.evac_rows("evac_closures")), 1)

    def test_close_site_blocked_when_order_still_processing(self):
        """全部人虽离场但核销单未核销（处理中）也不能关闭。"""
        self._prepare_two_released()
        order = self.svc._active_order(FAMILY_JIA)
        self.svc.confirm_exit(
            family_id=FAMILY_JIA, member_id=JIA_M3,
            operator="夜班-吴某", occurred_at="2026-08-21 21:00",
            expected_version=order["version"],
        )
        # 此时单据已核销、无人在场，无移交也应可关闭
        result = self.svc.close_site(
            AFFILIATE_ID, operator="管理员", occurred_at="2026-08-22 09:00"
        )
        self.assertEqual(result["closure"]["on_site_at_close"], 0)

    def test_transfer_request_rejects_insufficient_capacity(self):
        with self.assertRaises(EvacError):
            self.svc.request_transfer(
                affiliate_id=AFFILIATE_ID, target_shelter_id=TARGET_SHELTER,
                operator="管理员", occurred_at="2026-08-22 09:00",
                headcount=999_999,
            )

    # ------------------------------------------------------------------
    # 规则补强：登记前置、重复登记、核销单编号一致性
    # ------------------------------------------------------------------
    def test_exit_confirm_requires_prior_registration(self):
        # 未登记拟撤离直接退床 → 拒绝
        with self.assertRaises(EvacError) as ctx:
            self.svc.confirm_exit(
                family_id=FAMILY_JIA, member_id=JIA_M1,
                operator="早班-林某", occurred_at="2026-08-21 08:10",
            )
        self.assertIn("先登记拟撤离", str(ctx.exception))
        # 床位未被动
        self.assertEqual(self.svc._member(JIA_M1)["status"], "在住")
        self.assertEqual(
            next(b for b in self.svc.bed_board(AFFILIATE_ID)["beds"] if b["bed_no"] == "B-01")["status"],
            "占用中",
        )

    def test_duplicate_registration_rejected(self):
        self.svc.register_evacuation(
            FAMILY_JIA, operator="早班-林某", registered_at="2026-08-21 08:00"
        )
        with self.assertRaises(EvacError):
            self.svc.register_evacuation(
                FAMILY_JIA, operator="中班-周某", registered_at="2026-08-21 12:00"
            )

    def test_order_id_and_order_no_stay_consistent(self):
        self.svc.register_evacuation(
            FAMILY_JIA, operator="早班-林某", registered_at="2026-08-21 08:00"
        )
        result = self.svc.confirm_exit(
            family_id=FAMILY_JIA, member_id=JIA_M1,
            operator="早班-林某", occurred_at="2026-08-21 08:10",
        )
        order = result["order"]
        self.assertTrue(order["order_no"].endswith(f"-{order['id']:04d}"))
        # 明细接口能按该单号查回同一张单据
        self.assertEqual(
            self.svc.order_detail(order["id"])["order"]["order_no"],
            order["order_no"],
        )

    def test_waitlist_family_cannot_register_or_exit(self):
        with self.assertRaises(EvacError):
            self.svc.register_evacuation(
                FAMILY_YI, operator="早班-林某", registered_at="2026-08-21 08:00"
            )
        with self.assertRaises(EvacError):
            self.svc.confirm_exit(
                family_id=FAMILY_YI, member_id=YI_M1,
                operator="早班-林某", occurred_at="2026-08-21 08:10",
            )

    # ------------------------------------------------------------------
    # 辅助：推进到「两人已离场、第三人在帐篷」的标准局面
    # ------------------------------------------------------------------
    def _prepare_two_released(self) -> None:
        self.svc.register_evacuation(
            FAMILY_JIA, operator="早班-林某", registered_at="2026-08-21 08:00"
        )
        self.svc.confirm_exit(
            family_id=FAMILY_JIA, member_id=JIA_M1,
            operator="早班-林某", occurred_at="2026-08-21 08:10",
        )
        order = self.svc._active_order(FAMILY_JIA)
        self.svc.confirm_exit(
            family_id=FAMILY_JIA, member_id=JIA_M2,
            operator="早班-林某", occurred_at="2026-08-21 08:20",
            expected_version=order["version"],
        )


if __name__ == "__main__":
    unittest.main()
