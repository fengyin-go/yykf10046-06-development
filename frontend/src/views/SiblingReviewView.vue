<template>
  <section class="page sibling-page" data-module="sibling-review">
    <header class="page-head">
      <div>
        <h2>同级类别复核区间</h2>
        <p class="page-desc">
          负责人设置同级类别的分差复核区间后，同一父级下两项接近得分（如物流 79、售后 78，分差 1）
          会自动分流生成候选复核单；候选类别与各自父级说明取自同一次分类树读取，
          人工按实际类别身份核对入选类别及共用业务解释。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" type="button" data-testid="sibling-refresh" @click="reloadAll">刷新数据</button>
      </div>
    </header>

    <div class="stat-row">
      <article class="stat-card"><span class="stat-label">复核区间设置</span><strong class="stat-value">{{ configs.length }}</strong></article>
      <article class="stat-card"><span class="stat-label">待复核候选单</span><strong class="stat-value">{{ countByStatus('待复核') }}</strong></article>
      <article class="stat-card"><span class="stat-label">复查中断</span><strong class="stat-value">{{ countByStatus('复查中断') }}</strong></article>
      <article class="stat-card"><span class="stat-label">已办结</span><strong class="stat-value">{{ countByStatus('已办结') }}</strong></article>
    </div>

    <div class="work-grid">
      <section class="panel">
        <h3 class="panel-title">① 负责人设置复核区间</h3>
        <form class="analysis-form sibling-form" data-testid="band-form" @submit.prevent="createConfig">
          <label>配置名称
            <input v-model="bandForm.配置名称" data-testid="band-name" placeholder="如：同级接近复核区间" required />
          </label>
          <label>负责人
            <input v-model="bandForm.负责人" data-testid="band-owner" placeholder="负责人姓名" />
          </label>
          <label>分差阈值
            <input v-model.number="bandForm.分差阈值" type="number" step="any" min="0" data-testid="band-threshold" required />
          </label>
          <label>区间下限
            <input v-model.number="bandForm.区间下限" type="number" step="any" min="0" />
          </label>
          <label>区间上限
            <input v-model.number="bandForm.区间上限" type="number" step="any" min="0" />
          </label>
          <label>适用类别范围（父级）
            <input v-model="bandForm.适用类别范围" data-testid="band-scope" placeholder="如：客服中心" />
          </label>
          <button class="btn primary" type="submit" data-testid="band-submit" :disabled="savingBand">
            {{ savingBand ? '保存中…' : '保存设置' }}
          </button>
        </form>
        <div class="table-scroll">
          <table class="data-table">
            <thead>
              <tr><th>配置名称</th><th>区间</th><th>分差阈值</th><th>适用范围</th><th>负责人</th><th>状态</th></tr>
            </thead>
            <tbody>
              <tr v-for="c in configs" :key="String(c.id)" :data-testid="`band-row-${c.id}`">
                <td>{{ c.配置名称 ?? '—' }}</td>
                <td>{{ c.区间下限 ?? '—' }} ~ {{ c.区间上限 ?? '—' }}</td>
                <td>{{ c.分差阈值 ?? c.阈值 ?? '—' }}</td>
                <td>{{ c.适用类别范围 ?? c.适用类别 ?? '全部' }}</td>
                <td>{{ c.负责人 ?? '—' }}</td>
                <td>{{ c.status ?? '草稿' }}</td>
              </tr>
              <tr v-if="!configs.length"><td colspan="6" class="empty-state">还没有复核区间设置</td></tr>
            </tbody>
          </table>
        </div>
      </section>

      <section class="panel">
        <h3 class="panel-title">② 发起同级分流（两项得分）</h3>
        <form class="analysis-form sibling-form" data-testid="prepare-form" @submit.prevent="prepare">
          <label>使用区间
            <select v-model="prepareForm.config_id" data-testid="prepare-config">
              <option value="">最近设置（自动选择）</option>
              <option v-for="c in configs" :key="String(c.id)" :value="String(c.id)">
                {{ c.配置名称 }}（{{ c.区间下限 }}~{{ c.区间上限 }}）
              </option>
            </select>
          </label>
          <label>范围覆盖（可选）
            <input v-model="prepareForm.scope" data-testid="prepare-scope" placeholder="如：客服中心" />
          </label>
          <label>候选 A 类别身份 / 名称
            <input v-model="prepareForm.aCategory" data-testid="prepare-a-name" placeholder="类别 ID 或名称，如 5 / 物流" required />
          </label>
          <label>候选 A 得分
            <input v-model.number="prepareForm.aScore" type="number" step="any" data-testid="prepare-a-score" required />
          </label>
          <label>候选 B 类别身份 / 名称
            <input v-model="prepareForm.bCategory" data-testid="prepare-b-name" placeholder="类别 ID 或名称，如 6 / 售后" required />
          </label>
          <label>候选 B 得分
            <input v-model.number="prepareForm.bScore" type="number" step="any" data-testid="prepare-b-score" required />
          </label>
          <button class="btn primary" type="submit" data-testid="prepare-submit" :disabled="preparing">
            {{ preparing ? '分流中…' : '生成分流候选单' }}
          </button>
        </form>
        <p v-if="notice" class="notice" :class="noticeOk ? 'notice-ok' : 'notice-warn'" data-testid="sibling-notice">{{ notice }}</p>
      </section>
    </div>

    <section class="panel">
      <h3 class="panel-title">③ 候选复核单与人工核对（{{ tickets.length }}）</h3>
      <div v-if="errorMessage" class="error-text" role="alert">{{ errorMessage }}</div>
      <div class="ticket-list">
        <article
          v-for="t in tickets"
          :key="String(t.id)"
          class="ticket-card"
          :class="`ticket-${statusKey(t.status)}`"
          :data-testid="`ticket-${t.id}`"
          :data-status="t.status"
        >
          <header class="ticket-head">
            <div class="ticket-title">
              <strong>{{ t.工单编号 ?? `候选单 #${t.id}` }}</strong>
              <span class="badge" :class="`badge-${statusKey(t.status)}`">{{ t.status }}</span>
            </div>
            <div class="ticket-meta">
              <span>树版本：<code>{{ t.树版本 ?? t.tree_version ?? '—' }}</code></span>
              <span>父级：{{ t.父级类别 ?? '—' }}</span>
              <span>分差：<b>{{ t.分差 ?? '—' }}</b> / 门槛 {{ t.阈值 ?? '—' }}</span>
            </div>
            <p v-if="t.共用业务解释" class="shared-explain">共用业务解释（父级判定说明）：{{ t.共用业务解释 }}</p>
            <p v-if="t.中断原因" class="interrupt-reason">中断原因：{{ t.中断原因 }}</p>
          </header>

          <div class="options-grid">
            <label
              v-for="(opt, idx) in (t.候选选项 ?? [])"
              :key="String(opt.category_id ?? opt.类别名称 ?? idx)"
              class="option-card"
              :class="{
                'option-selected': isChosen(t, opt),
                'option-picked-radio': selectedOf(t.id) === String(opt.category_id ?? opt.类别名称),
              }"
              :data-testid="`ticket-${t.id}-option-${idx}`"
            >
              <input
                type="radio"
                :name="`choose-${t.id}`"
                :value="String(opt.category_id ?? opt.类别名称)"
                :checked="selectedOf(t.id) === String(opt.category_id ?? opt.类别名称)"
                :disabled="t.status === '已办结' || t.status === '已撤回'"
                @change="choose(t, opt)"
              />
              <div class="option-body">
                <div class="option-name">
                  {{ opt.类别名称 ?? opt.name ?? '未命名' }}
                  <span class="option-score">{{ opt.得分 ?? opt.score ?? '—' }} 分</span>
                </div>
                <div class="option-identity">实际身份：{{ opt.类别身份 ?? opt.category_code ?? `#${opt.category_id ?? '?'}` }}</div>
                <div class="option-parent">父级：{{ opt.父级类别 ?? opt.parent_name ?? '—' }}</div>
                <div v-if="opt.父级说明" class="option-desc">父级说明：{{ opt.父级说明 }}</div>
                <div v-if="opt.判定说明" class="option-desc">类别判定：{{ opt.判定说明 }}</div>
              </div>
              <span v-if="isChosen(t, opt)" class="chosen-flag">✓ 办结入选</span>
            </label>
          </div>

          <div v-if="t.status === '已办结' && t.办结展示" class="done-bar" data-testid="done-summary">
            <span>办结入选：<b>{{ t.办结展示.入选类别 ?? t.入选类别 }}</b></span>
            <span>触发两项原分：<b>{{ formatScores(t.办结展示.两项原分 ?? t.原分) }}</b></span>
            <span>办结时间：{{ t.办结时间 ?? '—' }}</span>
            <span v-if="t.复核人员">复核人：{{ t.复核人员 }}</span>
            <span v-if="t.复核意见">意见：{{ t.复核意见 }}</span>
          </div>

          <div v-if="t.status !== '已办结' && t.status !== '已撤回'" class="review-bar">
            <input
              v-model="reviewerMap[t.id]"
              class="review-input"
              data-testid="reviewer-input"
              placeholder="复核人员"
            />
            <input
              v-model="opinionMap[t.id]"
              class="review-input wide"
              data-testid="opinion-input"
              placeholder="核对意见（可选）"
            />
            <input
              v-model="reasonMap[t.id]"
              class="review-input wide"
              data-testid="reason-input"
              :placeholder="t.status === '复查中断' ? '中断/冲突原因' : '证据冲突中断原因（可选）'"
            />
            <div class="row-actions ticket-actions">
              <button class="btn primary" type="button" :data-testid="`complete-${t.id}`" @click="complete(t)">办结并入选</button>
              <button v-if="t.status === '待复核'" class="btn" type="button" :data-testid="`interrupt-${t.id}`" @click="interrupt(t)">证据冲突中断</button>
              <button v-if="t.status === '复查中断'" class="btn primary" type="button" :data-testid="`resume-${t.id}`" @click="resume(t)">继续复查</button>
              <button class="btn ghost" type="button" :data-testid="`reprepare-${t.id}`" @click="reprepare(t)">按同树版本重新准备</button>
            </div>
          </div>

          <div v-else class="review-bar closed-bar">
            <span v-if="t.status === '已撤回'">该候选单已撤回，发起时选项仍留档可查。</span>
            <button v-if="t.status === '已办结'" class="btn ghost" type="button" :data-testid="`reprepare-done-${t.id}`" @click="reprepare(t)">按原参数重新准备一单</button>
          </div>
        </article>

        <p v-if="!tickets.length" class="empty-state">暂无候选复核单：先在上方设置复核区间并发起两项得分分流。</p>
      </div>
    </section>

    <footer class="page-foot">
      <span>同级复核 · 候选单按类别身份留档，更名/移动不影响历史选项</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'

import { request } from '@/api/client'

interface SiblingOption {
  category_id?: number | null
  类别身份?: string | null
  category_code?: string | null
  类别名称?: string
  name?: string
  得分?: number
  score?: number
  父级类别?: string
  parent_name?: string
  父级说明?: string
  parent_description?: string
  判定说明?: string
  [key: string]: unknown
}

interface DoneView {
  入选类别?: string
  两项原分?: number[]
  [key: string]: unknown
}

interface Ticket {
  id: number
  工单编号?: string
  status: string
  树版本?: string
  tree_version?: string
  父级类别?: string
  共用业务解释?: string
  中断原因?: string | null
  复核人员?: string | null
  复核意见?: string | null
  办结时间?: string | null
  选中类别ID?: number | null
  入选类别?: string | null
  原分?: number[]
  分差?: number
  阈值?: number
  候选选项?: SiblingOption[]
  办结展示?: DoneView | null
  [key: string]: unknown
}

interface BandConfig {
  id: number
  配置名称?: string
  负责人?: string
  区间下限?: number | string | null
  区间上限?: number | string | null
  分差阈值?: number | string | null
  阈值?: number | string | null
  适用类别范围?: string
  适用类别?: string
  status?: string
}

interface ListResult<T> {
  items: T[]
  total: number
}

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init)
  const data = (await response.json().catch(() => ({}))) as Record<string, unknown>
  if (!response.ok) {
    const detail = typeof data.detail === 'string' ? data.detail : `接口返回 ${response.status}`
    throw new Error(detail)
  }
  return data as T
}

async function postJson<T>(path: string, body: Record<string, unknown>): Promise<T> {
  return api<T>(path, { method: 'POST', body: JSON.stringify(body) })
}

const configs = ref<BandConfig[]>([])
const tickets = ref<Ticket[]>([])
const errorMessage = ref('')
const notice = ref('')
const noticeOk = ref(true)
const savingBand = ref(false)
const preparing = ref(false)

const selectedMap = reactive<Record<number, string>>({})
const reviewerMap = reactive<Record<number, string>>({})
const opinionMap = reactive<Record<number, string>>({})
const reasonMap = reactive<Record<number, string>>({})

const bandForm = reactive({
  配置名称: '同级接近复核区间',
  负责人: '',
  分差阈值: 5,
  区间下限: 0,
  区间上限: 5,
  适用类别范围: '',
})

const prepareForm = reactive({
  config_id: '',
  scope: '',
  aCategory: '物流',
  aScore: 79,
  bCategory: '售后',
  bScore: 78,
})

function statusKey(status: string): string {
  return ({ 待复核: 'pending', 复查中断: 'interrupted', 已办结: 'done', 已撤回: 'withdrawn' } as Record<string, string>)[status] ?? 'unknown'
}

function countByStatus(status: string): number {
  return tickets.value.filter((t) => t.status === status).length
}

function formatScores(scores?: number[]): string {
  if (!scores || !scores.length) return '—'
  return scores.map((s) => String(s)).join(' / ')
}

function selectedOf(ticketId: number): string {
  return selectedMap[ticketId] ?? ''
}

function choose(ticket: Ticket, opt: SiblingOption): void {
  selectedMap[ticket.id] = String(opt.category_id ?? opt.类别名称 ?? '')
}

function isChosen(ticket: Ticket, opt: SiblingOption): boolean {
  if (ticket.status !== '已办结') return false
  const chosenId = ticket.选中类别ID
  if (chosenId != null && opt.category_id != null && Number(chosenId) === Number(opt.category_id)) return true
  return ticket.入选类别 != null && opt.类别名称 === ticket.入选类别
}

function showNotice(message: string, ok = true): void {
  notice.value = message
  noticeOk.value = ok
}

async function loadConfigs(): Promise<void> {
  const result = await api<ListResult<BandConfig>>('/api/sibling-review/configs')
  configs.value = result.items ?? []
}

async function loadTickets(): Promise<void> {
  const result = await api<ListResult<Ticket>>('/api/sibling-review/tickets?size=200')
  tickets.value = result.items ?? []
  for (const ticket of tickets.value) {
    if (selectedMap[ticket.id] === undefined && ticket.选中类别ID != null) {
      selectedMap[ticket.id] = String(ticket.选中类别ID)
    }
    if (reviewerMap[ticket.id] === undefined) reviewerMap[ticket.id] = ticket.复核人员 ?? ''
    if (opinionMap[ticket.id] === undefined) opinionMap[ticket.id] = ticket.复核意见 ?? ''
    if (reasonMap[ticket.id] === undefined) reasonMap[ticket.id] = ticket.中断原因 ?? ''
  }
}

async function reloadAll(): Promise<void> {
  errorMessage.value = ''
  try {
    await Promise.all([loadConfigs(), loadTickets()])
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '数据加载失败'
  }
}

async function createConfig(): Promise<void> {
  savingBand.value = true
  errorMessage.value = ''
  try {
    const payload: Record<string, unknown> = { ...bandForm }
    const result = await postJson<{ ok: boolean; message: string; entry?: BandConfig }>(
      '/api/sibling-review/configs', payload,
    )
    if (!result.ok) throw new Error(result.message)
    showNotice(result.message || '复核区间设置已保存')
    await loadConfigs()
    if (result.entry?.id != null) prepareForm.config_id = String(result.entry.id)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '设置保存失败'
  } finally {
    savingBand.value = false
  }
}

function categoryRef(raw: string): Record<string, unknown> {
  const text = raw.trim()
  if (/^\d+$/.test(text)) return { category_id: Number(text) }
  return { category: text }
}

async function prepare(): Promise<void> {
  preparing.value = true
  errorMessage.value = ''
  try {
    const body: Record<string, unknown> = {
      scores: [
        { ...categoryRef(prepareForm.aCategory), score: Number(prepareForm.aScore) },
        { ...categoryRef(prepareForm.bCategory), score: Number(prepareForm.bScore) },
      ],
    }
    if (prepareForm.config_id) body.config_id = Number(prepareForm.config_id)
    if (prepareForm.scope.trim()) body.scope = prepareForm.scope.trim()
    const result = await postJson<{
      ok: boolean
      triggered?: boolean
      message: string
      ticket?: Ticket
    }>('/api/sibling-review/prepare', body)
    if (result.triggered && result.ticket) {
      showNotice(`${result.message}（单号 ${result.ticket.工单编号 ?? result.ticket.id}）`, true)
      selectedMap[result.ticket.id] = String(
        (result.ticket.候选选项?.[0]?.category_id ?? ''),
      )
    } else {
      showNotice(result.message || '两项分差未达到复核条件', false)
    }
    await loadTickets()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '分流准备失败'
  } finally {
    preparing.value = false
  }
}

async function complete(ticket: Ticket): Promise<void> {
  const selection = selectedMap[ticket.id]
  if (!selection) {
    errorMessage.value = `请先在候选单 ${ticket.工单编号 ?? ticket.id} 中选择一个类别身份`
    return
  }
  errorMessage.value = ''
  try {
    const selectionValue: unknown = /^\d+$/.test(selection) ? Number(selection) : selection
    const result = await postJson<{ ok: boolean; message: string }>(
      `/api/sibling-review/tickets/${ticket.id}/complete`,
      {
        selected_category_id: selectionValue,
        复核人员: reviewerMap[ticket.id] ?? '',
        复核意见: opinionMap[ticket.id] ?? '',
      },
    )
    if (!result.ok) throw new Error(result.message)
    showNotice(result.message, true)
    await loadTickets()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '办结失败'
  }
}

async function interrupt(ticket: Ticket): Promise<void> {
  errorMessage.value = ''
  try {
    const result = await postJson<{ ok: boolean; message: string }>(
      `/api/sibling-review/tickets/${ticket.id}/interrupt`,
      { reason: reasonMap[ticket.id] ?? '', 复核人员: reviewerMap[ticket.id] ?? '' },
    )
    if (!result.ok) throw new Error(result.message)
    showNotice(result.message, true)
    await loadTickets()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '中断失败'
  }
}

async function resume(ticket: Ticket): Promise<void> {
  errorMessage.value = ''
  try {
    const result = await postJson<{ ok: boolean; message: string }>(
      `/api/sibling-review/tickets/${ticket.id}/resume`,
      { 复核人员: reviewerMap[ticket.id] ?? '' },
    )
    if (!result.ok) throw new Error(result.message)
    showNotice(result.message, true)
    await loadTickets()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '继续复查失败'
  }
}

async function reprepare(ticket: Ticket): Promise<void> {
  errorMessage.value = ''
  try {
    const result = await postJson<{ ok: boolean; message: string; ticket?: Ticket }>(
      `/api/sibling-review/tickets/${ticket.id}/reprepare`,
      {},
    )
    if (!result.ok) throw new Error(result.message)
    showNotice(result.message, true)
    await loadTickets()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '重新准备失败'
  }
}

onMounted(reloadAll)
</script>

<style scoped>
.work-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 14px;
  margin-bottom: 16px;
}
.panel {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px;
  margin-bottom: 16px;
}
.panel-title {
  margin: 0 0 12px;
  font-size: 15px;
  color: #344e40;
}
.sibling-form {
  margin: 0 0 12px;
  padding: 12px;
  align-items: flex-end;
}
.sibling-form label {
  flex: 1 1 150px;
  min-width: 140px;
}
.notice {
  margin: 8px 0 0;
  padding: 8px 12px;
  border-radius: 6px;
  font-size: 13px;
}
.notice-ok {
  background: #e7f4ec;
  color: #175849;
  border: 1px solid #b7d8c4;
}
.notice-warn {
  background: #fdf3e7;
  color: #8a5210;
  border: 1px solid #eccfa6;
}
.ticket-list {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.ticket-card {
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px;
  background: #fcfdfc;
}
.ticket-card.ticket-interrupted {
  border-color: #e0b36b;
  background: #fffdf8;
}
.ticket-card.ticket-done {
  border-color: #9ec7b0;
  background: #f7fbf8;
}
.ticket-head {
  margin-bottom: 10px;
}
.ticket-title {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  font-size: 15px;
}
.badge {
  font-size: 12px;
  padding: 2px 10px;
  border-radius: 999px;
  border: 1px solid var(--border);
  color: var(--muted);
  background: #f1f5f3;
}
.badge-pending { background: #e8f0fe; color: #1f5fbf; border-color: #b9d2f5; }
.badge-interrupted { background: #fdf0dd; color: #9a5b12; border-color: #eccfa6; }
.badge-done { background: #e3f3e9; color: #175849; border-color: #b7d8c4; }
.badge-withdrawn { background: #f1f2f4; color: #667085; }
.ticket-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
  margin-top: 6px;
  font-size: 12.5px;
  color: var(--muted);
}
.ticket-meta code {
  font-family: 'IBM Plex Mono', monospace;
  background: #eef2ef;
  padding: 1px 6px;
  border-radius: 4px;
}
.shared-explain,
.interrupt-reason {
  margin: 6px 0 0;
  font-size: 13px;
  color: #344e40;
}
.interrupt-reason { color: #9a5b12; }
.options-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
  gap: 10px;
  margin: 10px 0;
}
.option-card {
  position: relative;
  display: flex;
  gap: 10px;
  border: 1.5px solid var(--border);
  border-radius: 8px;
  padding: 12px;
  cursor: pointer;
  background: #fff;
  transition: border-color 0.15s, box-shadow 0.15s;
}
.option-card:hover { border-color: #708c70; }
.option-card.option-picked-radio {
  border-color: var(--brand);
  box-shadow: 0 0 0 2px rgb(23 88 73 / 12%);
}
.option-card.option-selected {
  border-color: #2f8f63;
  background: #f0f8f3;
}
.option-card input[type='radio'] { margin-top: 4px; }
.option-body { min-width: 0; font-size: 13px; }
.option-name { font-size: 15px; font-weight: 600; color: #1f2937; display: flex; justify-content: space-between; gap: 8px; }
.option-score { font-family: 'IBM Plex Mono', monospace; color: var(--brand); }
.option-identity,
.option-parent { color: var(--muted); font-size: 12px; margin-top: 3px; word-break: break-all; }
.option-desc { color: #475569; font-size: 12px; margin-top: 3px; }
.chosen-flag {
  position: absolute;
  top: 8px;
  right: 10px;
  font-size: 12px;
  color: #175849;
  font-weight: 600;
}
.review-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  border-top: 1px dashed var(--border);
  padding-top: 10px;
}
.review-input {
  flex: 0 1 150px;
  min-width: 120px;
  border: 1px solid #9eafa4;
  border-radius: 6px;
  padding: 8px;
  font: inherit;
  font-size: 13px;
}
.review-input.wide { flex: 1 1 220px; }
.ticket-actions { margin-left: auto; }
.done-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
  background: #eaf5ee;
  border: 1px solid #b7d8c4;
  border-radius: 8px;
  padding: 10px 12px;
  font-size: 13px;
  color: #175849;
  margin-bottom: 10px;
}
.closed-bar { justify-content: flex-end; }
@media (max-width: 900px) {
  .work-grid { grid-template-columns: 1fr; }
  .ticket-actions { margin-left: 0; width: 100%; }
}
</style>
