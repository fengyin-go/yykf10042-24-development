<template>
  <section class="wf-panel" :data-workflow="mode" data-testid="workflow-panel">
    <!-- ============ 信号测试：确认回查 + 实测凭据 ============ -->
    <template v-if="mode === 'signal'">
      <div class="wf-toolbar">
        <div class="wf-title">
          <h3>确认回查 · 信号实测确认凭据</h3>
          <p>记录员按原测试号核对服务器到底有没有收下读数；命中后发出凭据，重传与中断重试始终沿用同一办理号、原接收时间与检测设备。</p>
        </div>
        <div class="wf-form">
          <label class="wf-field">
            <span>原测试号 / 办理号</span>
            <input v-model="handlingNo" data-testid="case-no" placeholder="如 S19" @keydown.enter="doRecheck" />
          </label>
          <label class="wf-field wf-field-device">
            <span>重试检测设备（可空）</span>
            <input v-model="recvDevice" data-testid="case-device" placeholder="如 DEV-C8-OLD" />
          </label>
          <label class="wf-field wf-field-reading">
            <span>实测读数（可空）</span>
            <input v-model="recvReading" data-testid="case-reading" placeholder="如 45dB" />
          </label>
          <div class="wf-buttons">
            <button class="btn primary" data-testid="case-recheck" type="button" :disabled="busy" @click="doRecheck">
              {{ busy ? '处理中…' : '确认回查' }}
            </button>
            <button class="btn" data-testid="case-receive" type="button" :disabled="busy" @click="doReceive">上报/重传实测</button>
            <button class="btn" data-testid="case-credential" type="button" :disabled="busy" @click="doCredential">签发凭据</button>
            <button class="btn" data-testid="case-dismantle" type="button" :disabled="busy" @click="doDismantle">从旧设备待办发起拆检</button>
            <button class="btn ghost" data-testid="case-refresh" type="button" :disabled="busy" @click="loadCase()">刷新</button>
          </div>
        </div>
      </div>

      <div v-if="message" class="wf-message" :class="toneClass" data-testid="case-message" role="status">{{ message }}</div>

      <div v-if="caseData" class="wf-case" data-testid="case-card">
        <div class="wf-case-head">
          <div class="wf-case-titles">
            <strong data-testid="case-handling">{{ caseData.handling_no }}</strong>
            <span class="wf-badge" :data-phase="String(caseData.phase)" data-testid="case-phase">{{ caseData.phase }}</span>
            <span v-if="caseData.beacon" class="wf-chip">设备位号 {{ caseData.beacon }}</span>
          </div>
          <div class="wf-devices">
            <span class="wf-chip wf-chip-old">旧机：{{ caseData.old_device?.device_name || '—' }}（{{ caseData.old_device?.device_id || '无编号' }}）</span>
            <span class="wf-chip wf-chip-new">新 C8：{{ caseData.new_device?.device_name || '—' }}（{{ caseData.new_device?.device_id || '无编号' }}）</span>
          </div>
        </div>

        <div class="wf-grid">
          <article class="wf-block" data-testid="receipt-block">
            <h4>原实测回执（中断重试据此判断本笔已收/尚未登记）</h4>
            <template v-if="caseData.receipt">
              <dl class="wf-dl">
                <dt>读数</dt><dd data-testid="receipt-reading">{{ caseData.receipt.reading }}</dd>
                <dt>当时接收时间</dt><dd class="wf-mono" data-testid="receipt-time">{{ caseData.receipt.received_at }}</dd>
                <dt>检测设备</dt>
                <dd data-testid="receipt-device">{{ caseData.receipt.device_name || caseData.receipt.device_id }}（{{ caseData.receipt.device_id || '无编号' }}）</dd>
                <dt>回执号</dt><dd class="wf-mono">{{ caseData.receipt.receipt_id }}</dd>
                <dt>类型 / 重传次数</dt><dd>{{ caseData.receipt.kind || '现场实测' }} / {{ caseData.receipt.retransmit_count || 0 }}</dd>
              </dl>
            </template>
            <p v-else class="wf-empty" data-testid="receipt-empty">尚未查到已收下的实测（本笔尚未登记）</p>
          </article>

          <article class="wf-block" data-testid="credential-block">
            <h4>信号实测确认凭据（交通信检查销项）</h4>
            <template v-if="caseData.credential">
              <dl class="wf-dl">
                <dt>凭据号</dt><dd class="wf-cred-no" data-testid="credential-no-display">{{ caseData.credential.credential_no }}</dd>
                <dt>凭据标题</dt><dd>{{ caseData.credential.title }}</dd>
                <dt>对应读数</dt><dd>{{ caseData.credential.reading }}</dd>
                <dt>原接收时间</dt><dd class="wf-mono">{{ caseData.credential.received_at }}</dd>
                <dt>检测设备</dt><dd>{{ caseData.credential.device_name || caseData.credential.device_id }}</dd>
                <dt>签发时间</dt><dd class="wf-mono">{{ caseData.credential.issued_at }}</dd>
                <dt>状态</dt><dd>{{ caseData.credential.status }}</dd>
              </dl>
            </template>
            <p v-else class="wf-empty">回查命中已收下实测后自动签发；尚未收读数时没有凭据。</p>
          </article>
        </div>

        <article class="wf-block">
          <h4>确认请求记录（同一次补测的两次请求 / 重传）</h4>
          <div class="wf-table-scroll">
            <table class="wf-table" data-testid="request-table">
              <thead>
                <tr><th>序号</th><th>请求号</th><th>发送时间</th><th>回包状态</th><th>读数 / 设备</th><th>说明</th></tr>
              </thead>
              <tbody>
                <tr v-for="q in (caseData.requests || [])" :key="q.request_id">
                  <td>{{ q.seq }}</td>
                  <td class="wf-mono">{{ q.request_id }}</td>
                  <td class="wf-mono">{{ q.sent_at }}</td>
                  <td><span class="wf-tag" :class="respTagClass(q.response_state)">{{ q.response_state }}</span></td>
                  <td>{{ q.reading }} / {{ q.device_id }}</td>
                  <td class="wf-note-cell">{{ q.note }}</td>
                </tr>
                <tr v-if="!(caseData.requests && caseData.requests.length)">
                  <td colspan="6" class="wf-empty">暂无确认请求记录</td>
                </tr>
              </tbody>
            </table>
          </div>
        </article>

        <article class="wf-block">
          <h4>回查历史与关联单据</h4>
          <ul class="wf-log" data-testid="recheck-log">
            <li v-for="(e, i) in (caseData.rechecks || [])" :key="i">
              <span class="wf-mono">{{ e.at }}</span> · {{ e.actor }} ·
              <span :class="e.found ? 'wf-ok-text' : 'wf-bad-text'">
                <template v-if="e.found">命中 {{ e.reading }} ｜ 接收 {{ e.received_at }} ｜ 设备 {{ e.device_id }} ｜ 凭据 {{ e.credential_no }}</template>
                <template v-else>未找到实测（尚未登记）｜ 重试设备 {{ e.device_name || e.device_id || '—' }}</template>
              </span>
            </li>
            <li v-if="!(caseData.rechecks && caseData.rechecks.length)" class="wf-empty">暂无回查记录</li>
          </ul>
          <p class="wf-links">
            关联拆检单：<span data-testid="case-dismantle-links">{{ linkText(caseData.dismantle, 'dismantle') }}</span><br />
            关联通信记录：<span>{{ linkText(caseData.comm_records, 'comm') }}</span>
          </p>
        </article>
      </div>
    </template>

    <!-- ============ 通信检查：凭据销项 / 安排再测 ============ -->
    <template v-else-if="mode === 'commcheck'">
      <div class="wf-toolbar">
        <div class="wf-title">
          <h3>通信检查 · 凭据销项 / 安排再测</h3>
          <p>选择原通信记录，填入凭据号销项（留空则按关联办理号自动匹配有效凭据）；销项强制核对设备，旧机 45dB 不能替换设备后的新 C8 通过检查，结果回写通信待办。</p>
        </div>
        <div class="wf-form wf-form-wrap">
          <label class="wf-field">
            <span>通信记录（通信待办）</span>
            <select v-model.number="commId" data-testid="comm-select">
              <option v-for="r in rows" :key="String(r.id)" :value="Number(r.id)">
                {{ r.登记编号 }}｜{{ r.通信设备 }}｜{{ r.关联办理号 || '无办理号' }}｜{{ r.status }}{{ r.处置结果 ? `/${r.处置结果}` : '' }}
              </option>
            </select>
          </label>
          <label class="wf-field wf-field-cred">
            <span>凭据号（留空自动匹配）</span>
            <input v-model="credentialNo" data-testid="credential-no-input" placeholder="如 QZ-XH-S19-DEV-C8-OLD-45DB" />
          </label>
          <label class="wf-field wf-field-reason">
            <span>再测原因</span>
            <input v-model="retestReason" data-testid="retest-reason" placeholder="如凭据设备不一致 / 回查未命中" />
          </label>
          <div class="wf-buttons">
            <button class="btn primary" data-testid="comm-redeem" type="button" :disabled="busy || commId === null" @click="doRedeem">凭据销项</button>
            <button class="btn" data-testid="comm-retest" type="button" :disabled="busy || commId === null" @click="doRetest">安排再测</button>
          </div>
        </div>
      </div>

      <div v-if="message" class="wf-message" :class="toneClass" data-testid="comm-message" role="status">{{ message }}</div>

      <article v-if="selectedComm" class="wf-block wf-comm-card" data-testid="comm-card">
        <h4>
          原通信记录回写状态
          <span class="wf-badge" :data-phase="String(selectedComm.处置结果 || selectedComm.status)">
            {{ selectedComm.处置结果 || selectedComm.status }}
          </span>
        </h4>
        <dl class="wf-dl-grid">
          <div><dt>登记编号</dt><dd>{{ selectedComm.登记编号 }}</dd></div>
          <div><dt>通信设备</dt><dd>{{ selectedComm.通信设备 }}（{{ selectedComm.设备编号 || '未编号' }}）</dd></div>
          <div><dt>关联办理号</dt><dd>{{ selectedComm.关联办理号 || '—' }}</dd></div>
          <div><dt>凭据号</dt><dd class="wf-cred-no" data-testid="comm-card-cred">{{ selectedComm.凭据号 || '—' }}</dd></div>
          <div><dt>原接收时间</dt><dd class="wf-mono" data-testid="comm-card-time">{{ selectedComm.接收时间 || '—' }}</dd></div>
          <div><dt>凭据检测设备</dt><dd>{{ selectedComm.凭据检测设备 || '—' }}</dd></div>
          <div><dt>销项时间</dt><dd class="wf-mono">{{ selectedComm.销项时间 || '—' }}</dd></div>
          <div><dt>关联拆检</dt><dd>{{ selectedComm.关联拆检编号 || '—' }}</dd></div>
        </dl>
        <p class="wf-confirm-result" data-testid="comm-card-result">{{ selectedComm.确认结果 || '尚无确认结果回写' }}</p>
      </article>
    </template>

    <!-- ============ 拆检管理：资格分层说明 ============ -->
    <template v-else>
      <div class="wf-toolbar">
        <div class="wf-title">
          <h3>拆检与台架送检 · 资格分层</h3>
          <p>在下方记录行用动作办理：签收退役交接（机务）→ 提交台架送检（台架班）→ 核对进台架 → 完成拆检 / 原机补测。</p>
        </div>
      </div>
      <div v-if="message" class="wf-message" :class="toneClass" data-testid="dismantle-message" role="status">{{ message }}</div>
      <div class="wf-rules" data-testid="dismantle-rules">
        <article>
          <h4>① 准备申请已收下</h4>
          <p>从旧设备待办发起拆检即进入此阶段，只代表系统收下准备申请；台架班只提交送检申请，不指定先拆还是等确认。</p>
        </article>
        <article>
          <h4>② 退役交接已签收</h4>
          <p>机务独立签收旧机退役交接，仅证明旧机<b>有权送检</b>，不能证明 45dB 已收，也不能替新 C8 消项。</p>
        </article>
        <article>
          <h4>③ 已具备实际送检资格</h4>
          <p>回查到同一旧机、同一办理号的原实测与有效凭据（45dB + 原接收时间 + 检测设备），核对进台架通过后，才能作为现场备查并接着进台架。</p>
        </article>
        <article>
          <h4>④ 拆开与原机补测</h4>
          <p>旧机拆开后不能再补做本次现场实测；暂不拆则可在原机补测，补测后重新回查核对。任何拆检准备都不能关掉当前新 C8。</p>
        </article>
      </div>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'

import { runAction } from '@/api/backend-service'
import {
  arrangeCommRetest,
  createCaseDismantle,
  getCase,
  issueCredential,
  receiveConfirmation,
  recheckCase,
  redeemCommCredential,
} from '@/api/workflow'
import type { CaseSnapshot, EntryRow } from '@/data/types'

const props = defineProps<{ moduleKey: string; rows: EntryRow[] }>()
const emit = defineEmits<{ (e: 'changed'): void }>()

const mode = computed(() => props.moduleKey)
const busy = ref(false)
const message = ref('')
const tone = ref<'ok' | 'bad' | 'info'>('info')
const toneClass = computed(() => ({
  'tone-ok': tone.value === 'ok',
  'tone-bad': tone.value === 'bad',
  'tone-info': tone.value === 'info',
}))

const handlingNo = ref('S19')
const recvDevice = ref('')
const recvReading = ref('')
const caseData = ref<CaseSnapshot | null>(null)

const commId = ref<number | null>(null)
const credentialNo = ref('')
const retestReason = ref('')
const selectedComm = computed(
  () => props.rows.find((row) => Number(row.id) === commId.value) ?? null,
)

function setMessage(text: string, nextTone: 'ok' | 'bad' | 'info' = 'info') {
  message.value = text
  tone.value = nextTone
}

function errorText(error: unknown, fallback: string): string {
  return error instanceof Error ? error.message : fallback
}

function linkText(list: unknown, kind: 'dismantle' | 'comm'): string {
  if (!Array.isArray(list) || list.length === 0) {
    return kind === 'dismantle' ? '未发起' : '—'
  }
  return list
    .map((item: Record<string, any>) =>
      kind === 'dismantle'
        ? `${item['拆检编号']}（${item['拆检阶段']}）`
        : `${item['登记编号']}（${item['status']}/${item['处置结果'] || '待办'}）`,
    )
    .join('；')
}

function respTagClass(state?: string): string {
  if (!state) return ''
  if (state.includes('迟到') || state.includes('丢失')) return 'tag-warn'
  if (state.includes('送达') || state.includes('正常')) return 'tag-ok'
  return 'tag-info'
}

async function loadCase(silent = false) {
  const no = handlingNo.value.trim()
  if (!no) return
  try {
    const resp = await getCase(no)
    caseData.value = resp.case ?? null
    if (caseData.value) {
      recvReading.value = String(caseData.value.reading || recvReading.value || '')
      recvDevice.value = String(caseData.value.old_device?.device_id || recvDevice.value || '')
    } else if (!silent) {
      setMessage(resp.message || `办理号 ${no} 暂无回查台账`, 'info')
    }
  } catch (error) {
    if (!silent) setMessage(errorText(error, '案例读取失败'), 'bad')
  }
}

async function doRecheck() {
  const no = handlingNo.value.trim()
  if (!no) {
    setMessage('请先填写原测试号 / 办理号', 'bad')
    return
  }
  busy.value = true
  try {
    const resp = await recheckCase(no)
    caseData.value = resp.case ?? null
    setMessage(resp.message || '回查完成', resp.found ? 'ok' : 'info')
    emit('changed')
  } catch (error) {
    setMessage(errorText(error, '确认回查失败'), 'bad')
  } finally {
    busy.value = false
  }
}

async function doReceive() {
  const no = handlingNo.value.trim()
  if (!no) {
    setMessage('请先填写原测试号 / 办理号', 'bad')
    return
  }
  busy.value = true
  try {
    const payload: Record<string, string | boolean | undefined> = {}
    if (recvReading.value.trim()) payload.reading = recvReading.value.trim()
    if (recvDevice.value.trim()) payload.device_id = recvDevice.value.trim()
    const received = await receiveConfirmation(no, payload)
    if (!received.ok) {
      setMessage(received.message || '实测确认上报失败', 'bad')
      return
    }
    // 收下/重传后立即回查：命中即签发或取回同一凭据与原接收时间。
    const rechecked = await recheckCase(no)
    caseData.value = rechecked.case ?? received.case ?? null
    setMessage(
      [received.message, rechecked.message].filter(Boolean).join(' '),
      rechecked.found ? 'ok' : 'info',
    )
    emit('changed')
  } catch (error) {
    setMessage(errorText(error, '实测上报 / 重传失败'), 'bad')
  } finally {
    busy.value = false
  }
}

async function doCredential() {
  const no = handlingNo.value.trim()
  if (!no) {
    setMessage('请先填写原测试号 / 办理号', 'bad')
    return
  }
  busy.value = true
  try {
    const resp = await issueCredential(no)
    if (!resp.ok) {
      setMessage(resp.message || '凭据签发失败', 'bad')
      return
    }
    caseData.value = resp.case ?? null
    setMessage(resp.message || '凭据已签发', 'ok')
    emit('changed')
  } catch (error) {
    setMessage(errorText(error, '凭据签发失败'), 'bad')
  } finally {
    busy.value = false
  }
}

async function doDismantle() {
  const no = handlingNo.value.trim()
  if (!no) {
    setMessage('请先填写原测试号 / 办理号', 'bad')
    return
  }
  busy.value = true
  try {
    const resp = await createCaseDismantle(no)
    setMessage(resp.message || (resp.ok ? '拆检已发起' : '拆检发起失败'), resp.ok ? 'ok' : 'bad')
    if (resp.ok) {
      await loadCase(true)
      emit('changed')
    }
  } catch (error) {
    setMessage(errorText(error, '拆检发起失败'), 'bad')
  } finally {
    busy.value = false
  }
}

async function doRedeem() {
  if (commId.value === null) {
    setMessage('请先选择通信记录', 'bad')
    return
  }
  busy.value = true
  try {
    const credNo = credentialNo.value.trim()
    const resp = credNo
      ? await redeemCommCredential(commId.value, credNo)
      : await runAction('commcheck', commId.value, '凭据销项')
    setMessage(resp.message || (resp.ok ? '销项完成' : '销项失败'), resp.ok ? 'ok' : 'bad')
    if (resp.ok) {
      credentialNo.value = ''
      emit('changed')
    }
  } catch (error) {
    setMessage(errorText(error, '凭据销项失败'), 'bad')
  } finally {
    busy.value = false
  }
}

async function doRetest() {
  if (commId.value === null) {
    setMessage('请先选择通信记录', 'bad')
    return
  }
  busy.value = true
  try {
    const resp = await arrangeCommRetest(commId.value, retestReason.value.trim())
    setMessage(resp.message || (resp.ok ? '已安排再测' : '安排再测失败'), resp.ok ? 'ok' : 'bad')
    if (resp.ok) {
      retestReason.value = ''
      emit('changed')
    }
  } catch (error) {
    setMessage(errorText(error, '安排再测失败'), 'bad')
  } finally {
    busy.value = false
  }
}

watch(
  () => props.rows,
  (list) => {
    if (mode.value === 'commcheck' && commId.value === null && list.length > 0) {
      const preferred =
        list.find((row) => String(row.关联办理号 || '') === 'S19') ?? list[0]
      commId.value = Number(preferred.id)
    }
  },
  { immediate: true },
)

onMounted(() => {
  if (mode.value === 'signal') void loadCase(true)
})
</script>

<style scoped>
.wf-panel {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 16px 18px;
  margin: 14px 0 18px;
}
.wf-toolbar {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  align-items: flex-start;
}
.wf-title h3 {
  margin: 0 0 4px;
  font-size: 17px;
  color: #163e32;
}
.wf-title p {
  margin: 0;
  font-size: 12.5px;
  color: var(--muted);
  max-width: 560px;
  line-height: 1.6;
}
.wf-form {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: flex-end;
  justify-content: flex-end;
}
.wf-form-wrap {
  flex: 1;
  min-width: 320px;
}
.wf-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--muted);
}
.wf-field input,
.wf-field select {
  border: 1px solid #9eafa4;
  border-radius: 6px;
  padding: 8px 10px;
  font: inherit;
  font-size: 13px;
  min-width: 150px;
  background: #fff;
  color: #192e27;
}
.wf-field-device input { min-width: 170px; }
.wf-field-reading input { min-width: 110px; }
.wf-field-cred input { min-width: 260px; }
.wf-field-reason input { min-width: 200px; }
.wf-buttons {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.wf-message {
  margin-top: 12px;
  padding: 10px 12px;
  border-radius: 8px;
  font-size: 13px;
  line-height: 1.65;
  border: 1px solid transparent;
  white-space: pre-wrap;
}
.tone-ok { background: #ecf7ee; border-color: #bfe3c6; color: #1d6b32; }
.tone-bad { background: #fdf1ef; border-color: #f3c6c0; color: #b42318; }
.tone-info { background: #eef4f0; border-color: #cfdbd5; color: #344e40; }
.wf-case { margin-top: 14px; display: flex; flex-direction: column; gap: 12px; }
.wf-case-head {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  align-items: center;
}
.wf-case-titles { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; font-size: 16px; }
.wf-devices { display: flex; gap: 8px; flex-wrap: wrap; }
.wf-chip {
  font-size: 12px;
  padding: 3px 10px;
  border-radius: 999px;
  background: #e6ede7;
  color: #344e40;
  border: 1px solid var(--border);
}
.wf-chip-old { background: #f3ece2; border-color: #e3d3bd; color: #7a5320; }
.wf-chip-new { background: #e7f0ea; border-color: #bfd8c8; color: #1d6b32; }
.wf-badge {
  font-size: 12px;
  padding: 2px 10px;
  border-radius: 999px;
  background: #eef2f0;
  color: #50665e;
  border: 1px solid var(--border);
}
.wf-badge[data-phase='已签发凭据'],
.wf-badge[data-phase='已收下实测'],
.wf-badge[data-phase='凭据销项'],
.wf-badge[data-phase='已具备实际送检资格（可进台架，45dB 作现场备查）'] {
  background: #e3f4e8;
  color: #1d6b32;
  border-color: #b7dfc1;
}
.wf-badge[data-phase='找不到实测'] {
  background: #fdf1ef;
  color: #b42318;
  border-color: #f3c6c0;
}
.wf-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
  gap: 12px;
}
.wf-block {
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 12px 14px;
  background: #fbfcfb;
}
.wf-block h4 {
  margin: 0 0 8px;
  font-size: 13.5px;
  color: #163e32;
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.wf-dl {
  display: grid;
  grid-template-columns: 118px 1fr;
  gap: 6px 10px;
  margin: 0;
  font-size: 12.5px;
}
.wf-dl dt { color: var(--muted); }
.wf-dl dd { margin: 0; color: #192e27; word-break: break-all; }
.wf-dl-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 8px 16px;
  margin: 0;
}
.wf-dl-grid dt { font-size: 12px; color: var(--muted); }
.wf-dl-grid dd { margin: 2px 0 0; font-size: 13px; }
.wf-mono { font-family: 'IBM Plex Mono', ui-monospace, monospace; font-size: 12px; }
.wf-cred-no { font-family: 'IBM Plex Mono', ui-monospace, monospace; font-weight: 700; color: #175849; }
.wf-empty { color: var(--muted); font-size: 12.5px; margin: 4px 0; }
.wf-table-scroll { overflow-x: auto; }
.wf-table { width: 100%; border-collapse: collapse; font-size: 12.5px; background: #fff; }
.wf-table th,
.wf-table td { border-bottom: 1px solid var(--border); padding: 7px 8px; text-align: left; vertical-align: top; }
.wf-table th { background: #e6ede7; color: #344e40; white-space: nowrap; }
.wf-note-cell { min-width: 220px; color: #42564d; line-height: 1.55; }
.wf-tag { padding: 1px 8px; border-radius: 999px; font-size: 11.5px; white-space: nowrap; }
.tag-warn { background: #fbeed7; color: #8a5a12; }
.tag-ok { background: #e3f4e8; color: #1d6b32; }
.tag-info { background: #eef2f0; color: #50665e; }
.wf-log { margin: 0; padding-left: 18px; display: flex; flex-direction: column; gap: 5px; font-size: 12.5px; line-height: 1.6; }
.wf-ok-text { color: #1d6b32; }
.wf-bad-text { color: #b42318; }
.wf-links { margin: 10px 0 0; font-size: 12.5px; color: #344e40; line-height: 1.9; }
.wf-comm-card { margin-top: 14px; }
.wf-confirm-result {
  margin: 10px 0 0;
  padding: 10px 12px;
  background: #eef4f0;
  border-radius: 8px;
  font-size: 12.5px;
  line-height: 1.7;
  color: #2c463b;
}
.wf-rules {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(230px, 1fr));
  gap: 12px;
  margin-top: 12px;
}
.wf-rules article {
  border: 1px solid var(--border);
  border-top: 3px solid #708c70;
  border-radius: 10px;
  padding: 12px 14px;
  background: #fbfcfb;
}
.wf-rules h4 { margin: 0 0 6px; font-size: 13.5px; color: #163e32; }
.wf-rules p { margin: 0; font-size: 12.5px; line-height: 1.7; color: #42564d; }
@media (max-width: 720px) {
  .wf-toolbar { flex-direction: column; }
  .wf-form { justify-content: flex-start; }
  .wf-dl { grid-template-columns: 96px 1fr; }
}
</style>
