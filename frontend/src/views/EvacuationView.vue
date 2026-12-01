<template>
  <section class="page evac-page" data-testid="evacuation-view">
    <header class="page-head">
      <div>
        <h2>灾民安置 · 在住家庭离场流转</h2>
        <p class="page-desc">
          登记拟撤离 → 现场确认退床 → 生成离场核销单 → 实际释放床位 → 候补家庭接纳 → 返住重分 → 凭接收结果关闭场所。
          人未离场的床不会释放，二次确认幂等不重复退床，换班后可从原核销单续办。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" type="button" data-testid="evac-refresh" @click="reload">刷新</button>
      </div>
    </header>

    <p v-if="message" class="evac-message" :class="messageKind" data-testid="evac-message">
      {{ message }}
    </p>

    <div class="stat-row">
      <article class="stat-card"><span class="stat-label">家庭总数</span><strong class="stat-value">{{ families.length }}</strong></article>
      <article class="stat-card"><span class="stat-label">在场人员</span><strong class="stat-value">{{ onSiteTotal }}</strong></article>
      <article class="stat-card"><span class="stat-label">空闲床位</span><strong class="stat-value">{{ board.free }}</strong></article>
      <article class="stat-card"><span class="stat-label">占用床位</span><strong class="stat-value">{{ board.occupied }}</strong></article>
      <article class="stat-card"><span class="stat-label">处理中核销单</span><strong class="stat-value">{{ activeOrderCount }}</strong></article>
      <article class="stat-card"><span class="stat-label">累计实际释放床数</span><strong class="stat-value">{{ releasedTotal }}</strong></article>
    </div>

    <div class="evac-tabs">
      <button
        v-for="tab in tabs"
        :key="tab.key"
        class="btn"
        :class="{ primary: activeTab === tab.key }"
        type="button"
        :data-testid="`tab-${tab.key}`"
        @click="activeTab = tab.key"
      >
        {{ tab.label }}
      </button>
    </div>

    <!-- 家庭与成员办理 -->
    <div v-if="activeTab === 'families'" class="evac-panel">
      <h3>安置家庭列表（点击「离场办理」进入成员退床）</h3>
      <table class="data-table">
        <thead>
          <tr>
            <th>家庭</th><th>办理状态</th><th>在场/总数</th><th>在场床位</th>
            <th>候补顺位</th><th>当前核销单</th><th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="family in families" :key="family.id" :data-testid="`family-row-${family.id}`">
            <td>{{ family.family_name }}（{{ family.family_no }}）</td>
            <td><span class="status-tag" :data-status="family.status">{{ family.status }}</span></td>
            <td>{{ family.在场人数 }} / {{ family.member_count }}（已离场 {{ family.已离场人数 }}）</td>
            <td>{{ family.在场床位.length ? family.在场床位.join('、') : '—' }}</td>
            <td>{{ family.waitlist_rank ?? '—' }}</td>
            <td>{{ family.active_order_no ?? '—' }}</td>
            <td class="row-actions">
              <button
                v-if="family.status === '在住'"
                class="link" type="button"
                :data-testid="`register-${family.id}`"
                @click="onRegister(family)"
              >登记拟撤离</button>
              <button
                v-if="['拟撤离', '撤离中'].includes(family.status)"
                class="link" type="button"
                :data-testid="`open-exit-${family.id}`"
                @click="openExit(family)"
              >离场办理</button>
              <button
                v-if="family.status === '候补中'"
                class="link" type="button"
                :data-testid="`admit-${family.id}`"
                @click="onAdmit(family)"
              >候补入住</button>
              <button class="link" type="button" :data-testid="`detail-${family.id}`" @click="openFamily(family)">
                查看明细
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 床位看板 -->
    <div v-if="activeTab === 'beds'" class="evac-panel">
      <h3>床位看板（仅「空闲」床位可分配给候补/返住）</h3>
      <div class="bed-grid">
        <div
          v-for="bed in board.beds"
          :key="bed.id"
          class="bed-cell"
          :class="bed.status === '空闲' ? 'free' : 'occupied'"
          :data-testid="`bed-${bed.bed_no}`"
        >
          <strong>{{ bed.bed_no }}</strong>
          <span>{{ bed.status }}</span>
          <small v-if="bed.member_id != null">成员#{{ bed.member_id }}</small>
          <small v-else>{{ bed.remark }}</small>
        </div>
      </div>
    </div>

    <!-- 核销单 -->
    <div v-if="activeTab === 'orders'" class="evac-panel">
      <h3>离场核销单（换班后刷新，点回原单据继续处理未离场人员）</h3>
      <table class="data-table">
        <thead>
          <tr>
            <th>单号</th><th>家庭</th><th>状态</th><th>版本</th><th>接班办理人</th>
            <th>已释放床位</th><th>释放数</th><th>待处理成员</th><th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="order in orders" :key="order.id" :data-testid="`order-row-${order.id}`">
            <td>{{ order.order_no }}</td>
            <td>{{ order.family_name }}</td>
            <td><span class="status-tag" :data-status="order.status">{{ order.status }}</span></td>
            <td>v{{ order.version }}</td>
            <td>{{ order.shift_operator }}</td>
            <td>{{ order.released_beds.join('、') || '—' }}</td>
            <td>{{ order.released_count }}</td>
            <td>{{ order.pending_member_ids.length ? order.pending_member_ids.join('、') : '—' }}</td>
            <td class="row-actions">
              <button
                v-if="order.status === '处理中'"
                class="link" type="button"
                :data-testid="`handoff-${order.id}`"
                @click="onHandoff(order)"
              >换班交接</button>
              <button class="link" type="button" :data-testid="`order-detail-${order.id}`" @click="openOrder(order)">
                凭据明细
              </button>
            </td>
          </tr>
          <tr v-if="!orders.length"><td colspan="9" class="empty-state">暂无核销单，办理首人退床后自动生成。</td></tr>
        </tbody>
      </table>
    </div>

    <!-- 候补 / 返住 / 关闭 -->
    <div v-if="activeTab === 'ops'" class="evac-panel">
      <h3>候补家庭</h3>
      <table class="data-table">
        <thead><tr><th>家庭</th><th>人数</th><th>顺位</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="family in waitlist" :key="family.id">
            <td>{{ family.family_name }}</td><td>{{ family.member_count }}</td>
            <td>{{ family.waitlist_rank }}</td>
            <td class="row-actions">
              <button class="link" type="button" @click="onAdmit(family)">按实际释放床位办理入住</button>
            </td>
          </tr>
          <tr v-if="!waitlist.length"><td colspan="4" class="empty-state">当前无候补家庭。</td></tr>
        </tbody>
      </table>

      <h3 class="evac-sub">返住登记（转运失败折返，保留旧离场凭据）</h3>
      <div class="evac-inline">
        <label>原已离场成员ID
          <input v-model="readmitForm.original_member_id" data-testid="readmit-member-id" type="number" />
        </label>
        <label>原因
          <input v-model="readmitForm.reason" data-testid="readmit-reason" placeholder="如：临时转运失败" />
        </label>
        <button class="btn primary" type="button" data-testid="readmit-submit" @click="onReadmit">登记重新入住</button>
      </div>

      <h3 class="evac-sub">场所关闭（须先落实接收场所并取得接收结果）</h3>
      <div class="evac-inline">
        <label>接收场所ID
          <input v-model="closeForm.target_shelter_id" data-testid="close-target" type="number" />
        </label>
        <label>移交人数
          <input v-model="closeForm.headcount" data-testid="close-headcount" type="number" />
        </label>
        <button class="btn" type="button" data-testid="transfer-request" @click="onTransferRequest">发起移交申请</button>
        <button class="btn primary" type="button" data-testid="close-site" @click="onCloseSite">尝试关闭本场</button>
      </div>
      <p class="evac-hint">
        移交申请发出后，需由接收场所在「移交记录」中确认接收，关闭接口才会放行；
        仍有未离场或返住人员且无有效接收结果时会被拒绝。
      </p>
      <table class="data-table">
        <thead><tr><th>移交ID</th><th>接收场所</th><th>人数</th><th>接收结果</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="transfer in transfers" :key="transfer.id">
            <td>#{{ transfer.id }}</td>
            <td>{{ transfer.target_shelter_name }}</td>
            <td>{{ transfer.headcount }}</td>
            <td>{{ transfer.accept_result ?? '待接收' }}</td>
            <td class="row-actions">
              <button
                v-if="!transfer.accept_result"
                class="link" type="button"
                :data-testid="`accept-${transfer.id}`"
                @click="onAcceptTransfer(transfer)"
              >确认接收</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 台账 -->
    <div v-if="activeTab === 'ledger'" class="evac-panel">
      <h3>床位事件台账（入住 / 退床释放 / 候补入住 / 返住 / 移交退床）</h3>
      <table class="data-table">
        <thead>
          <tr><th>序号</th><th>床位</th><th>事件</th><th>成员</th><th>家庭</th><th>核销单</th><th>办理人</th><th>时间</th><th>说明</th></tr>
        </thead>
        <tbody>
          <tr v-for="event in events" :key="event.id" :data-testid="`ledger-${event.seq}`">
            <td>{{ event.seq }}</td><td>{{ event.bed_no ?? '—' }}</td>
            <td><span class="status-tag" :data-event="event.event_type">{{ event.event_type }}</span></td>
            <td>{{ event.member_id ?? '—' }}</td><td>{{ event.family_id ?? '—' }}</td>
            <td>{{ event.order_no ?? '—' }}</td><td>{{ event.operator }}</td>
            <td>{{ event.occurred_at }}</td><td>{{ event.remark }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 成员退床弹窗 -->
    <div v-if="exitTarget" class="modal-backdrop" data-testid="exit-modal">
      <form class="modal" @submit.prevent>
        <h3>离场办理 · {{ exitTarget.family_name }}</h3>
        <p class="evac-hint">
          当前核销单：{{ exitTarget.active_order_no ?? '尚未生成（首人退床时创建）' }}
          <span v-if="exitContext.active_order">版本 v{{ exitContext.active_order?.version }}</span>
        </p>
        <table class="data-table">
          <thead><tr><th>成员</th><th>床位</th><th>状态</th><th>现场确认</th></tr></thead>
          <tbody>
            <tr v-for="member in exitContext.members" :key="member.id">
              <td>{{ member.name }}（#{{ member.id }}）</td>
              <td>{{ member.bed_no ?? '—' }}</td>
              <td><span class="status-tag" :data-status="member.status">{{ member.status }}</span></td>
              <td>
                <button
                  class="link" type="button"
                  :disabled="member.status === '候补中'"
                  :data-testid="`exit-member-${member.id}`"
                  @click="submitExitOne(member)"
                >
                  {{ member.status === '已离场' ? '再次确认（幂等）' : '确认退床离场' }}
                </button>
              </td>
            </tr>
          </tbody>
        </table>
        <label class="evac-sub">办理人
          <input v-model="exitForm.operator" data-testid="exit-operator" />
        </label>
        <label class="evac-sub">时间
          <input v-model="exitForm.occurred_at" data-testid="exit-time" />
        </label>
        <label class="evac-sub">备注（补传说明）
          <input v-model="exitForm.remark" data-testid="exit-remark" placeholder="如：第三人延迟离场补传" />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="exitTarget = null">关闭</button>
        </div>
      </form>
    </div>

    <!-- 家庭明细弹窗 -->
    <div v-if="familyDetail" class="modal-backdrop" data-testid="family-modal">
      <div class="modal">
        <h3>家庭明细 · {{ familyDetail.family.family_name }}</h3>
        <table class="data-table">
          <thead><tr><th>成员</th><th>证件</th><th>床位</th><th>状态</th><th>入住</th><th>离场</th></tr></thead>
          <tbody>
            <tr v-for="member in familyDetail.members" :key="member.id">
              <td>{{ member.name }}</td><td>{{ member.identity_no }}</td>
              <td>{{ member.bed_no ?? '—' }}</td><td>{{ member.status }}</td>
              <td>{{ member.admitted_at ?? '—' }}</td><td>{{ member.left_at ?? '—' }}</td>
            </tr>
          </tbody>
        </table>
        <div class="page-actions"><button class="btn" type="button" @click="familyDetail = null">关闭</button></div>
      </div>
    </div>

    <!-- 核销单凭据弹窗 -->
    <div v-if="orderDetail" class="modal-backdrop" data-testid="order-modal">
      <div class="modal">
        <h3>核销凭据 · {{ orderDetail.order.order_no }}</h3>
        <p class="evac-hint">
          状态 {{ orderDetail.order.status }}，版本 v{{ orderDetail.order.version }}，
          实际释放 {{ orderDetail.order.released_count }} 张床
        </p>
        <table class="data-table">
          <thead><tr><th>床位</th><th>事件</th><th>成员</th><th>办理人</th><th>时间</th></tr></thead>
          <tbody>
            <tr v-for="event in orderDetail.confirmations" :key="event.id">
              <td>{{ event.bed_no }}</td><td>{{ event.event_type }}</td>
              <td>#{{ event.member_id }}</td><td>{{ event.operator }}</td><td>{{ event.occurred_at }}</td>
            </tr>
          </tbody>
        </table>
        <div class="page-actions"><button class="btn" type="button" @click="orderDetail = null">关闭</button></div>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  acceptTransfer,
  admitWaitlist,
  closeSite,
  confirmExit,
  getBedBoard,
  getBedEvents,
  getFamilyDetail,
  getOrderDetail,
  getReleasedCount,
  getWaitlist,
  handoffOrder,
  listFamilies,
  listOrders,
  listTransfers,
  readmitMember,
  registerEvacuation,
  requestTransfer,
} from '@/api/evacuation'
import type { BedEvent, EvacBed, EvacFamily, EvacMember, EvacOrder, EvacTransfer } from '@/api/evacuation'

const AFFILIATE_ID = 1
const now = () => new Date().toISOString().slice(0, 16).replace('T', ' ')

const tabs = [
  { key: 'families', label: '家庭办理' },
  { key: 'beds', label: '床位看板' },
  { key: 'orders', label: '离场核销单' },
  { key: 'ops', label: '候补/返住/关闭' },
  { key: 'ledger', label: '床位台账' },
] as const

const activeTab = ref<(typeof tabs)[number]['key']>('families')
const families = ref<EvacFamily[]>([])
const orders = ref<EvacOrder[]>([])
const waitlist = ref<EvacFamily[]>([])
const events = ref<BedEvent[]>([])
const transfers = ref<EvacTransfer[]>([])
const board = ref<{ total: number; free: number; occupied: number; free_beds: string[]; beds: EvacBed[] }>({
  total: 0, free: 0, occupied: 0, free_beds: [], beds: [],
})
const releasedTotal = ref(0)
const message = ref('')
const messageKind = ref<'ok' | 'err'>('ok')

const exitTarget = ref<EvacFamily | null>(null)
const exitContext = ref<{ members: EvacMember[]; active_order: EvacOrder | null }>({ members: [], active_order: null })
const exitForm = ref({ operator: '值班员', occurred_at: now(), remark: '' })
const familyDetail = ref<Awaited<ReturnType<typeof getFamilyDetail>>['data'] | null>(null)
const orderDetail = ref<Awaited<ReturnType<typeof getOrderDetail>>['data'] | null>(null)
const readmitForm = ref({ original_member_id: '', reason: '临时转运失败折返' })
const closeForm = ref({ target_shelter_id: 2, headcount: 1 })

const onSiteTotal = computed(() => families.value.reduce((sum, item) => sum + item.在场人数, 0))
const activeOrderCount = computed(() => orders.value.filter((item) => item.status === '处理中').length)

function notify(text: string, ok = true) {
  message.value = text
  messageKind.value = ok ? 'ok' : 'err'
}

async function reload() {
  const [familyRes, orderRes, waitRes, boardRes, eventRes, transferRes, releasedRes] = await Promise.all([
    listFamilies(AFFILIATE_ID),
    listOrders(),
    getWaitlist(AFFILIATE_ID),
    getBedBoard(AFFILIATE_ID),
    getBedEvents(),
    listTransfers(),
    getReleasedCount(),
  ])
  families.value = familyRes.data ?? []
  orders.value = orderRes.data ?? []
  waitlist.value = waitRes.data ?? []
  board.value = boardRes.data ?? board.value
  events.value = (eventRes.data ?? []).slice().sort((a, b) => a.seq - b.seq)
  transfers.value = transferRes.data ?? []
  releasedTotal.value = releasedRes.data?.released_bed_count ?? 0
}

async function onRegister(family: EvacFamily) {
  const res = await registerEvacuation(family.id, '值班员', now())
  notify(res.message, res.ok)
  await reload()
}

async function openExit(family: EvacFamily) {
  exitTarget.value = family
  exitForm.value = { operator: family.active_order_no ? '接班值班员' : '值班员', occurred_at: now(), remark: '' }
  const detail = await getFamilyDetail(family.id)
  if (detail.ok && detail.data) {
    exitContext.value = {
      members: detail.data.members,
      active_order: detail.data.active_order,
    }
  }
}

async function submitExitOne(member: { id: number; status: string }) {
  if (!exitTarget.value) return
  const activeOrder = exitContext.value.active_order
  const res = await confirmExit({
    family_id: exitTarget.value.id,
    member_id: member.id,
    operator: exitForm.value.operator,
    occurred_at: exitForm.value.occurred_at,
    expected_version: activeOrder ? activeOrder.version : null,
    remark: exitForm.value.remark,
  })
  notify(res.message, res.ok)
  await reload()
  if (res.ok && exitTarget.value) {
    const detail = await getFamilyDetail(exitTarget.value.id)
    if (detail.ok && detail.data) {
      exitContext.value = { members: detail.data.members, active_order: detail.data.active_order }
      const refreshed = families.value.find((item) => item.id === exitTarget.value?.id)
      if (refreshed) exitTarget.value = refreshed
    }
  }
}

async function onHandoff(order: EvacOrder) {
  const res = await handoffOrder(order.id, '接班值班员', now())
  notify(res.message, res.ok)
  await reload()
}

async function onAdmit(family: EvacFamily) {
  const res = await admitWaitlist(family.id, '值班员', now())
  notify(res.message, res.ok)
  await reload()
}

async function onReadmit() {
  const originalMemberId = Number(readmitForm.value.original_member_id)
  if (!originalMemberId) {
    notify('请填写原已离场成员ID', false)
    return
  }
  const res = await readmitMember({
    original_member_id: originalMemberId,
    operator: '值班员',
    occurred_at: now(),
    reason: readmitForm.value.reason,
  })
  notify(res.message, res.ok)
  await reload()
}

async function onTransferRequest() {
  const res = await requestTransfer({
    affiliateId: AFFILIATE_ID,
    target_shelter_id: Number(closeForm.value.target_shelter_id),
    operator: '场所管理员',
    occurred_at: now(),
    headcount: Number(closeForm.value.headcount),
  })
  notify(res.message, res.ok)
  await reload()
}

async function onAcceptTransfer(transfer: EvacTransfer) {
  const res = await acceptTransfer(transfer.id, '接收场所值班员', now())
  notify(res.message, res.ok)
  await reload()
}

async function onCloseSite() {
  // 取最近一笔移交：已取得接收结果的才能支撑关闭，未接收的会被后端拒绝并提示。
  const latestTransfer = transfers.value.length
    ? transfers.value[transfers.value.length - 1]
    : null
  const transferId = latestTransfer ? latestTransfer.id : null
  const res = await closeSite({
    affiliateId: AFFILIATE_ID,
    operator: '场所管理员',
    occurred_at: now(),
    transfer_id: transferId,
  })
  notify(res.message, res.ok)
  await reload()
}

async function openFamily(family: EvacFamily) {
  const res = await getFamilyDetail(family.id)
  familyDetail.value = res.ok ? res.data : null
  if (!res.ok) notify(res.message, false)
}

async function openOrder(order: EvacOrder) {
  const res = await getOrderDetail(order.id)
  orderDetail.value = res.ok ? res.data : null
  if (!res.ok) notify(res.message, false)
}

onMounted(reload)
</script>

<style scoped>
.evac-tabs { display: flex; gap: 8px; flex-wrap: wrap; margin: 12px 0; }
.evac-panel { background: #fff; border: 1px solid var(--border); border-radius: 8px; padding: 14px; margin-bottom: 16px; }
.evac-panel h3 { margin: 0 0 10px; font-size: 15px; }
.evac-sub { margin-top: 16px; }
.evac-inline { display: flex; gap: 10px; flex-wrap: wrap; align-items: end; margin-bottom: 10px; }
.evac-inline label { display: flex; flex-direction: column; font-size: 12px; gap: 4px; }
.evac-inline input { padding: 6px 8px; border: 1px solid var(--border); border-radius: 6px; min-width: 160px; }
.evac-hint { font-size: 12px; color: #64748b; margin: 6px 0; }
.evac-message { padding: 8px 12px; border-radius: 6px; font-size: 13px; }
.evac-message.ok { background: #ecfdf5; color: #047857; border: 1px solid #a7f3d0; }
.evac-message.err { background: #fef2f2; color: #b91c1c; border: 1px solid #fecaca; }
.status-tag { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px; background: #f1f5f9; color: #334155; }
.status-tag[data-status='已撤离'], .status-tag[data-status='已核销'], .status-tag[data-event='退床释放'], .status-tag[data-event='移交退床'] {
  background: #ecfdf5; color: #047857;
}
.status-tag[data-status='拟撤离'], .status-tag[data-status='处理中'], .status-tag[data-status='撤离中'] {
  background: #fffbeb; color: #b45309;
}
.status-tag[data-status='候补中'] { background: #eff6ff; color: #1d4ed8; }
.status-tag[data-status='返住在住'], .status-tag[data-event='返住分配'] { background: #fef2f2; color: #b91c1c; }
.bed-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(120px, 1fr)); gap: 10px; }
.bed-cell { border: 1px solid var(--border); border-radius: 8px; padding: 10px; display: flex; flex-direction: column; gap: 4px; }
.bed-cell.free { background: #ecfdf5; border-color: #a7f3d0; }
.bed-cell.occupied { background: #fff7ed; border-color: #fed7aa; }
.bed-cell small { color: #64748b; }
.row-actions { white-space: nowrap; }
.link { background: none; border: none; color: var(--brand); cursor: pointer; padding: 2px 4px; }
.link:disabled { color: #94a3b8; cursor: not-allowed; }
.empty-state { text-align: center; color: #94a3b8; }
</style>
