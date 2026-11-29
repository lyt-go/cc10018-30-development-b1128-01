<template>
  <section class="handover-panel" data-testid="handover-panel">
    <header class="handover-head">
      <div>
        <h3>
          海况交接包（随班交接海况依据）
          <span v-if="summary" class="voyage-tag">
            当前航次：{{ summary.voyage.航次编号 }} · {{ summary.voyage.调查海域 }} · {{ summary.voyage.起止日期 }}
          </span>
        </h3>
        <p class="page-desc">
          值班员为航次档案制作海况交接包，下一班凭编号确认哪段海况已查、能否出航；
          只接受计划海域同站且落在航次时段内的海气实测。
        </p>
      </div>
      <button class="btn" type="button" data-testid="handover-refresh" @click="reload">刷新交接状态</button>
    </header>

    <template v-if="summary">
    <article class="verdict-card" :data-verdict="summary.current_verdict" data-testid="handover-verdict">
      <div class="verdict-line">
        <strong>本次能否继续：{{ summary.current_verdict }}</strong>
        <span v-if="summary.need_refetch" class="badge warn" data-testid="need-refetch">需要重新取包</span>
        <span v-else class="badge ok">交接依据有效</span>
      </div>
      <p class="verdict-tip">
        <template v-if="summary.need_refetch">
          当前海况与已有交接包不一致或尚无交接包，请在下方重新办理后再确认出航。
        </template>
        <template v-else>交接包与当前海气观测一致，可直接用于出航确认。</template>
      </p>
      <div v-if="summary.severe_periods.length" class="severe-list">
        <span>恶劣海况时段：</span>
        <span v-for="item in summary.severe_periods" :key="item.obs_id" class="severe-item">
          #{{ item.obs_id }} {{ item.观测站点 }} {{ item.观测时间 }}（{{ item.风速读数 }}m/s {{ item.风向数据 }}）
        </span>
      </div>
    </article>

    <h4 class="block-title">一、候选海气观测（同站 + 航次时段）</h4>
    <table class="data-table">
      <thead>
        <tr>
          <th>选取</th>
          <th>编号</th>
          <th>观测站点</th>
          <th>所属海域</th>
          <th>观测时间</th>
          <th>风速读数</th>
          <th>风向数据</th>
          <th>观测状态</th>
          <th>校验结果</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in summary.candidates" :key="row.obs_id" :data-testid="`candidate-${row.obs_id}`">
          <td>
            <input
              v-if="row.eligible"
              v-model="selected"
              type="checkbox"
              :value="row.obs_id"
              :data-testid="`select-${row.obs_id}`"
            />
            <span v-else class="muted">不可选</span>
          </td>
          <td>{{ row.obs_id }}</td>
          <td>{{ row.观测站点 }}</td>
          <td>
            {{ row.所属海域 }}
            <span v-if="!row.same_area" class="tag reject">跨区域</span>
          </td>
          <td>
            {{ row.观测时间 || '—' }}
            <span v-if="!row.in_window" class="tag reject">跨时段</span>
          </td>
          <td>{{ row.风速读数 || '待补测' }}</td>
          <td>{{ row.风向数据 || '待补测' }}</td>
          <td>{{ row.status }}</td>
          <td>
            <span v-if="row.eligible && row.severe" class="tag severe">恶劣海况</span>
            <span v-else-if="row.eligible" class="tag ok">可作证据</span>
            <span v-else class="tag reject">
              {{ row.missing.length ? `缺${row.missing.join('、')}（待测时段）` : '误选拦截' }}
            </span>
          </td>
        </tr>
      </tbody>
    </table>

    <div class="handover-actions">
      <button class="btn primary" type="button" data-testid="export-handover" @click="onExport(false)">
        出航导出（按勾选）
      </button>
      <button class="btn" type="button" data-testid="export-handover-auto" @click="onExport(true)">
        自动选取同站同时段实测
      </button>
      <span v-if="feedback" class="feedback" :class="{ ok: feedbackOk }" data-testid="handover-feedback">{{ feedback }}</span>
    </div>

    <h4 class="block-title">二、交接请求记录（失败可重试）</h4>
    <table class="data-table">
      <thead>
        <tr>
          <th>请求编号</th>
          <th>方式</th>
          <th>选择观测</th>
          <th>结果</th>
          <th>说明</th>
          <th>时间</th>
          <th>操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="req in summary.requests" :key="req.id" :data-testid="`request-${req.id}`">
          <td>{{ req.id }}</td>
          <td>{{ req.auto ? '自动选取' : '手动勾选' }}</td>
          <td>{{ req.selected_ids.length ? req.selected_ids.join('、') : '自动' }}</td>
          <td>
            <span :class="req.ok ? 'tag ok' : 'tag reject'">{{ req.ok ? '成功' : '失败' }}</span>
          </td>
          <td>{{ req.message }}</td>
          <td>{{ req.created_at }}</td>
          <td>
            <button
              v-if="!req.ok"
              class="link"
              type="button"
              :data-testid="`retry-${req.id}`"
              @click="onRetry(req.id)"
            >
              重试该交接
            </button>
            <span v-else class="muted">{{ req.package_id }}</span>
          </td>
        </tr>
        <tr v-if="!summary.requests.length">
          <td colspan="7" class="empty-state">暂无交接请求</td>
        </tr>
      </tbody>
    </table>

    <h4 class="block-title">三、交接包版本（旧交接可查、可下载复核）</h4>
    <table class="data-table">
      <thead>
        <tr>
          <th>交接包编号</th>
          <th>版本</th>
          <th>结论</th>
          <th>证据编号</th>
          <th>待测时段</th>
          <th>状态</th>
          <th>生成时间</th>
          <th>操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="pkg in summary.packages" :key="pkg.package_id" :data-testid="`package-${pkg.package_id}`">
          <td>{{ pkg.package_id }}</td>
          <td>v{{ pkg.version }}</td>
          <td>
            <span :class="pkg.verdict === '可以出航' ? 'tag ok' : 'tag severe'">{{ pkg.verdict }}</span>
          </td>
          <td>{{ pkg.evidence_ids.join('、') }}</td>
          <td>
            <span v-if="pkg.pending_periods.length">
              <span v-for="p in pkg.pending_periods" :key="p.obs_id">
                #{{ p.obs_id }} {{ p.观测时间 }} 缺{{ p.missing.join('、') }}；
              </span>
            </span>
            <span v-else class="muted">无</span>
          </td>
          <td>
            <span v-if="pkg.stale" class="tag reject" :data-testid="`stale-${pkg.package_id}`">
              已失效：{{ pkg.stale_reason }}
            </span>
            <span v-else class="tag ok">有效</span>
          </td>
          <td>{{ pkg.created_at }}</td>
          <td class="row-actions">
            <button class="link" type="button" :data-testid="`download-${pkg.package_id}`" @click="onDownload(pkg.package_id)">
              下载
            </button>
            <button class="link" type="button" :data-testid="`verify-${pkg.package_id}`" @click="onVerify(pkg.package_id)">
              复核
            </button>
            <button
              v-if="!pkg.stale && pkg.verdict === '可以出航'"
              class="link primary-link"
              type="button"
              :data-testid="`confirm-${pkg.package_id}`"
              @click="onConfirm(pkg.package_id)"
            >
              用于确认出航
            </button>
          </td>
        </tr>
        <tr v-if="!summary.packages.length">
          <td colspan="8" class="empty-state">尚未制作海况交接包</td>
        </tr>
      </tbody>
    </table>

    <h4 class="block-title">四、出航确认记录（实际采用来源留痕）</h4>
    <table class="data-table">
      <thead>
        <tr>
          <th>交接包</th>
          <th>版本</th>
          <th>证据编号</th>
          <th>实际采用来源</th>
          <th>确认时间</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="item in summary.confirmations" :key="item.confirmed_at" data-testid="confirmation-row">
          <td>{{ item.package_id }}</td>
          <td>v{{ item.version }}</td>
          <td>{{ item.evidence_ids.join('、') }}</td>
          <td>{{ item.actual_source }}</td>
          <td>{{ item.confirmed_at }}</td>
        </tr>
        <tr v-if="!summary.confirmations.length">
          <td colspan="5" class="empty-state">暂无出航确认记录</td>
        </tr>
      </tbody>
    </table>
    </template>
    <p v-else class="empty-state">海况交接信息加载中…</p>
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'

import {
  downloadHandover,
  exportHandover,
  loadHandover,
  retryHandover,
  runAction,
  verifyHandover,
} from '@/api/backend-service'
import type { HandoverSummary } from '@/api/backend-service'

const props = defineProps<{ voyageId: number }>()
const emit = defineEmits<{ (event: 'changed'): void }>()

const summary = ref<HandoverSummary | null>(null)
const selected = ref<number[]>([])
const feedback = ref('')
const feedbackOk = ref(false)

function setFeedback(message: string, ok: boolean) {
  feedback.value = message
  feedbackOk.value = ok
}

async function reload() {
  summary.value = await loadHandover(props.voyageId)
}

async function onExport(auto: boolean) {
  setFeedback('', true)
  if (!auto && !selected.value.length) {
    setFeedback('请先勾选同站同时段的海气观测，或改用自动选取', false)
    return
  }
  const result = await exportHandover(props.voyageId, auto ? null : selected.value)
  setFeedback(result.message, result.ok)
  await reload()
}

async function onRetry(requestId: number) {
  const result = await retryHandover(props.voyageId, requestId)
  setFeedback(result.message, result.ok)
  await reload()
}

async function onDownload(packageId: string) {
  try {
    await downloadHandover(props.voyageId, packageId)
    setFeedback(`交接包 ${packageId} 已下载，文件末行含 sha256 校验和，可按内容复核`, true)
  } catch (error) {
    setFeedback(error instanceof Error ? error.message : '下载失败', false)
  }
}

async function onVerify(packageId: string) {
  const result = (await verifyHandover(props.voyageId, packageId)) as {
    valid: boolean
    message: string
  }
  setFeedback(result.message, result.valid)
  await reload()
}

async function onConfirm(packageId: string) {
  const result = await runAction(
    'research_voyage',
    props.voyageId,
    '确认出航',
    { package_id: packageId },
  )
  setFeedback(result.message, result.ok)
  await reload()
  emit('changed')
}

onMounted(reload)
watch(
  () => props.voyageId,
  () => {
    selected.value = []
    feedback.value = ''
    void reload()
  },
)
</script>

<style scoped>
.handover-panel {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px 16px;
  margin: 16px 0;
}
.handover-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
}
.block-title {
  margin: 18px 0 8px;
  font-size: 14px;
}
.verdict-card {
  border: 1px solid var(--border);
  border-left: 4px solid #94a3b8;
  border-radius: 8px;
  padding: 10px 14px;
  margin: 12px 0;
  background: #fafbfc;
}
.verdict-card[data-verdict='可以出航'] { border-left-color: #22c55e; }
.verdict-card[data-verdict='不能出航'] { border-left-color: #ef4444; }
.verdict-line { display: flex; gap: 10px; align-items: center; }
.verdict-tip { margin: 6px 0 0; color: var(--muted); font-size: 13px; }
.badge { border-radius: 999px; padding: 2px 10px; font-size: 12px; }
.badge.ok { background: #dcfce7; color: #15803d; }
.badge.warn { background: #fee2e2; color: #b91c1c; }
.severe-list { margin-top: 8px; font-size: 13px; color: #b91c1c; display: flex; flex-wrap: wrap; gap: 8px; }
.handover-actions { display: flex; gap: 10px; align-items: center; margin: 12px 0; flex-wrap: wrap; }
.feedback { font-size: 13px; color: #b42318; }
.feedback.ok { color: #15803d; }
.tag { border-radius: 4px; padding: 1px 7px; font-size: 12px; white-space: nowrap; }
.tag.ok { background: #dcfce7; color: #15803d; }
.tag.reject { background: #fee2e2; color: #b91c1c; }
.tag.severe { background: #ffedd5; color: #c2410c; }
.muted { color: var(--muted); font-size: 12px; }
.primary-link { font-weight: 600; }
.voyage-tag {
  font-size: 12px;
  font-weight: 400;
  color: var(--brand);
  background: #eff6ff;
  border-radius: 999px;
  padding: 2px 10px;
  margin-left: 8px;
}
</style>
